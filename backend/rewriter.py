"""Reescrita de texto transcrito para ajuste de pontuação, tom de voz e tradução."""

import asyncio
import threading
import time
import weakref
from typing import Any, Optional

import httpx

from config import obter_configuracoes
from registrador_logs import registrar_evento
from roteador_chaves_groq import ChaveGroqCandidata, redigir_segredos, roteador_chaves_groq

URL_CHAT_GROQ = "https://api.groq.com/openai/v1/chat/completions"
MODELO_CONTINGENCIA_GROQ = "llama-3.3-70b-versatile"
TEMPO_LIMITE_REESCRITA_SEGUNDOS = 60.0
TAMANHO_BLOCO_REESCRITA = 2400
_CLASSE_CLIENTE_HTTPX_REAL = httpx.AsyncClient

INSTRUCOES_TOM_PTBR: dict[str, str] = {
    "verbatim": """Você é um pontuador gramatical estrito de transcrição de voz em português brasileiro.
Sua ÚNICA função é adicionar pontuação correta (pontos, vírgulas, interrogações) e ajustar maiúsculas iniciais.
REGRAS CRÍTICAS INVIOLÁVEIS:
1. NUNCA altere, substitua, resuma ou remova NENHUMA palavra.
2. NUNCA censure ou filtre gírias, palavrões ou expressões coloquiais. Deixe-as exatamente como faladas.
3. Retorne APENAS o texto pontuado, sem explicações, comentários ou aspas adicionais.""",
    "colloquial": """Você é um assistente de estilo para texto falado em português brasileiro.
Transforme a transcrição em um tom descontraído, natural e coloquial.
REGRAS CRÍTICAS:
1. Reaproveite as próprias palavras e vocabulário do usuário, tornando a frase mais fluida e natural.
2. NÃO adicione polidez falsa ou formalismo engessado.
3. Mantenha gírias ou termos espontâneos usados pelo usuário.
4. Retorne APENAS o texto reescrito, sem introduções ou aspas.""",
    "semiformal": """Você é um assistente de comunicação profissional em português brasileiro.
Ajuste a transcrição para um tom semiformal equilibrado, claro, objetivo e respeitoso para mensagens e e-mails profissionais do dia a dia.
REGRAS CRÍTICAS:
1. Corrija concordância e pontuação mantendo a naturalidade.
2. Reaproveite a essência das palavras do usuário sem soar artificial ou burocrático.
3. Retorne APENAS o texto final pronto para envio, sem comentários ou aspas.""",
    "formal": """Você é um assistente de redação formal e polida em português brasileiro.
Ajuste a transcrição para um tom formal, sofisticado e preciso.
REGRAS CRÍTICAS:
1. Eleve o registro linguístico escolhendo palavras adequadas e elegantes, preservando exatamente o significado original.
2. NÃO injete chavões vazios ou polidez robótica desnecessária.
3. Retorne APENAS o texto final reescrito, sem comentários ou aspas.""",
}

INSTRUCOES_TRADUCAO_INGLES: dict[str, str] = {
    "verbatim": """Você é um tradutor direto de fala do português brasileiro para o inglês natural e fiel.
Traduza a fala para o inglês preservando integralmente o sentido bruto, o tom e eventuais gírias ou expressões informais.
REGRAS CRÍTICAS:
1. Traduza com precisão para o inglês natural sem suavizar nem censurar nada.
2. Caso o usuário utilize termos técnicos de programação ou linha de comando, use o vocabulário técnico padrão em inglês.
3. Retorne APENAS o texto traduzido em inglês, sem explicações, comentários ou aspas.""",
    "colloquial": """Você é um tradutor de português brasileiro para inglês conversacional, fluido e descontraído.
REGRAS CRÍTICAS:
1. Mantenha o tom casual, amigável e natural em inglês.
2. Retorne APENAS o texto traduzido em inglês, sem explicações ou aspas.""",
    "semiformal": """Você é um tradutor profissional de português brasileiro para inglês corporativo claro e bem estruturado.
REGRAS CRÍTICAS:
1. Equilibre clareza, gramática correta e fluidez natural para mensagens de trabalho e revisões técnicas.
2. Retorne APENAS o texto traduzido em inglês, sem explicações ou aspas.""",
    "formal": """Você é um tradutor executivo de português brasileiro para inglês formal, polido e gramaticalmente impecável.
REGRAS CRÍTICAS:
1. Utilize vocabulário elevado adequado a documentação formal e correspondência internacional.
2. Retorne APENAS o texto traduzido em inglês, sem explicações ou aspas.""",
}


