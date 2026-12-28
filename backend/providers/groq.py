"""Provedor de transcrição em nuvem utilizando Whisper via API Groq com roteamento BYOK."""

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from config import obter_configuracoes
from providers.base import ProvedorBaseSTT
from registrador_logs import registrar_evento
from roteador_chaves_groq import ChaveGroqCandidata, redigir_segredos, roteador_chaves_groq

URL_TRANSCRICAO_GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
TEMPO_LIMITE_GROQ_STT_SEGUNDOS = 60.0
ESPERAS_RETENTATIVA_STT = (0.8, 1.5)
MODELO_CONTINGENCIA_GROQ_STT = "whisper-large-v3"
COOLDOWN_PADRAO_COTA_SEGUNDOS = 600.0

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
    """Cliente assíncrono para transcrição de áudio na nuvem Groq com failover BYOK entre chaves."""

    def __init__(
        self,
        chave_api: Optional[str] = None,
        roteador_chaves=None,
    ) -> None:
        self._chave_explicita = chave_api
        self._roteador_explicito = roteador_chaves

    @property
    def nome(self) -> str:
        return "groq"

    def _obter_roteador(self):
        return self._roteador_explicito or roteador_chaves_groq

    def _resolver_candidatas(self) -> tuple[list[ChaveGroqCandidata], bool, int]:
        """
        Retorna `(candidatas_disponiveis, possui_alguma_cadastrada, menor_molho_seg)`.
        Mantém compatibilidade total quando uma chave explícita é injetada em testes.
        """
        if self._chave_explicita:
            return (
                [
                    ChaveGroqCandidata(
                        id_chave="explicita",
                        apelido="Chave Explícita",
                        chave_api=self._chave_explicita,
                        origem="ambiente",
                        prioridade=0,
                        ativa=True,
                    )
                ],
                True,
                0,
            )

        roteador = self._obter_roteador()
        candidatas = roteador.obter_chaves_candidatas()
        possui_cadastrada = roteador.possui_chave_cadastrada()
        menor_molho = roteador.obter_menor_espera_molho_segundos()
        return candidatas, possui_cadastrada, menor_molho

    async def _transcrever_com_chave(
        self,
        candidata: ChaveGroqCandidata,
        caminho: Path,
        idioma: str,
        contexto_anterior: Optional[str],
        modelos_candidatos: list[str],
        tipo_mime: str,
        limite_tentativas_chave: int,
    ) -> dict[str, Any]:
        """Executa a requisição STT para uma chave Groq específica."""
        inicio_chave = time.time()
        ultimo_erro = "Falha desconhecida ao consultar Groq STT"
        indice_modelo = 0
        codigo_http_ultimo = 0

        for tentativa in range(limite_tentativas_chave):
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
                            "Authorization": f"Bearer {candidata.chave_api}",
                        }
                        resposta = await cliente.post(
                            URL_TRANSCRICAO_GROQ,
                            headers=cabecalhos,
                            files=arquivos_envio,
                            data=dados_formulario,
                        )

                tempo_ms = int((time.time() - inicio_chave) * 1000)
                codigo_http_ultimo = int(resposta.status_code)

                if resposta.status_code == 200:
                    resultado = resposta.json()
                    texto = (resultado.get("text") or "").strip()
                    return {
                        "ok": True,
                        "text": texto,
                        "provider": self.nome,
                        "chave_id": candidata.id_chave,
                        "chave_apelido": candidata.apelido,
                        "took_ms": tempo_ms,
                        "error": None,
                    }
                if resposta.status_code == 401:
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": 401,
                        "chave_invalida": True,
                        "error": f"Chave '{candidata.apelido}' inválida ou expirada (HTTP 401)",
                    }
                if resposta.status_code in (400, 404) and indice_modelo + 1 < len(modelos_candidatos):
                    indice_modelo += 1
                    continue
                if resposta.status_code == 429:
                    ultimo_erro = f"Limite de cota atingido em '{candidata.apelido}' (HTTP 429)"
                    retry_after_bruto = (
                        resposta.headers.get("retry-after", "")
                        if hasattr(resposta, "headers")
                        else ""
                    )
                    try:
                        retry_after = float(retry_after_bruto) if retry_after_bruto else 0.0
                    except ValueError:
                        retry_after = 0.0

                    if retry_after > 0.0 and retry_after <= 2.0 and tentativa + 1 < limite_tentativas_chave:
                        await asyncio.sleep(retry_after)
                        continue

                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": 429,
                        "cota_esgotada": True,
                        "cooldown_segundos": max(COOLDOWN_PADRAO_COTA_SEGUNDOS, retry_after),
                        "error": ultimo_erro,
                    }
                if resposta.status_code >= 500:
                    ultimo_erro = redigir_segredos(
                        f"Erro temporário na API Groq HTTP {resposta.status_code} "
                        f"em '{candidata.apelido}': {resposta.text[:160]}"
                    )
                    if tentativa + 1 < limite_tentativas_chave:
                        espera = ESPERAS_RETENTATIVA_STT[
                            min(tentativa, len(ESPERAS_RETENTATIVA_STT) - 1)
                        ]
                        await asyncio.sleep(espera)
                        continue
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": codigo_http_ultimo,
                        "error": ultimo_erro,
                    }

                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": tempo_ms,
                    "codigo_http": codigo_http_ultimo,
                    "error": redigir_segredos(
                        f"Erro na API Groq HTTP {resposta.status_code}: {resposta.text[:180]}"
                    ),
                }

            except (httpx.TimeoutException, httpx.ConnectError) as erro_rede:
                ultimo_erro = (
                    f"Tempo limite excedido ao conectar na API Groq ({int(TEMPO_LIMITE_GROQ_STT_SEGUNDOS)}s)"
                    if isinstance(erro_rede, httpx.TimeoutException)
                    else f"Erro de conexão ao consultar Groq STT ({type(erro_rede).__name__})"
                )
                if tentativa + 1 < limite_tentativas_chave:
                    espera = ESPERAS_RETENTATIVA_STT[
                        min(tentativa, len(ESPERAS_RETENTATIVA_STT) - 1)
                    ]
                    await asyncio.sleep(espera)
                    continue
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": int((time.time() - inicio_chave) * 1000),
                    "codigo_http": 0,
                    "error": ultimo_erro,
                }
            except Exception as erro:
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": int((time.time() - inicio_chave) * 1000),
                    "codigo_http": 0,
                    "error": f"Exceção ao consultar Groq STT ({type(erro).__name__})",
                }

        return {
            "ok": False,
            "text": "",
            "provider": self.nome,
            "took_ms": int((time.time() - inicio_chave) * 1000),
            "codigo_http": codigo_http_ultimo,
            "error": ultimo_erro,
        }

    async def transcrever(
        self,
        caminho_audio: Path,
        idioma: str = "pt",
        contexto_anterior: Optional[str] = None,
        max_tentativas: Optional[int] = None,
    ) -> dict[str, Any]:
        """
        Envia o áudio percorrendo todas as chaves Groq disponíveis no roteador BYOK
        (ou apenas a principal em modo conta única) antes de sinalizar contingência local.
        """
        inicio = time.time()
        caminho = Path(caminho_audio)

        if not caminho.exists() or caminho.stat().st_size == 0:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "error": f"Arquivo de áudio inexistente ou vazio: {caminho}",
            }

        candidatas, possui_cadastrada, menor_molho = self._resolver_candidatas()
        if not candidatas:
            if possui_cadastrada and menor_molho > 0:
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": 0,
                    "cota_esgotada": True,
                    "cooldown_segundos": float(menor_molho),
                    "error": f"Todas as chaves Groq ativas estão de molho (próxima em {menor_molho}s)",
                }
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "indisponivel": True,
                "error": "Nenhuma chave GROQ_API_KEY ativa configurada (ambiente ou cofre local)",
            }

        configuracoes = obter_configuracoes()
        modelo_primario = configuracoes.modelo_stt_groq or "whisper-large-v3-turbo"
        modelos_candidatos = [modelo_primario]
        if MODELO_CONTINGENCIA_GROQ_STT not in modelos_candidatos:
            modelos_candidatos.append(MODELO_CONTINGENCIA_GROQ_STT)

        limite_por_chave = max(
            1,
            int(
                max_tentativas
                if max_tentativas is not None
                else (1 if len(candidatas) > 1 else getattr(configuracoes, "tentativas_por_provedor", 2) or 2)
            ),
        )
        tipo_mime = detectar_tipo_mime_audio(caminho)
        roteador = self._obter_roteador()
        erros_chaves: list[str] = []
        houve_cota = False
        todas_invalidas = True

        for candidata in candidatas:
            res = await self._transcrever_com_chave(
                candidata=candidata,
                caminho=caminho,
                idioma=idioma,
                contexto_anterior=contexto_anterior,
                modelos_candidatos=modelos_candidatos,
                tipo_mime=tipo_mime,
                limite_tentativas_chave=limite_por_chave,
            )

            if res.get("ok"):
                if not self._chave_explicita:
                    roteador.registrar_sucesso(candidata.id_chave)
                res["took_ms"] = int((time.time() - inicio) * 1000)
                registrar_evento(
                    "groq_stt",
                    "sucesso",
                    "Áudio transcrito via Groq STT",
                    chave=candidata.apelido,
                    arquivo=caminho.name,
                    took_ms=res["took_ms"],
                    caracteres=len(str(res.get("text") or "")),
                )
                return res

            motivo = str(res.get("error") or "Falha na API Groq")
            erros_chaves.append(motivo)
            cota_esta = bool(res.get("cota_esgotada"))
            invalida_esta = bool(res.get("chave_invalida"))
            if cota_esta:
                houve_cota = True
            if not invalida_esta:
                todas_invalidas = False

            registrar_evento(
                "groq_stt",
                "falha_chave",
                "Falha na chave Groq STT — tentando próxima disponível",
                nivel="WARNING",
                chave=candidata.apelido,
                codigo_http=int(res.get("codigo_http") or 0),
                cota=cota_esta,
                motivo=redigir_segredos(motivo)[:140],
            )
            if not self._chave_explicita:
                roteador.registrar_erro(
                    candidata.id_chave,
                    motivo=motivo,
                    codigo_http=int(res.get("codigo_http") or 0),
                    cota_esgotada=cota_esta,
                    chave_invalida=invalida_esta,
                )

        tempo_total_ms = int((time.time() - inicio) * 1000)
        menor_espera_pos = (
            roteador.obter_menor_espera_molho_segundos()
            if not self._chave_explicita
            else int(COOLDOWN_PADRAO_COTA_SEGUNDOS)
        )
        ainda_tem_livre = (
            roteador.possui_chave_disponivel() if not self._chave_explicita else False
        )

        retorno_falha: dict[str, Any] = {
            "ok": False,
            "text": "",
            "provider": self.nome,
            "took_ms": tempo_total_ms,
            "error": redigir_segredos(" | ".join(erros_chaves)),
        }
        if todas_invalidas and not ainda_tem_livre:
            retorno_falha["indisponivel"] = True
        elif not ainda_tem_livre and (houve_cota or menor_espera_pos > 0):
            retorno_falha["cota_esgotada"] = True
            retorno_falha["cooldown_segundos"] = float(
                max(5, menor_espera_pos or int(COOLDOWN_PADRAO_COTA_SEGUNDOS))
            )
        return retorno_falha
