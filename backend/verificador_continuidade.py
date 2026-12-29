"""
Verificador de Continuidade de Frase entre fatias com 4 modos configuráveis:
1. `decision_api` (padrão): Gemini Decision 2 (`gemini-decision-2`) via API com cofre 0600,
   quarentena própria no escopo `decisao`, degrau opcional `gemini-decision-1` e failover
   automático para Laya local → VAD acústico.
2. `laya_local`: Laya multilingual local sob demanda (failover imediato para VAD durante cold start).
3. `vad_acustico`: apenas heurística sintática local + VAD acústico v2 + overlap ±1s (<1ms).
4. `corte_seco`: corta no tempo exato e cola sem buffer de costura (0ms).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

import config as modulo_config
from registrador_logs import registrar_evento
from roteador_chaves_groq import (
    _gravar_json_atomico_restrito,
    mascarar_chave_api,
    redigir_segredos,
    roteador_chaves_groq,
    sanitizar_apelido_chave,
    validar_formato_chave_groq,
    verificar_permissao_restrita,
)
from trabalhador_laya_local import trabalhador_laya_local
from transcriber import extrair_delta_sobreposto

URL_DECISAO_GEMINI_PADRAO = "https://generativelanguage.googleapis.com/v1beta/decisions"
URL_MODELOS_GEMINI_PADRAO = "https://generativelanguage.googleapis.com/v1beta/models"
TIMEOUT_DECISAO_SEGUNDOS = 1.5
JANELA_PALAVRAS_CONTINUIDADE = 12
LIMIAR_CONFIANCA_FRASES_CORTADAS = 0.62

# Palavras de ligação típicas no final de uma frase interrompida no meio em PT-BR / EN
_PALAVRAS_CONECTORAS_FINAIS = {
    "de", "da", "do", "das", "dos", "em", "na", "no", "nas", "nos",
    "para", "pra", "por", "com", "sem", "sobre", "entre", "até", "ate",
    "que", "porque", "pois", "mas", "porém", "porem", "então", "entao",
    "quando", "onde", "como", "se", "ou", "e", "nem", "um", "uma", "o", "a", "os", "as",
    "the", "and", "or", "but", "to", "of", "for", "with", "that", "which", "if",
}


def _caminho_cofre_decisao() -> Path:
    return Path(modulo_config.DIRETORIO_BASE_APP) / "cofre_decisao.json"


def _ler_cofre_decisao() -> dict[str, Any]:
    caminho = _caminho_cofre_decisao()
    if not caminho.exists():
        return {"versao": 1, "provedores": {}}
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        if isinstance(dados, dict):
            return dados
    except Exception:
        pass
    return {"versao": 1, "provedores": {}}


def obter_chave_decisao() -> tuple[Optional[str], str, str]:
    """
    Resolve a chave da API de Decisão com precedência:
    1. Cofre seguro `~/.voice-transcription/cofre_decisao.json` (`0600`)
    2. Variáveis de ambiente (`GEMINI_DECISION_API_KEY` ou `GEMINI_API_KEY`)
    Retorna `(chave_api, apelido, origem)`.
    """
    cofre = _ler_cofre_decisao()
    provedores = cofre.get("provedores") or {}
    item = provedores.get("gemini_decision")
    if isinstance(item, dict):
        chave = str(item.get("chave_api") or "").strip()
        if chave:
            return chave, str(item.get("apelido") or "Gemini Decision"), "cofre"

    for nome_var in ("GEMINI_DECISION_API_KEY", "GEMINI_API_KEY"):
        valor = modulo_config.resolver_chave_api(nome_var)
        if valor and valor.strip():
            return valor.strip(), f"Variável {nome_var}", "ambiente"

    return None, "", "ausente"


def salvar_chave_decisao(chave_api: str, apelido: str = "Gemini Decision") -> dict[str, Any]:
    """Salva a chave da API de decisão no cofre `0600` (fora do Git) sem expor o segredo."""
    valida, detalhe = validar_formato_chave_groq(chave_api)
    if not valida:
        raise ValueError(detalhe)
    limpa = chave_api.strip()
    cofre = _ler_cofre_decisao()
    provedores = cofre.setdefault("provedores", {})
    provedores["gemini_decision"] = {
        "chave_api": limpa,
        "apelido": sanitizar_apelido_chave(apelido, "Gemini Decision"),
        "atualizado_em": datetime.datetime.now().astimezone().isoformat(),
    }
    _gravar_json_atomico_restrito(_caminho_cofre_decisao(), cofre)
    return obter_status_cofre_decisao()


def remover_chave_decisao() -> dict[str, Any]:
    """Remove a chave salva no cofre de decisão local."""
    cofre = _ler_cofre_decisao()
    (cofre.get("provedores") or {}).pop("gemini_decision", None)
    _gravar_json_atomico_restrito(_caminho_cofre_decisao(), cofre)
    return obter_status_cofre_decisao()


def obter_status_cofre_decisao() -> dict[str, Any]:
    """Retorna diagnóstico seguro (sem segredos) do verificador de continuidade e cofre."""
    cfg = modulo_config.obter_configuracoes()
    chave, apelido, origem = obter_chave_decisao()
    modelo_primario = str(getattr(cfg, "modelo_decisao_primario", "gemini-decision-2") or "gemini-decision-2")
    modelo_secundario = str(getattr(cfg, "modelo_decisao_secundario", "") or "")
    estado_prim = roteador_chaves_groq.obter_estado_identificador(
        f"decisao_{modelo_primario}", escopo="decisao"
    )
    return {
        "modo_ativo": str(getattr(cfg, "modo_verificador_continuidade", "decision_api") or "decision_api"),
        "chave_configurada": bool(chave),
        "chave_mascarada": mascarar_chave_api(chave or "") if chave else "",
        "apelido": apelido,
        "origem": origem,
        "cofre_permissao_segura": verificar_permissao_restrita(_caminho_cofre_decisao()),
        "modelo_primario": modelo_primario,
        "modelo_secundario": modelo_secundario,
        "url_customizada": str(getattr(cfg, "url_api_decisao", "") or ""),
        "multimodal_audio": bool(getattr(cfg, "decisao_multimodal_audio", False)),
        "estado_quarentena_primario": estado_prim,
        "laya_local_instalado": trabalhador_laya_local.esta_instalado(),
        "laya_local_estado": trabalhador_laya_local.estado,
    }


def _ultimas_palavras(texto: str, quantidade: int = JANELA_PALAVRAS_CONTINUIDADE) -> str:
    palavras = (texto or "").strip().split()
    return " ".join(palavras[-quantidade:])


def _primeiras_palavras(texto: str, quantidade: int = JANELA_PALAVRAS_CONTINUIDADE) -> str:
    palavras = (texto or "").strip().split()
    return " ".join(palavras[:quantidade])


def avaliar_heuristica_frase_cortada(texto: str) -> tuple[bool, float, str]:
    """
    Avaliação sintática ultra-rápida (<0.1ms) usada no modo `vad_acustico` e como
    failover final caso Decision 2 e Laya local estejam indisponíveis.
    """
    limpo = (texto or "").strip()
    if not limpo:
        return False, 0.0, "vazio"
    if limpo[-1] in ".?!…":
        return False, 0.08, "pontuacao_final_presente"
    palavras = limpo.split()
    if len(palavras) < 2:
        return False, 0.25, "trecho_muito_curto"
    ultima = re.sub(r"[^a-zA-ZÀ-ÿ0-9]+", "", palavras[-1]).lower()
    if limpo.endswith((",", ";", ":", "-", "—")):
        return True, 0.85, "termina_em_pontuacao_aberta"
    if ultima in _PALAVRAS_CONECTORAS_FINAIS:
        return True, 0.88, f"termina_em_conector:{ultima}"
    return False, 0.35, "sem_sinal_forte_corte"


def separar_cauda_incompleta(texto: str, max_palavras_cauda: int = 5) -> tuple[str, str]:
    """
    Divide um texto cuja frase final foi cortada em `(parte_pronta_para_colar, cauda_para_costura)`.
    Preserva o máximo de texto já concluído colando-o imediatamente no cursor e segura apenas
    o início da frase incompleta (até `max_palavras_cauda` palavras ou após o último `.?!`).
    """
    limpo = (texto or "").strip()
    if not limpo:
        return "", ""

    # Se houver pontuação de fechamento de frase antes do trecho final, segura somente o trecho após ela
    correspondencias = list(re.finditer(r"[.?!…]\s+", limpo))
    if correspondencias:
        corte = correspondencias[-1].end()
        pronta = limpo[:corte].strip()
        cauda = limpo[corte:].strip()
        if cauda and len(cauda.split()) <= max_palavras_cauda + 4:
            return pronta, cauda

    palavras = limpo.split()
    if len(palavras) <= max_palavras_cauda:
        return "", limpo
    pronta = " ".join(palavras[:-max_palavras_cauda]).strip()
    cauda = " ".join(palavras[-max_palavras_cauda:]).strip()
    return pronta, cauda


def _eh_numero_real(valor: Any) -> bool:
    """Aceita int/float reais e rejeita bool (que em Python herda de int)."""
    return isinstance(valor, (int, float)) and not isinstance(valor, bool)


def validar_url_api_decisao(url: str) -> tuple[bool, str]:
    """
    Valida `decision_api_url` impedindo envio de chave em HTTP texto plano externo.
    Permite vazio (usa padrão Google HTTPS), `https://...` ou `http://` estritamente loopback.
    """
    limpa = str(url or "").strip()
    if not limpa:
        return True, ""
    analisada = urlparse(limpa)
    esquema = (analisada.scheme or "").lower()
    host = (analisada.hostname or "").lower()
    if esquema == "https" and host:
        return True, limpa
    if esquema == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return True, limpa
    return False, "A URL da API de Decisão deve usar HTTPS (ou HTTP apenas em loopback local)."


def _host_eh_google_api(url: str) -> bool:
    """Verifica estritamente pelo hostname se a URL pertence à API oficial do Google."""
    host = (urlparse(url).hostname or "").lower()
    return host == "generativelanguage.googleapis.com" or host.endswith(".googleapis.com")


def extrair_prob_noul_resposta_gemini(dados: dict[str, Any], nome_decisao: str) -> Optional[float]:
    """Extrai probabilidade `noul` da resposta JSON da API Gemini Decisions."""
    if not isinstance(dados, dict):
        return None
    resultados = (
        dados.get("decisionResults")
        or dados.get("decision_results")
        or dados.get("decisions")
        or dados.get("results")
    )
    if isinstance(resultados, list):
        for item in resultados:
            if not isinstance(item, dict):
                continue
            if nome_decisao and item.get("name") and item.get("name") != nome_decisao:
                continue
            for campo in ("noul", "probability", "score", "confidence"):
                valor = item.get(campo)
                if _eh_numero_real(valor):
                    return float(valor)
            noul_obj = item.get("noulResult") or item.get("noul_result")
            if isinstance(noul_obj, dict):
                for campo in ("probability", "score", "noul", "yesProbability"):
                    if _eh_numero_real(noul_obj.get(campo)):
                        return float(noul_obj[campo])
    if _eh_numero_real(dados.get("noul")):
        return float(dados["noul"])
    if _eh_numero_real(dados.get("confidence")):
        return float(dados["confidence"])
    respostas_map = dados.get("answers")
    if isinstance(respostas_map, dict) and nome_decisao in respostas_map:
        sub = respostas_map[nome_decisao]
        if isinstance(sub, dict) and _eh_numero_real(sub.get("noul")):
            return float(sub["noul"])
    return None


def extrair_escolha_resposta_gemini(dados: dict[str, Any], nome_decisao: str) -> Optional[str]:
    """Extrai a opção escolhida em uma decisão `CHOICE` da API Gemini Decisions."""
    resultados = dados.get("decisionResults") or dados.get("decision_results") or dados.get("results")
    if isinstance(resultados, list):
        for item in resultados:
            if not isinstance(item, dict):
                continue
            if nome_decisao and item.get("name") and item.get("name") != nome_decisao:
                continue
            for campo in ("choice", "selectedChoice", "selected_choice", "value"):
                valor = item.get(campo)
                if isinstance(valor, str) and valor.strip():
                    return valor.strip()
            choice_obj = item.get("choiceResult") or item.get("choice_result")
            if isinstance(choice_obj, dict):
                for campo in ("choice", "selectedChoice", "selected_choice", "label"):
                    if isinstance(choice_obj.get(campo), str):
                        return str(choice_obj[campo]).strip()
    if isinstance(dados.get("choice"), str):
        return str(dados["choice"]).strip()
    return None


class VerificadorContinuidadeFrase:
    """
    Decide se uma fatia terminou no meio de uma frase/palavra e costura fronteiras
    com cadeia configurável de failover: `Gemini Decision 2 → (Decision 1) → Laya Local → VAD`.
    """

    def __init__(
        self,
        roteador_quarentena=None,
        trabalhador_laya=None,
    ) -> None:
        self._roteador = roteador_quarentena or roteador_chaves_groq
        self._laya = trabalhador_laya or trabalhador_laya_local

    async def _chamar_api_decisao_noul(
        self,
        chave_api: str,
        modelo: str,
        trecho_final: str,
        url_customizada: str = "",
        timeout_segundos: float = TIMEOUT_DECISAO_SEGUNDOS,
    ) -> dict[str, Any]:
        """Executa uma chamada `NOUL` à API Gemini Decisions (ou URL compatível segura)."""
        url_candidata = (url_customizada or "").strip()
        if url_candidata:
            valida, detalhe_url = validar_url_api_decisao(url_candidata)
            if not valida:
                return {
                    "ok": False,
                    "codigo_http": 0,
                    "tempo_ms": 0,
                    "erro": detalhe_url,
                }
            url = detalhe_url
        else:
            url = URL_DECISAO_GEMINI_PADRAO

        eh_google = _host_eh_google_api(url)
        cabecalhos = (
            {"x-goog-api-key": chave_api, "Content-Type": "application/json"}
            if eh_google
            else {"Authorization": f"Bearer {chave_api}", "Content-Type": "application/json"}
        )
        payload = {
            "model": modelo,
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                "Trecho final de uma fatia de ditado por voz em andamento:\n"
                                f"\"{trecho_final}\""
                            )
                        }
                    ]
                }
            ],
            "decisions": [
                {
                    "name": "frase_cortada",
                    "decision_type": "NOUL",
                    "description": (
                        "Responda positivo se o trecho acima terminar abruptamente no meio de uma "
                        "frase, ideia ou palavra incompleta que precisa esperar a próxima fatia."
                    ),
                }
            ],
        }

        inicio = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout_segundos) as cliente:
                resp = await cliente.post(url, headers=cabecalhos, json=payload)
            tempo_ms = int((time.monotonic() - inicio) * 1000)
            if resp.status_code == 200:
                dados = resp.json()
                prob = extrair_prob_noul_resposta_gemini(dados, "frase_cortada")
                if prob is None:
                    return {
                        "ok": False,
                        "codigo_http": 200,
                        "tempo_ms": tempo_ms,
                        "erro": "Resposta de decisão sem score NOUL",
                    }
                return {
                    "ok": True,
                    "codigo_http": 200,
                    "prob_cortada": prob,
                    "tempo_ms": tempo_ms,
                }
            return {
                "ok": False,
                "codigo_http": int(resp.status_code),
                "tempo_ms": tempo_ms,
                "erro": redigir_segredos(f"HTTP {resp.status_code}: {resp.text[:120]}"),
            }
        except (httpx.TimeoutException, httpx.ConnectError) as erro_rede:
            return {
                "ok": False,
                "codigo_http": 0,
                "tempo_ms": int((time.monotonic() - inicio) * 1000),
                "erro": f"Rede/Timeout ({type(erro_rede).__name__})",
            }
        except Exception as erro:
            return {
                "ok": False,
                "codigo_http": 0,
                "tempo_ms": int((time.monotonic() - inicio) * 1000),
                "erro": f"Exceção ({type(erro).__name__})",
            }

    async def _consultar_laya_local_noul(
        self, trecho_final: str, timeout_segundos: float = TIMEOUT_DECISAO_SEGUNDOS
    ) -> dict[str, Any]:
        """Executa a pergunta NOUL no Laya local em thread separada sem bloquear o loop async."""
        perguntas = {
            "frase_cortada": {
                "type": "noul",
                "instructions": (
                    "O trecho de fala a seguir terminou cortado no meio de uma frase ou palavra incompleta?"
                ),
            }
        }
        inicio = time.monotonic()
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(
                    self._laya.consultar_decisao,
                    trecho_final,
                    perguntas,
                    timeout_segundos,
                ),
                timeout=max(0.6, float(timeout_segundos) + 0.5),
            )
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "carregando": False,
                "tempo_ms": int((time.monotonic() - inicio) * 1000),
                "erro": f"Timeout de segurança no Laya local ({timeout_segundos}s)",
            }
        tempo_ms = int((time.monotonic() - inicio) * 1000)
        if res.get("ok"):
            respostas = res.get("respostas")
            if not isinstance(respostas, dict):
                return {
                    "ok": False,
                    "carregando": False,
                    "tempo_ms": tempo_ms,
                    "erro": "Payload de respostas inválido do Laya local",
                }
            item = respostas.get("frase_cortada")
            if not isinstance(item, dict):
                return {
                    "ok": False,
                    "carregando": False,
                    "tempo_ms": tempo_ms,
                    "erro": "Campo frase_cortada ausente no Laya local",
                }
            valor_noul = item.get("noul")
            if not _eh_numero_real(valor_noul):
                try:
                    prob = float(valor_noul)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    return {
                        "ok": False,
                        "carregando": False,
                        "tempo_ms": tempo_ms,
                        "erro": "Valor noul inválido no Laya local",
                    }
            else:
                prob = float(valor_noul)
            return {
                "ok": True,
                "prob_cortada": prob,
                "tempo_ms": tempo_ms,
            }
        return {
            "ok": False,
            "carregando": bool(res.get("carregando")),
            "tempo_ms": tempo_ms,
            "erro": str(res.get("motivo") or "Laya local indisponível"),
        }

    async def verificar_frase_cortada(
        self,
        texto_fatia: str,
        modo_forcado: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Analisa as últimas ~12 palavras da fatia e decide se a frase terminou cortada.
        Segue estritamente a cadeia de failover configurada sem jamais travar a transcrição.
        """
        cfg = modulo_config.obter_configuracoes()
        modo = (
            modo_forcado
            or str(getattr(cfg, "modo_verificador_continuidade", "decision_api") or "decision_api")
        ).strip().lower()

        trecho = _ultimas_palavras(texto_fatia, JANELA_PALAVRAS_CONTINUIDADE)
        if not trecho or modo == "corte_seco":
            return {
                "cortada": False,
                "confianca": 0.0,
                "motor": "corte_seco",
                "failover": False,
                "tempo_ms": 0,
            }

        # Atalho inteligente: se já termina em pontuação clara (`.` / `?` / `!`), evita gastar API à toa!
        if trecho[-1] in ".?!…":
            return {
                "cortada": False,
                "confianca": 0.05,
                "motor": "atalho_pontuacao",
                "failover": False,
                "tempo_ms": 0,
            }

        if modo == "vad_acustico":
            cortada, conf, motivo = avaliar_heuristica_frase_cortada(trecho)
            return {
                "cortada": cortada,
                "confianca": conf,
                "motor": "vad_acustico",
                "motivo": motivo,
                "failover": False,
                "tempo_ms": 0,
            }

        failover_motivos: list[str] = []

        # 1. Primário: Gemini Decision 2 (e degrau opcional secundário, ex.: gemini-decision-1)
        if modo == "decision_api":
            chave_api, _apelido, _origem = obter_chave_decisao()
            url_custom = str(getattr(cfg, "url_api_decisao", "") or "")
            modelos_api = [
                str(getattr(cfg, "modelo_decisao_primario", "gemini-decision-2") or "gemini-decision-2")
            ]
            mod_sec = str(getattr(cfg, "modelo_decisao_secundario", "") or "").strip()
            if mod_sec and mod_sec not in modelos_api:
                modelos_api.append(mod_sec)

            if chave_api:
                for modelo_atual in modelos_api:
                    id_molho = f"decisao_{modelo_atual}"
                    if not self._roteador.chave_disponivel_no_escopo(id_molho, escopo="decisao"):
                        failover_motivos.append(f"{modelo_atual}: em quarentena")
                        continue

                    res_api = await self._chamar_api_decisao_noul(
                        chave_api=chave_api,
                        modelo=modelo_atual,
                        trecho_final=trecho,
                        url_customizada=url_custom,
                    )
                    if res_api.get("ok"):
                        self._roteador.registrar_sucesso(id_molho, escopo="decisao")
                        prob = float(res_api["prob_cortada"])
                        return {
                            "cortada": prob >= LIMIAR_CONFIANCA_FRASES_CORTADAS,
                            "confianca": round(prob, 4),
                            "motor": modelo_atual,
                            "failover": bool(failover_motivos),
                            "failover_motivos": failover_motivos,
                            "tempo_ms": res_api.get("tempo_ms", 0),
                        }

                    cod = int(res_api.get("codigo_http") or 0)
                    erro_txt = str(res_api.get("erro") or "erro desconhecido")
                    failover_motivos.append(f"{modelo_atual}: {erro_txt}")
                    self._roteador.registrar_erro(
                        id_molho,
                        motivo=f"Decisão {modelo_atual}: {erro_txt}",
                        codigo_http=cod,
                        cota_esgotada=(cod == 429),
                        chave_invalida=(cod == 401),
                        escopo="decisao",
                    )
                    registrar_evento(
                        "verificador_continuidade",
                        "failover",
                        f"Failover após falha em {modelo_atual}",
                        nivel="WARNING",
                        modelo=modelo_atual,
                        codigo_http=cod,
                        motivo=erro_txt[:120],
                    )
            else:
                failover_motivos.append("chave_decisao_ausente")

        # 2. Failover (ou modo primário) -> Laya Local sob demanda
        if modo in ("decision_api", "laya_local"):
            res_laya = await self._consultar_laya_local_noul(trecho)
            if res_laya.get("ok"):
                prob = float(res_laya["prob_cortada"])
                if modo == "decision_api":
                    registrar_evento(
                        "verificador_continuidade",
                        "failover_laya_ok",
                        "Failover atendido pelo Laya local",
                        prob=round(prob, 3),
                        tempo_ms=res_laya.get("tempo_ms", 0),
                    )
                return {
                    "cortada": prob >= LIMIAR_CONFIANCA_FRASES_CORTADAS,
                    "confianca": round(prob, 4),
                    "motor": "laya_local",
                    "failover": modo == "decision_api",
                    "failover_motivos": failover_motivos,
                    "tempo_ms": res_laya.get("tempo_ms", 0),
                }
            motivo_laya = str(res_laya.get("erro") or "laya_indisponivel")
            failover_motivos.append(f"laya_local: {motivo_laya}")
            registrar_evento(
                "verificador_continuidade",
                "failover_vad",
                "Failover para VAD acústico/heurística local",
                nivel="INFO" if res_laya.get("carregando") else "WARNING",
                carregando=bool(res_laya.get("carregando")),
                motivo=motivo_laya[:120],
            )

        # 3. Contingência imediata: VAD acústico + heurística sintática (<1ms)
        cortada, conf, motivo_h = avaliar_heuristica_frase_cortada(trecho)
        return {
            "cortada": cortada,
            "confianca": conf,
            "motor": "vad_acustico",
            "motivo": motivo_h,
            "failover": True,
            "failover_motivos": failover_motivos,
            "tempo_ms": 0,
        }

    def costurar_fronteira(self, cauda_anterior: str, nova_fatia: str) -> str:
        """Emenda a cauda retida da fatia anterior com o início da nova fatia sem duplicar palavras."""
        cauda = (cauda_anterior or "").strip()
        nova = (nova_fatia or "").strip()
        if not cauda:
            return nova
        if not nova:
            return cauda
        mesclado, _delta = extrair_delta_sobreposto(cauda, nova)
        return mesclado.strip()

    async def testar_conexao_decision(self, modelo: Optional[str] = None) -> dict[str, Any]:
        """Executa 1 decisão real curta para validar a chave do cofre e liberar quarentena."""
        cfg = modulo_config.obter_configuracoes()
        chave_api, apelido, origem = obter_chave_decisao()
        modelo_alvo = modelo or str(
            getattr(cfg, "modelo_decisao_primario", "gemini-decision-2") or "gemini-decision-2"
        )
        if not chave_api:
            return {
                "ok": False,
                "modelo": modelo_alvo,
                "detalhe": "Nenhuma chave configurada no cofre de decisão.",
            }
        res = await self._chamar_api_decisao_noul(
            chave_api=chave_api,
            modelo=modelo_alvo,
            trecho_final="Eu preciso que você faça a",
            url_customizada=str(getattr(cfg, "url_api_decisao", "") or ""),
            timeout_segundos=6.0,
        )
        id_molho = f"decisao_{modelo_alvo}"
        if res.get("ok"):
            self._roteador.registrar_sucesso(id_molho, escopo="decisao")
            return {
                "ok": True,
                "modelo": modelo_alvo,
                "origem": origem,
                "apelido": apelido,
                "tempo_ms": res.get("tempo_ms", 0),
                "prob_teste": res.get("prob_cortada"),
                "detalhe": f"{modelo_alvo} respondeu HTTP 200 em {res.get('tempo_ms', 0)}ms.",
            }
        return {
            "ok": False,
            "modelo": modelo_alvo,
            "codigo_http": res.get("codigo_http", 0),
            "tempo_ms": res.get("tempo_ms", 0),
            "detalhe": redigir_segredos(str(res.get("erro") or "Falha ao consultar API de decisão")),
        }


verificador_continuidade = VerificadorContinuidadeFrase()