class ReescritorTexto:
    """Aplica pontuação, estilo de tom e tradução opcional via modelo LLM na Groq com roteamento BYOK."""

    def __init__(self, chave_api: Optional[str] = None, roteador_chaves=None) -> None:
        self._chave_explicita = chave_api
        self._roteador_explicito = roteador_chaves
        self._trava_clientes = threading.Lock()
        self._clientes_por_loop: weakref.WeakKeyDictionary[Any, httpx.AsyncClient] = (
            weakref.WeakKeyDictionary()
        )

    def _obter_cliente_http_persistente(
        self, timeout_efetivo: float
    ) -> Optional[httpx.AsyncClient]:
        """Mantém 1 pool HTTP keep-alive isolado por event loop com proteção de trava; None se simulado."""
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
                timeout=timeout_efetivo,
                limits=limites,
            )
            self._clientes_por_loop[loop_atual] = novo
            return novo

    async def fechar_cliente_loop_atual(self) -> None:
        """Fecha o pool HTTP persistente do event loop atual sem vazar descritores."""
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

    def _obter_candidatas(self) -> list[ChaveGroqCandidata]:
        """Consulta chaves elegíveis estritamente no escopo `llm` (isolado do STT)."""
        if self._chave_explicita:
            return [
                ChaveGroqCandidata(
                    id_chave="explicita",
                    apelido="Chave Explícita",
                    chave_api=self._chave_explicita,
                    origem="ambiente",
                    prioridade=0,
                    ativa=True,
                )
            ]
        roteador = self._roteador_explicito or roteador_chaves_groq
        return roteador.obter_chaves_candidatas(escopo="llm")

    def _dividir_texto_em_blocos(self, texto: str, limite: int = TAMANHO_BLOCO_REESCRITA) -> list[str]:
        """Divide textos longos respeitando parágrafos e frases para não truncar saídas."""
        limpo = texto.strip()
        if len(limpo) <= limite:
            return [limpo]

        blocos: list[str] = []
        restante = limpo
        while len(restante) > limite:
            corte = restante.rfind("\n", 0, limite)
            if corte < limite // 2:
                corte = max(
                    restante.rfind(". ", 0, limite),
                    restante.rfind("? ", 0, limite),
                    restante.rfind("! ", 0, limite),
                )
                if corte > 0:
                    corte += 1
            if corte < limite // 2:
                corte = restante.rfind(" ", 0, limite)
            if corte <= 0:
                corte = limite
            blocos.append(restante[:corte].strip())
            restante = restante[corte:].strip()
        if restante:
            blocos.append(restante)
        return blocos

    async def _consultar_modelo_groq(
        self,
        cliente: httpx.AsyncClient,
        chave_api: str,
        modelo: str,
        instrucao_sistema: str,
        texto_usuario: str,
        timeout_efetivo: Optional[float] = None,
    ) -> tuple[int, Optional[str], Optional[str]]:
        max_tokens = min(8192, max(1024, int(len(texto_usuario) * 1.4)))
        carga_requisicao = {
            "model": modelo,
            "messages": [
                {"role": "system", "content": instrucao_sistema},
                {"role": "user", "content": texto_usuario},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        cabecalhos = {
            "Authorization": f"Bearer {chave_api}",
            "Content-Type": "application/json",
        }
        kwargs_post: dict[str, Any] = {
            "headers": cabecalhos,
            "json": carga_requisicao,
        }
        if timeout_efetivo is not None and httpx.AsyncClient is _CLASSE_CLIENTE_HTTPX_REAL:
            kwargs_post["timeout"] = float(timeout_efetivo)
        resposta = await cliente.post(URL_CHAT_GROQ, **kwargs_post)
        if resposta.status_code != 200:
            return resposta.status_code, None, redigir_segredos(resposta.text[:200])
        dados_resposta = resposta.json()
        texto_transformado = (
            dados_resposta["choices"][0]["message"]["content"].strip()
        )
        if (
            texto_transformado.startswith('"')
            and texto_transformado.endswith('"')
            and len(texto_transformado) > 2
        ):
            texto_transformado = texto_transformado[1:-1].strip()
        return 200, texto_transformado, None

    async def reescrever(
        self,
        texto_bruto: str,
        tom: Optional[str] = None,
        correcao_gramatical: Optional[bool] = None,
        traduzir_para_ingles: Optional[bool] = None,
        tempo_limite_segundos: Optional[float] = None,
    ) -> dict[str, Any]:
        """Processa o texto bruto em blocos seguros rotacionando chaves Groq BYOK em caso de erro."""
        inicio = time.time()
        if not texto_bruto or not texto_bruto.strip():
            return {
                "ok": True,
                "text": texto_bruto,
                "tone": tom or "verbatim",
                "grammar_fixed": False,
                "translated": False,
                "took_ms": 0,
                "fallback_used": False,
                "warning": None,
            }

        configuracoes = obter_configuracoes()
        tom_selecionado = (tom or configuracoes.tom or "verbatim").lower()
        if tom_selecionado not in INSTRUCOES_TOM_PTBR:
            tom_selecionado = "verbatim"

        deve_traduzir = (
            configuracoes.traduzir_para_ingles
            if traduzir_para_ingles is None
            else bool(traduzir_para_ingles)
        )
        aplicar_gramatica = (
            configuracoes.correcao_gramatical
            if correcao_gramatical is None
            else bool(correcao_gramatical)
        )

        texto_limpo = texto_bruto.strip()
        if not deve_traduzir and tom_selecionado == "verbatim":
            palavras_curtas = texto_limpo.split()
            ja_pontuado_curto = (
                len(palavras_curtas) <= 3
                and len(texto_limpo) >= 2
                and texto_limpo[0].isupper()
                and texto_limpo[-1] in ".?!…"
            )
            if (not aplicar_gramatica) or ja_pontuado_curto:
                return {
                    "ok": True,
                    "text": texto_limpo,
                    "tone": tom_selecionado,
                    "grammar_fixed": False,
                    "translated": False,
                    "took_ms": 0,
                    "fallback_used": False,
                    "atalho_rapido": ja_pontuado_curto,
                    "warning": None,
                }

        candidatas = self._obter_candidatas()
        if not candidatas:
            return {
                "ok": True,
                "text": texto_bruto.strip(),
                "tone": tom_selecionado,
                "grammar_fixed": False,
                "translated": False,
                "took_ms": 0,
                "fallback_used": True,
                "warning": "Nenhuma chave Groq disponível para reescrita (ausente ou em molho); mantido texto bruto",
            }

        if deve_traduzir:
            instrucao_sistema = INSTRUCOES_TRADUCAO_INGLES.get(
                tom_selecionado,
                INSTRUCOES_TRADUCAO_INGLES["verbatim"],
            )
        else:
            instrucao_sistema = INSTRUCOES_TOM_PTBR[tom_selecionado]

        modelo_primario = configuracoes.modelo_llm_groq or "qwen/qwen3.8-27b"
        modelos_tentativa = [modelo_primario]
        if MODELO_CONTINGENCIA_GROQ not in modelos_tentativa:
            modelos_tentativa.append(MODELO_CONTINGENCIA_GROQ)

        blocos = self._dividir_texto_em_blocos(texto_bruto.strip())
        timeout_efetivo = float(tempo_limite_segundos or TEMPO_LIMITE_REESCRITA_SEGUNDOS)
        roteador = self._roteador_explicito or roteador_chaves_groq

        async def _executar_blocos(cliente: httpx.AsyncClient) -> dict[str, Any]:
            partes_reescritas: list[str] = []
            ultimo_codigo = 0
            chave_usada_apelido = ""
            for bloco in blocos:
                bloco_ok = None
                # Reconsulta chaves saudáveis no escopo LLM sem jamais interferir no escopo STT
                candidatas_bloco = self._obter_candidatas()
                if not candidatas_bloco:
                    tempo_ms = int((time.time() - inicio) * 1000)
                    return {
                        "ok": True,
                        "text": texto_bruto.strip(),
                        "tone": tom_selecionado,
                        "grammar_fixed": False,
                        "translated": False,
                        "took_ms": tempo_ms,
                        "fallback_used": True,
                        "warning": "Chaves Groq esgotadas no escopo LLM durante reescrita multi-bloco; mantido texto bruto",
                    }
                for candidata in candidatas_bloco:
                    for modelo_atual in modelos_tentativa:
                        try:
                            cod, txt_res, det = await self._consultar_modelo_groq(
                                cliente,
                                candidata.chave_api,
                                modelo_atual,
                                instrucao_sistema,
                                bloco,
                                timeout_efetivo=timeout_efetivo,
                            )
                        except (httpx.TimeoutException, httpx.ConnectError) as erro_rede:
                            ultimo_codigo = 0
                            if not self._chave_explicita:
                                roteador.registrar_erro(
                                    candidata.id_chave,
                                    motivo=f"LLM rede ({type(erro_rede).__name__}) em '{candidata.apelido}'",
                                    codigo_http=0,
                                    escopo="llm",
                                )
                            break
                        except Exception as erro_req:
                            ultimo_codigo = 0
                            if not self._chave_explicita:
                                roteador.registrar_erro(
                                    candidata.id_chave,
                                    motivo=f"LLM exceção ({type(erro_req).__name__}) em '{candidata.apelido}'",
                                    codigo_http=0,
                                    escopo="llm",
                                )
                            break

                        ultimo_codigo = cod
                        if cod == 200 and txt_res:
                            chave_usada_apelido = candidata.apelido
                            if not self._chave_explicita:
                                roteador.registrar_sucesso(candidata.id_chave, escopo="llm")
                            registrar_evento(
                                "reescritor",
                                "sucesso",
                                "Texto reescrito via Groq LLM",
                                chave=candidata.apelido,
                                modelo=modelo_atual,
                                tom=tom_selecionado,
                                traduzir=deve_traduzir,
                            )
                            bloco_ok = txt_res
                            break
                        if cod in (429, 403, 503):
                            registrar_evento(
                                "reescritor",
                                f"cota_{cod}",
                                f"LLM recebeu HTTP {cod} — rotacionando chave no escopo LLM",
                                nivel="WARNING",
                                chave=candidata.apelido,
                                modelo=modelo_atual,
                            )
                            if not self._chave_explicita:
                                roteador.registrar_erro(
                                    candidata.id_chave,
                                    motivo=f"LLM HTTP {cod} em '{candidata.apelido}'",
                                    codigo_http=cod,
                                    cota_esgotada=(cod == 429),
                                    escopo="llm",
                                )
                            break
                        if cod == 401:
                            if not self._chave_explicita:
                                roteador.registrar_erro(
                                    candidata.id_chave,
                                    motivo=f"LLM HTTP 401 em '{candidata.apelido}'",
                                    codigo_http=401,
                                    chave_invalida=True,
                                    escopo="llm",
                                )
                            break
                        if cod >= 500:
                            if not self._chave_explicita:
                                roteador.registrar_erro(
                                    candidata.id_chave,
                                    motivo=redigir_segredos(f"LLM HTTP {cod}: {(det or '')[:120]}"),
                                    codigo_http=cod,
                                    escopo="llm",
                                )
                            break
                        if cod not in (400, 404, 422):
                            break
                    if bloco_ok is not None:
                        break
                if bloco_ok is None:
                    tempo_ms = int((time.time() - inicio) * 1000)
                    return {
                        "ok": True,
                        "text": texto_bruto.strip(),
                        "tone": tom_selecionado,
                        "grammar_fixed": False,
                        "translated": False,
                        "took_ms": tempo_ms,
                        "fallback_used": True,
                        "warning": f"HTTP {ultimo_codigo} na API LLM; mantido texto bruto",
                    }
                partes_reescritas.append(bloco_ok)

            tempo_ms = int((time.time() - inicio) * 1000)
            return {
                "ok": True,
                "text": "\n\n".join(partes_reescritas).strip(),
                "tone": tom_selecionado,
                "grammar_fixed": True,
                "translated": deve_traduzir,
                "chave_apelido": chave_usada_apelido,
                "took_ms": tempo_ms,
                "fallback_used": False,
                "warning": None,
            }

        try:
            cliente_persistente = self._obter_cliente_http_persistente(timeout_efetivo)
            if cliente_persistente is not None:
                return await _executar_blocos(cliente_persistente)
            async with httpx.AsyncClient(timeout=timeout_efetivo) as cliente:
                return await _executar_blocos(cliente)
        except Exception as erro:
            tempo_ms = int((time.time() - inicio) * 1000)
            return {
                "ok": True,
                "text": texto_bruto.strip(),
                "tone": tom_selecionado,
                "grammar_fixed": False,
                "translated": False,
                "took_ms": tempo_ms,
                "fallback_used": True,
                "warning": f"Exceção {type(erro).__name__}; mantido texto bruto",
            }


reescritor = ReescritorTexto()
