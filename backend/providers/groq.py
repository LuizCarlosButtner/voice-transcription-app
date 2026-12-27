"""Provedor de transcrição em nuvem utilizando Whisper via API Groq."""

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from config import obter_chave_groq, obter_configuracoes
from providers.base import ProvedorBaseSTT

URL_TRANSCRICAO_GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
TEMPO_LIMITE_GROQ_STT_SEGUNDOS = 60.0
ESPERAS_RETENTATIVA_STT = (0.8, 1.5)
MODELO_CONTINGENCIA_GROQ_STT = "whisper-large-v3"
COOLDOWN_PADRAO_COTA_SEGUNDOS = 180.0

MAPA_MIME_POR_EXTENSAO: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}


def detectar_tipo_mime_audio(caminho_audio: Path) -> str:
    """Detecta o MIME real do arquivo de áudio pela extensão, com contingência para audio/ogg."""
    extensao = Path(caminho_audio).suffix.lower()
    return MAPA_MIME_POR_EXTENSAO.get(extensao, "audio/ogg")


class ProvedorGroqSTT(ProvedorBaseSTT):
    """Cliente assíncrono para transcrição de áudio na nuvem Groq."""

    def __init__(self, chave_api: Optional[str] = None) -> None:
        self._chave_explicita = chave_api

    @property
    def nome(self) -> str:
        return "groq"

    def _obter_chave(self) -> Optional[str]:
        return self._chave_explicita or obter_chave_groq()

    async def transcrever(
        self,
        caminho_audio: Path,
        idioma: str = "pt",
        contexto_anterior: Optional[str] = None,
        max_tentativas: Optional[int] = None,
    ) -> dict[str, Any]:
        """Envia o áudio para a API Groq com retentativas e detecção rápida de cota esgotada."""
        inicio = time.time()
        caminho = Path(caminho_audio)
        chave_api = self._obter_chave()

        if not chave_api:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "indisponivel": True,
                "error": "GROQ_API_KEY não encontrada no ambiente (~/.zshenv, ~/.dsh/.env ou variáveis de ambiente)",
            }

        if not caminho.exists() or caminho.stat().st_size == 0:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "error": f"Arquivo de áudio inexistente ou vazio: {caminho}",
            }

        configuracoes = obter_configuracoes()
        modelo_primario = configuracoes.modelo_stt_groq or "whisper-large-v3-turbo"
        modelos_candidatos = [modelo_primario]
        if MODELO_CONTINGENCIA_GROQ_STT not in modelos_candidatos:
            modelos_candidatos.append(MODELO_CONTINGENCIA_GROQ_STT)

        limite_tentativas = max(
            1,
            int(
                max_tentativas
                if max_tentativas is not None
                else getattr(configuracoes, "tentativas_por_provedor", 3) or 3
            ),
        )
        tipo_mime = detectar_tipo_mime_audio(caminho)
        ultimo_erro = "Falha desconhecida ao consultar Groq STT"
        indice_modelo = 0

        for tentativa in range(limite_tentativas):
            modelo_atual = modelos_candidatos[min(indice_modelo, len(modelos_candidatos) - 1)]
            try:
                async with httpx.AsyncClient(timeout=TEMPO_LIMITE_GROQ_STT_SEGUNDOS) as cliente:
                    with open(caminho, "rb") as arquivo_binario:
                        arquivos_envio = {
                            "file": (caminho.name, arquivo_binario, tipo_mime),
                        }
                        dados_formulario = {
                            "model": modelo_atual,
                            "language": idioma,
                            "response_format": "json",
                        }
                        if contexto_anterior and contexto_anterior.strip():
                            dados_formulario["prompt"] = contexto_anterior.strip()[-200:]
                        cabecalhos = {
                            "Authorization": f"Bearer {chave_api}",
                        }
                        resposta = await cliente.post(
                            URL_TRANSCRICAO_GROQ,
                            headers=cabecalhos,
                            files=arquivos_envio,
                            data=dados_formulario,
                        )

                tempo_ms = int((time.time() - inicio) * 1000)

                if resposta.status_code == 200:
                    resultado = resposta.json()
                    texto = (resultado.get("text") or "").strip()
                    return {
                        "ok": True,
                        "text": texto,
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "error": None,
                    }
                if resposta.status_code == 401:
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "indisponivel": True,
                        "error": "Chave GROQ_API_KEY inválida ou expirada (HTTP 401)",
                    }
                if resposta.status_code in (400, 404) and indice_modelo + 1 < len(modelos_candidatos):
                    indice_modelo += 1
                    continue
                if resposta.status_code == 429:
                    ultimo_erro = "Limite de requisições/cota atingido na API Groq (HTTP 429)"
                    retry_after_bruto = resposta.headers.get("retry-after", "") if hasattr(resposta, "headers") else ""
                    try:
                        retry_after = float(retry_after_bruto) if retry_after_bruto else 0.0
                    except ValueError:
                        retry_after = 0.0

                    if retry_after > 0.0 and retry_after <= 3.0 and tentativa + 1 < limite_tentativas:
                        await asyncio.sleep(retry_after)
                        continue

                    cooldown = max(COOLDOWN_PADRAO_COTA_SEGUNDOS, retry_after if retry_after > 0 else 0.0)
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "cota_esgotada": True,
                        "cooldown_segundos": min(cooldown, 600.0),
                        "error": ultimo_erro,
                    }
                if resposta.status_code >= 500:
                    ultimo_erro = f"Erro temporário na API Groq HTTP {resposta.status_code}: {resposta.text[:200]}"
                    if tentativa + 1 < limite_tentativas:
                        espera = ESPERAS_RETENTATIVA_STT[min(tentativa, len(ESPERAS_RETENTATIVA_STT) - 1)]
                        await asyncio.sleep(espera)
                        continue
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "error": ultimo_erro,
                    }

                trecho_erro = resposta.text[:200]
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": tempo_ms,
                    "error": f"Erro na API Groq HTTP {resposta.status_code}: {trecho_erro}",
                }

            except (httpx.TimeoutException, httpx.ConnectError) as erro_rede:
                ultimo_erro = (
                    f"Tempo limite excedido ao conectar na API Groq ({int(TEMPO_LIMITE_GROQ_STT_SEGUNDOS)}s)"
                    if isinstance(erro_rede, httpx.TimeoutException)
                    else f"Erro de conexão ao consultar Groq STT: {erro_rede}"
                )
                if tentativa + 1 < limite_tentativas:
                    espera = ESPERAS_RETENTATIVA_STT[min(tentativa, len(ESPERAS_RETENTATIVA_STT) - 1)]
                    await asyncio.sleep(espera)
                    continue
                tempo_ms = int((time.time() - inicio) * 1000)
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": tempo_ms,
                    "error": ultimo_erro,
                }
            except Exception as erro:
                tempo_ms = int((time.time() - inicio) * 1000)
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": tempo_ms,
                    "error": f"Exceção ao consultar Groq STT: {erro}",
                }

        tempo_ms = int((time.time() - inicio) * 1000)
        return {
            "ok": False,
            "text": "",
            "provider": self.nome,
            "took_ms": tempo_ms,
            "error": ultimo_erro,
        }
