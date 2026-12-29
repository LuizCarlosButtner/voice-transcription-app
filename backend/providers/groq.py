"""Provedor de transcrição em nuvem utilizando Whisper via API Groq com roteamento BYOK."""

import asyncio
import threading
import time
import weakref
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
COOLDOWN_PADRAO_COTA_SEGUNDOS = 300.0
_CLASSE_CLIENTE_HTTPX_REAL = httpx.AsyncClient

MAPA_MIME_POR_EXTENSAO: dict[str, str] = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}


LIMIAR_NO_SPEECH_PROB_DESCARTE = 0.75
LIMIAR_NO_SPEECH_PROB_COM_LOGPROB = 0.55
LIMIAR_AVG_LOGPROB_DESCARTE = -0.95
LIMIAR_COMPRESSION_RATIO_DESCARTE = 2.6


def extrair_texto_e_telemetria_verbose(
    resultado: dict[str, Any], aplicar_filtro_no_speech: bool = True
) -> tuple[str, float, int]:
    """
    Extrai texto filtrado de `verbose_json` da API Groq (Camada 2 anti-alucinação),
    descartando segmentos com `no_speech_prob` alta ou compressão anômala.
    Mantém compatibilidade total com respostas simples `{"text": "..."}`.
    """
    segmentos = resultado.get("segments")
    if not isinstance(segmentos, list) or not segmentos:
        return (str(resultado.get("text") or "").strip(), 0.0, 0)

    textos_validos: list[str] = []
    probs_validas: list[float] = []
    probs_descartadas: list[float] = []
    descartados = 0

    for seg in segmentos:
        if not isinstance(seg, dict):
            continue
        trecho = str(seg.get("text") or "").strip()
        if not trecho:
            continue
        prob_silencio = float(seg.get("no_speech_prob") or 0.0)
        logprob_medio = float(seg.get("avg_logprob") or 0.0)
        taxa_compressao = float(seg.get("compression_ratio") or 1.0)

        if aplicar_filtro_no_speech and (
            prob_silencio >= LIMIAR_NO_SPEECH_PROB_DESCARTE
            or (
                prob_silencio >= LIMIAR_NO_SPEECH_PROB_COM_LOGPROB
                and logprob_medio < LIMIAR_AVG_LOGPROB_DESCARTE
            )
            or taxa_compressao > LIMIAR_COMPRESSION_RATIO_DESCARTE
        ):
            probs_descartadas.append(prob_silencio)
            descartados += 1
            continue
        probs_validas.append(prob_silencio)
        textos_validos.append(trecho)

    lista_media = probs_validas if probs_validas else probs_descartadas
    prob_media = (
        sum(lista_media) / float(len(lista_media)) if lista_media else 0.0
    )
    texto_final = " ".join(textos_validos).strip()
    return texto_final, round(prob_media, 4), descartados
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
        self._trava_clientes = threading.Lock()
        self._clientes_por_loop: weakref.WeakKeyDictionary[Any, httpx.AsyncClient] = (
            weakref.WeakKeyDictionary()
        )

    @property
    def nome(self) -> str:
        return "groq"

    def _obter_roteador(self):
        return self._roteador_explicito or roteador_chaves_groq

    def _obter_cliente_http_persistente(self) -> Optional[httpx.AsyncClient]:
        """Mantém 1 pool keep-alive isolado por event loop com proteção de trava; None se httpx simulado."""
        if httpx.AsyncClient is not _CLASSE_CLIENTE_HTTPX_REAL:
            return None
        try:
            loop_atual = asyncio.get_running_loop()
        except RuntimeError:
            return None
        with self._trava_clientes:
            existente = self._clientes_por_loop.get(loop_atual)
            if existente is not None and not existente.is_closed:
                return existente
            limites = httpx.Limits(
                max_keepalive_connections=8,
                max_connections=16,
                keepalive_expiry=60.0,
            )
            novo = httpx.AsyncClient(
                timeout=TEMPO_LIMITE_GROQ_STT_SEGUNDOS,
                limits=limites,
            )
            self._clientes_por_loop[loop_atual] = novo
            return novo

    async def fechar_cliente_loop_atual(self) -> None:
        """Fecha o pool HTTP persistente vinculado ao event loop atual sem vazar sockets."""
        try:
            loop_atual = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._trava_clientes:
            cliente = self._clientes_por_loop.pop(loop_atual, None)
        if cliente is not None and not cliente.is_closed:
            try:
                await cliente.aclose()
            except Exception:
                pass

    def _resolver_candidatas(self) -> tuple[list[ChaveGroqCandidata], bool, int]:
        """
        Retorna `(candidatas_disponiveis, possui_alguma_cadastrada, menor_molho_seg)`
        exclusivamente no escopo `stt`.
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
        candidatas = roteador.obter_chaves_candidatas(escopo="stt")
        possui_cadastrada = roteador.possui_chave_cadastrada()
        menor_molho = roteador.obter_menor_espera_molho_segundos(escopo="stt")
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

        configuracoes_req = obter_configuracoes()
        usar_verbose = bool(
            getattr(configuracoes_req, "filtro_silencio_alucinacao_ativo", True)
        )
        formato_resposta = "verbose_json" if usar_verbose else "json"

        tentativa = 0
        quedas_protocolo = 0
        max_quedas_protocolo = 3

        while tentativa < limite_tentativas_chave:
            modelo_atual = modelos_candidatos[min(indice_modelo, len(modelos_candidatos) - 1)]
            try:
                cliente_persistente = self._obter_cliente_http_persistente()
                with open(caminho, "rb") as arquivo_binario:
                    arquivos_envio = {
                        "file": (caminho.name, arquivo_binario, tipo_mime),
                    }
                    dados_formulario = {
                        "model": modelo_atual,
                        "language": idioma,
                        "response_format": formato_resposta,
                    }
                    if contexto_anterior and contexto_anterior.strip():
                        dados_formulario["prompt"] = contexto_anterior.strip()[-200:]
                    cabecalhos = {
                        "Authorization": f"Bearer {candidata.chave_api}",
                    }
                    if cliente_persistente is not None:
                        resposta = await cliente_persistente.post(
                            URL_TRANSCRICAO_GROQ,
                            headers=cabecalhos,
                            files=arquivos_envio,
                            data=dados_formulario,
                            timeout=TEMPO_LIMITE_GROQ_STT_SEGUNDOS,
                        )
                    else:
                        async with httpx.AsyncClient(timeout=TEMPO_LIMITE_GROQ_STT_SEGUNDOS) as cliente:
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
                    texto, prob_silencio_media, descartados = extrair_texto_e_telemetria_verbose(
                        resultado,
                        aplicar_filtro_no_speech=usar_verbose,
                    )
                    return {
                        "ok": True,
                        "text": texto,
                        "provider": self.nome,
                        "chave_id": candidata.id_chave,
                        "chave_apelido": candidata.apelido,
                        "no_speech_prob_media": prob_silencio_media,
                        "segmentos_descartados": descartados,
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
                if (
                    resposta.status_code in (400, 422)
                    and formato_resposta == "verbose_json"
                    and quedas_protocolo < max_quedas_protocolo
                ):
                    ultimo_erro = redigir_segredos(
                        f"Fallback verbose_json -> json em '{candidata.apelido}' (HTTP {resposta.status_code})"
                    )
                    formato_resposta = "json"
                    quedas_protocolo += 1
                    continue
                if (
                    resposta.status_code in (400, 404)
                    and indice_modelo + 1 < len(modelos_candidatos)
                    and quedas_protocolo < max_quedas_protocolo
                ):
                    ultimo_erro = redigir_segredos(
                        f"Fallback modelo {modelo_atual} em '{candidata.apelido}' (HTTP {resposta.status_code})"
                    )
                    indice_modelo += 1
                    quedas_protocolo += 1
                    continue
                if resposta.status_code == 403:
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": 403,
                        "cota_esgotada": False,
                        "molho_imediato": True,
                        "cooldown_segundos": COOLDOWN_PADRAO_COTA_SEGUNDOS,
                        "error": f"Acesso bloqueado ou cota restrita em '{candidata.apelido}' (HTTP 403)",
                    }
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
                        tentativa += 1
                        continue

                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": 429,
                        "cota_esgotada": True,
                        "molho_imediato": True,
                        "cooldown_segundos": max(COOLDOWN_PADRAO_COTA_SEGUNDOS, retry_after),
                        "error": ultimo_erro,
                    }
                if resposta.status_code == 503:
                    return {
                        "ok": False,
                        "text": "",
                        "provider": self.nome,
                        "took_ms": tempo_ms,
                        "codigo_http": 503,
                        "cota_esgotada": False,
                        "molho_imediato": True,
                        "cooldown_segundos": COOLDOWN_PADRAO_COTA_SEGUNDOS,
                        "error": f"Serviço Groq temporariamente sobrecarregado em '{candidata.apelido}' (HTTP 503)",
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
                        tentativa += 1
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
                    tentativa += 1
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
                    roteador.registrar_sucesso(candidata.id_chave, escopo="stt")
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
            codigo_esta = int(res.get("codigo_http") or 0)
            cota_esta = bool(res.get("cota_esgotada")) or codigo_esta == 429
            molho_imediato_esta = bool(res.get("molho_imediato")) or codigo_esta in (429, 403, 503)
            invalida_esta = bool(res.get("chave_invalida"))
            if cota_esta or molho_imediato_esta:
                houve_cota = True
            if not invalida_esta:
                todas_invalidas = False

            registrar_evento(
                "groq_stt",
                "falha_chave",
                "Falha na chave Groq STT — tentando próxima disponível",
                nivel="WARNING",
                chave=candidata.apelido,
                codigo_http=codigo_esta,
                cota=cota_esta,
                motivo=redigir_segredos(motivo)[:140],
            )
            if not self._chave_explicita:
                roteador.registrar_erro(
                    candidata.id_chave,
                    motivo=motivo,
                    codigo_http=codigo_esta,
                    cota_esgotada=(codigo_esta == 429),
                    chave_invalida=invalida_esta,
                    escopo="stt",
                )

        tempo_total_ms = int((time.time() - inicio) * 1000)
        menor_espera_pos = (
            roteador.obter_menor_espera_molho_segundos(escopo="stt")
            if not self._chave_explicita
            else int(COOLDOWN_PADRAO_COTA_SEGUNDOS)
        )
        ainda_tem_livre = (
            roteador.possui_chave_disponivel(escopo="stt") if not self._chave_explicita else False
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
