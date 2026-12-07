"""Provedor de transcrição em nuvem utilizando Whisper via API Groq."""

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from config import obter_chave_groq, obter_configuracoes
from providers.base import ProvedorBaseSTT

URL_TRANSCRICAO_GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
TEMPO_LIMITE_GROQ_STT_SEGUNDOS = 120.0
ESPERAS_RETENTATIVA_STT = (1.5, 3.0)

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
    ) -> dict[str, Any]:
        """Envia o áudio para a API Groq com timeout estendido e retentativas automáticas."""
        inicio = time.time()
        caminho = Path(caminho_audio)
        chave_api = self._obter_chave()

        if not chave_api:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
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
        modelo = configuracoes.modelo_stt_groq or "whisper-large-v3-turbo"
        tipo_mime = detectar_tipo_mime_audio(caminho)
        ultimo_erro = "Falha desconhecida ao consultar Groq STT"

        for tentativa in range(len(ESPERAS_RETENTATIVA_STT) + 1):
            try:
                async with httpx.AsyncClient(timeout=TEMPO_LIMITE_GROQ_STT_SEGUNDOS) as cliente:
                    with open(caminho, "rb") as arquivo_binario:
                        arquivos_envio = {
                            "file": (caminho.name, arquivo_binario, tipo_mime),
                        }
                        dados_formulario = {
                            "model": modelo,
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
                        "error": "Chave GROQ_API_KEY inválida ou expirada (HTTP 401)",
                    }
                if resposta.status_code == 429 or resposta.status_code >= 500:
                    ultimo_erro = (
                        "Limite de requisições atingido na API Groq (HTTP 429)"
                        if resposta.status_code == 429
                        else f"Erro temporário na API Groq HTTP {resposta.status_code}: {resposta.text[:200]}"
                    )
                    if tentativa < len(ESPERAS_RETENTATIVA_STT):
                        await asyncio.sleep(ESPERAS_RETENTATIVA_STT[tentativa])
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
                if tentativa < len(ESPERAS_RETENTATIVA_STT):
                    await asyncio.sleep(ESPERAS_RETENTATIVA_STT[tentativa])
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
