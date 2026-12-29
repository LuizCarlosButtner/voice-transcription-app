import asyncio
import json
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

import pyperclip
from pynput import keyboard

import config as modulo_config
from active_app import (
    encontrar_editavel_focado,
    obter_aplicativo_ativo,
    possui_campo_texto_focado,
)
from animacoes_insercao import motor_animacoes_insercao
from central_notificacoes import central_notificacoes
from config import DIRETORIO_AUDIOS, obter_configuracoes
from history import gerenciador_historico
from input_hunter import (
    cacar_input_visivel,
    focar_elemento,
    limpar_cache_campo_ax,
    obter_coordenada_cursor_ou_campo_focado,
)
from inserter import inseridor
from metricas_desempenho import coletor_desempenho
from prompt_modal import exibir_alerta_selecao_campo
from protocolo_inicializacao import protocolo_inicializacao
from recorder import arquivo_possui_fala_real, gravador
from rewriter import reescritor
from roteador_chaves_groq import redigir_segredos, roteador_chaves_groq
from registrador_logs import registrar_evento
from transcriber import (
    extrair_delta_sobreposto,
    filtrar_alucinacao_whisper,
    transcritor,
)
from verificador_continuidade import (
    separar_cauda_incompleta,
    verificador_continuidade,
)

_DIRETORIO_AUDIOS_INICIAL = DIRETORIO_AUDIOS
_MAX_AUTO_REINICIOS_JANELA = 3
_JANELA_AUTO_REINICIO_SEGUNDOS = 300.0
_LIMITE_TECLA_PRESA_SEGUNDOS = 10.0

_ROTULOS_PROVEDORES_CURTOS = {
    "groq": "Groq",
    "apple_speech": "Apple Nativo",
    "whisper_local": "Whisper Local",
    "sensevoice": "SenseVoice",
}


def _rotular_provedor(nome_provedor: str, chave_apelido: Optional[str] = None) -> str:
    """Converte identificador técnico do provedor em rótulo amigável em PT-BR (com apelido da chave Groq)."""
    if not nome_provedor:
        return "Local"
    base = nome_provedor.split(":", 1)[0]
    rotulo = _ROTULOS_PROVEDORES_CURTOS.get(base, base)
    if base == "groq" and chave_apelido:
        return f"{rotulo} · {chave_apelido}"
    if ":" in nome_provedor:
        return f"{rotulo} ({nome_provedor.split(':', 1)[1]})"
    return rotulo


def calcular_duracao_recuperacao_segundos(
    duracao_audio_ms: int, configuracoes=None
) -> int:
    """
    Calcula a duração do toast/bolha 'Clique para copiar':
    - Gravação < limiar (padrão 5 min / 300s): 30s (`duracao_bolha_recuperacao_segundos`);
    - Gravação >= limiar (padrão 5 min / 300s): 60s (`duracao_bolha_recuperacao_longa_segundos`).
    """
    cfg = configuracoes or obter_configuracoes()
    limiar_seg = max(30, int(getattr(cfg, "limiar_gravacao_longa_segundos", 300) or 300))
    dur_normal = max(5, int(getattr(cfg, "duracao_bolha_recuperacao_segundos", 30) or 30))
    dur_longa = max(
        dur_normal,
        int(getattr(cfg, "duracao_bolha_recuperacao_longa_segundos", 60) or 60),
    )
    if int(duracao_audio_ms or 0) >= (limiar_seg * 1000):
        return dur_longa
    return dur_normal


def _obter_diretorio_audios() -> Path:
    """Obtém dinamicamente o diretório de áudios respeitando redirecionamentos em testes."""
    if DIRETORIO_AUDIOS != _DIRETORIO_AUDIOS_INICIAL:
        return DIRETORIO_AUDIOS
    return modulo_config.DIRETORIO_AUDIOS


class SessaoStreamingFatias:
    """
    Pipeline FIFO por sessão que transcreve cada fatia assim que ela é salva no disco
    (enquanto o usuário ainda fala), deduplica a fronteira ±1s e insere o delta no cursor.
    """

    def __init__(
        self,
        id_sessao: str,
        servico_ref: "ServicoVoz",
        info_app: dict,
        idioma: str,
        tom: str,
        correcao_gramatical: bool,
        deve_traduzir: bool,
        inserir_progressivo: bool,
        reescrever_por_fatia: bool,
    ) -> None:
        self.id_sessao = id_sessao
        self._servico = servico_ref
        self.info_app = dict(info_app or {})
        self.idioma = idioma
        self.tom = tom
        self.correcao_gramatical = bool(correcao_gramatical)
        self.deve_traduzir = bool(deve_traduzir)
        self.inserir_progressivo = bool(inserir_progressivo)
        self.reescrever_por_fatia = bool(reescrever_por_fatia)

        self._fila: queue.Queue = queue.Queue()
        self._caminhos_enfileirados: set[str] = set()
        self._cancelada = threading.Event()
        self._concluida = threading.Event()
        self._encerrar_solicitado = False
        self._trava = threading.Lock()
        self._thread: Optional[threading.Thread] = None

        self.fatias_processadas: int = 0
        self.fatias_silenciosas: int = 0
        self.texto_bruto_acumulado: str = ""
        self.texto_final_acumulado: str = ""
        self.contexto_atual: Optional[str] = None
        self.cauda_costura_pendente: str = ""
        self.trechos_pendentes_insercao: list[str] = []
        self.inseriu_alguma_parte: bool = False
        self.foco_confirmado: bool = False
        self.provedor_principal: str = "none"
        self.provedores_usados: list[str] = []
        self.gramatica_aplicada: bool = False
        self.erros_fatias: list[str] = []
        self.tempo_total_ms: int = 0
        self._chaves_toasts_emitidos: list[str] = []
        self._tarefas_pos_stt: list[asyncio.Task] = []
        self._trava_ordenacao_insercao: Optional[asyncio.Lock] = None

    @property
    def possui_fatias_enfileiradas(self) -> bool:
        with self._trava:
            return len(self._caminhos_enfileirados) > 0

    def enfileirar_fatia(self, caminho_fatia: Path) -> bool:
        """Adiciona nova fatia de áudio à fila FIFO sob trava garantindo ordem estrita."""
        caminho_str = str(caminho_fatia)
        with self._trava:
            if self._cancelada.is_set() or self._encerrar_solicitado:
                return False
            if caminho_str in self._caminhos_enfileirados:
                return False
            self._caminhos_enfileirados.add(caminho_str)
            numero_parte = len(self._caminhos_enfileirados)
            self._garantir_trabalhador_bloqueado()
            self._fila.put((numero_parte, Path(caminho_fatia)))
        return True

    def finalizar_enfileiramento(self) -> None:
        """Sinaliza sob trava que não chegarão mais fatias e aguarda drenagem ordenada."""
        with self._trava:
            if self._encerrar_solicitado:
                return
            self._encerrar_solicitado = True
            if self._thread is None:
                self._concluida.set()
                return
            self._fila.put(None)

    def cancelar(self) -> None:
        """Interrompe novas fatias pendentes sem apagar o que já foi salvo."""
        self._cancelada.set()
        self.finalizar_enfileiramento()
        for chave in list(self._chaves_toasts_emitidos):
            self._servico._ocultar_toast(chave)

    def aguardar_conclusao(self, tempo_limite: Optional[float] = None) -> bool:
        """Aguarda a thread da sessão drenar todas as fatias enfileiradas."""
        self.finalizar_enfileiramento()
        return self._concluida.wait(timeout=tempo_limite)

    def _garantir_trabalhador_bloqueado(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._executar_laco_fifo,
            name=f"StreamingFatias-{self.id_sessao[:8]}",
            daemon=True,
        )
        self._thread.start()

    def _executar_laco_fifo(self) -> None:
        try:
            asyncio.run(self._consumir_fila_assincrona())
        except Exception as erro:
            self.erros_fatias.append(redigir_segredos(str(erro)))
        finally:
            self._concluida.set()

    async def _consumir_fila_assincrona(self) -> None:
        self._trava_ordenacao_insercao = asyncio.Lock()
        try:
            while True:
                item = await asyncio.to_thread(self._fila.get)
                try:
                    if item is None:
                        break
                    if self._cancelada.is_set():
                        continue
                    numero_parte, caminho_fatia = item
                    await self._processar_fatia_unica(numero_parte, caminho_fatia)
                except Exception as erro:
                    self.erros_fatias.append(f"Parte {item}: {redigir_segredos(str(erro))}")
                finally:
                    self._fila.task_done()
            # Aguarda conclusão ordenada de todas as tarefas de LLM/inserção disparadas em pipeline
            if self._tarefas_pos_stt:
                await asyncio.gather(*self._tarefas_pos_stt, return_exceptions=True)
                self._tarefas_pos_stt.clear()
        finally:
            self._trava_ordenacao_insercao = None
            try:
                if hasattr(transcritor, "provedor_groq") and hasattr(
                    transcritor.provedor_groq, "fechar_cliente_loop_atual"
                ):
                    await transcritor.provedor_groq.fechar_cliente_loop_atual()
            except Exception:
                pass
            try:
                if hasattr(reescritor, "fechar_cliente_loop_atual"):
                    await reescritor.fechar_cliente_loop_atual()
            except Exception:
                pass

    async def _processar_fatia_unica(self, numero_parte: int, caminho_fatia: Path) -> None:
        if self._cancelada.is_set():
            return
        if not caminho_fatia.exists() or caminho_fatia.stat().st_size == 0:
            return

        configuracoes = obter_configuracoes()
        if bool(getattr(configuracoes, "filtro_silencio_alucinacao_ativo", True)):
            tem_fala_fatia, metricas_fatia = arquivo_possui_fala_real(caminho_fatia)
            if not tem_fala_fatia:
                self.fatias_silenciosas += 1
                registrar_evento(
                    "daemon",
                    "streaming_fatia_silencio",
                    "Fatia silenciosa descartada antes do STT (anti-alucinação)",
                    id_sessao=self.id_sessao,
                    parte=numero_parte,
                    motivo=metricas_fatia.get("motivo"),
                    rms_vocal_max=metricas_fatia.get("rms_vocal_max"),
                )
                return

        if self._cancelada.is_set():
            return

        modo_toasts = getattr(configuracoes, "modo_toasts_fatias", "individual") or "individual"
        chave_toast = (
            f"fatia_{self.id_sessao}_{numero_parte}"
            if modo_toasts == "individual"
            else "transcrevendo"
        )
        if chave_toast not in self._chaves_toasts_emitidos:
            self._chaves_toasts_emitidos.append(chave_toast)

        def _ao_trocar_motor(nome_prov: str) -> None:
            if self._cancelada.is_set():
                return
            rotulo = _rotular_provedor(nome_prov)
            self._servico._emitir_toast(
                f"Transcrevendo parte {numero_parte}",
                f"Ao vivo · {rotulo}",
                tipo="transcrevendo",
                persistente=True,
                chave_grupo=chave_toast,
                progresso_estimado_segundos=5.5,
                rotulo_progresso=f"P{numero_parte}",
            )

        self._servico._emitir_toast(
            f"Transcrevendo parte {numero_parte}",
            "Enviando fatia em tempo real...",
            tipo="transcrevendo",
            persistente=True,
            chave_grupo=chave_toast,
            progresso_estimado_segundos=5.5,
            rotulo_progresso=f"P{numero_parte}",
        )

        try:
            t_stt_fatia = time.perf_counter()
            resultado = await asyncio.wait_for(
                transcritor.transcrever_fatia_unica(
                    caminho_fatia,
                    idioma=self.idioma,
                    contexto_anterior=self.contexto_atual,
                    ao_trocar_provedor=_ao_trocar_motor,
                ),
                timeout=90.0,
            )
            coletor_desempenho.registrar_etapa(
                "upload_stt", (time.perf_counter() - t_stt_fatia) * 1000.0
            )
        except Exception as erro_stt_fatia:
            self._servico._ocultar_toast(chave_toast)
            raise erro_stt_fatia
        self.tempo_total_ms += int(resultado.get("took_ms", 0) or 0)
        registrar_evento(
            "daemon",
            "streaming_fatia",
            "Fatia processada no streaming",
            nivel="INFO" if resultado.get("ok") else "WARNING",
            id_sessao=self.id_sessao,
            parte=numero_parte,
            provedor=resultado.get("provider"),
            ok=resultado.get("ok"),
            took_ms=resultado.get("took_ms"),
            erro=redigir_segredos(str(resultado.get("error") or "")) if not resultado.get("ok") else None,
        )

        if self._cancelada.is_set():
            self._servico._ocultar_toast(chave_toast)
            return

        if not resultado.get("ok"):
            erro_msg = redigir_segredos(str(resultado.get("error") or f"Falha na parte {numero_parte}"))
            self.erros_fatias.append(f"Parte {numero_parte}: {erro_msg}")
            self._servico._emitir_toast(
                f"Falha na parte {numero_parte}",
                erro_msg[:58],
                tipo="erro",
                duracao_segundos=3.5,
                persistente=False,
                chave_grupo=chave_toast,
                progresso=1.0,
            )
            return

        self.fatias_processadas += 1
        provedor_fatia = str(resultado.get("provider") or "groq")
        self.provedor_principal = provedor_fatia
        if provedor_fatia not in self.provedores_usados:
            self.provedores_usados.append(provedor_fatia)
        if provedor_fatia != "groq" and provedor_fatia != "none":
            self._servico._notificar_emergencia_local_uma_vez(provedor_fatia)

        trecho_bruto = (resultado.get("text") or "").strip()
        if not trecho_bruto and resultado.get("alucinacao_filtrada"):
            self.fatias_silenciosas += 1
        delta_final = ""
        inseriu_nesta_fatia = False
        if trecho_bruto:
            novo_bruto, delta_bruto = extrair_delta_sobreposto(
                self.texto_bruto_acumulado, trecho_bruto
            )
            self.texto_bruto_acumulado = novo_bruto
            self.contexto_atual = novo_bruto[-160:]

            if delta_bruto:
                # 1. Costura fronteira e verifica frase cortada no texto BRUTO (antes da pontuação LLM)
                if self.inserir_progressivo and not self._cancelada.is_set():
                    texto_bruto_costurado = (
                        verificador_continuidade.costurar_fronteira(
                            self.cauda_costura_pendente, delta_bruto
                        )
                        if self.cauda_costura_pendente
                        else delta_bruto
                    )
                    self.cauda_costura_pendente = ""

                    trecho_bruto_pronto = texto_bruto_costurado
                    modo_verif = str(
                        getattr(configuracoes, "modo_verificador_continuidade", "decision_api")
                        or "decision_api"
                    ).lower()
                    with self._trava:
                        tem_proxima_fatia = (not self._encerrar_solicitado) or (
                            numero_parte < len(self._caminhos_enfileirados)
                        )
                    if tem_proxima_fatia and modo_verif != "corte_seco":
                        t_verif = time.perf_counter()
                        try:
                            decisao = await verificador_continuidade.verificar_frase_cortada(
                                texto_bruto_costurado
                            )
                            coletor_desempenho.registrar_etapa(
                                "verificador_frase", (time.perf_counter() - t_verif) * 1000.0
                            )
                            if decisao.get("cortada"):
                                pronta, cauda = separar_cauda_incompleta(texto_bruto_costurado)
                                if cauda:
                                    trecho_bruto_pronto = pronta
                                    self.cauda_costura_pendente = cauda
                                    registrar_evento(
                                        "daemon",
                                        "buffer_costura_retido",
                                        "Cauda de frase incompleta retida para emenda na próxima fatia",
                                        id_sessao=self.id_sessao,
                                        parte=numero_parte,
                                        motor=decisao.get("motor"),
                                        confianca=decisao.get("confianca"),
                                        palavras_retidas=len(cauda.split()),
                                    )
                        except Exception:
                            pass

                    # 2. Reescreve apenas o trecho pronto já costurado (evita maiúscula no meio da frase)
                    if trecho_bruto_pronto:
                        if self.reescrever_por_fatia:
                            t_llm = time.perf_counter()
                            res_reescrita = await reescritor.reescrever(
                                texto_bruto=trecho_bruto_pronto,
                                tom=self.tom,
                                correcao_gramatical=self.correcao_gramatical,
                                traduzir_para_ingles=self.deve_traduzir,
                                tempo_limite_segundos=12.0,
                            )
                            coletor_desempenho.registrar_etapa(
                                "reescrita_llm", (time.perf_counter() - t_llm) * 1000.0
                            )
                            if self._cancelada.is_set():
                                self._servico._ocultar_toast(chave_toast)
                                return
                            trecho_para_colar_agora = (
                                res_reescrita.get("text") or trecho_bruto_pronto
                            ).strip()
                            if res_reescrita.get("grammar_fixed"):
                                self.gramatica_aplicada = True
                        else:
                            trecho_para_colar_agora = trecho_bruto_pronto
                    else:
                        trecho_para_colar_agora = ""

                    if trecho_para_colar_agora:
                        delta_final = trecho_para_colar_agora
                        self.texto_final_acumulado = (
                            f"{self.texto_final_acumulado} {trecho_para_colar_agora}".strip()
                            if self.texto_final_acumulado
                            else trecho_para_colar_agora
                        )

                    # 3. Drena quaisquer trechos pendentes ANTES do trecho atual para manter ordem exata
                    partes_envio = [*self.trechos_pendentes_insercao]
                    if trecho_para_colar_agora:
                        partes_envio.append(trecho_para_colar_agora)
                    bloco_para_inserir = " ".join(partes_envio).strip()

                    if bloco_para_inserir:
                        t_colar = time.perf_counter()
                        inseriu, confirmou_foco = self._servico._inserir_trecho_no_campo(
                            bloco_para_inserir,
                            configuracoes,
                            exigir_foco_confirmado=True,
                            forcar_espaco_inicial=self.inseriu_alguma_parte,
                        )
                        coletor_desempenho.registrar_etapa(
                            "colar", (time.perf_counter() - t_colar) * 1000.0
                        )
                        if inseriu:
                            self.trechos_pendentes_insercao.clear()
                            self.inseriu_alguma_parte = True
                            inseriu_nesta_fatia = True
                            if confirmou_foco:
                                self.foco_confirmado = True
                        elif trecho_para_colar_agora:
                            self.trechos_pendentes_insercao.append(trecho_para_colar_agora)
                else:
                    if self.reescrever_por_fatia:
                        res_reescrita = await reescritor.reescrever(
                            texto_bruto=delta_bruto,
                            tom=self.tom,
                            correcao_gramatical=self.correcao_gramatical,
                            traduzir_para_ingles=self.deve_traduzir,
                            tempo_limite_segundos=12.0,
                        )
                        if self._cancelada.is_set():
                            self._servico._ocultar_toast(chave_toast)
                            return
                        delta_final = (res_reescrita.get("text") or delta_bruto).strip()
                        if res_reescrita.get("grammar_fixed"):
                            self.gramatica_aplicada = True
                    else:
                        delta_final = delta_bruto
                    self.texto_final_acumulado = (
                        f"{self.texto_final_acumulado} {delta_final}".strip()
                        if self.texto_final_acumulado
                        else delta_final
                    )

        if self._cancelada.is_set():
            self._servico._ocultar_toast(chave_toast)
            return

        rotulo_motor = _rotular_provedor(
            provedor_fatia, resultado.get("chave_apelido")
        )
        sub_ok = (
            f"Inserido no campo · {rotulo_motor}"
            if (delta_final and self.inserir_progressivo and inseriu_nesta_fatia)
            else f"Concluída · {rotulo_motor}"
        )
        self._servico._emitir_toast(
            f"Parte {numero_parte} concluída",
            sub_ok,
            tipo="sucesso",
            duracao_segundos=1.35,
            persistente=False,
            chave_grupo=chave_toast,
            progresso=1.0,
            rotulo_progresso="100%",
        )


class ServicoVoz:
    """
    Serviço principal de captura por atalho global, máquina de estados de acionamento
    (`segurar`, `alternar`, `hibrido`), transcrição, ajuste de tom e inserção no cursor.
    """

    def __init__(
        self,
        ao_mudar_status: Optional[Callable[[str, Optional[str]], None]] = None,
    ) -> None:
        self.ao_mudar_status = ao_mudar_status
        self.ao_concluir_transcricao: Optional[Callable[[str, bool], None]] = None
        self.ao_exibir_toast: Optional[Callable[..., None]] = None
        self.ao_ocultar_toast: Optional[Callable[[Optional[str]], None]] = None
        self.ao_ocultar_toasts_por_tipo: Optional[Callable[[str], None]] = None
        self.ao_solicitar_reinicio: Optional[Callable[[str], None]] = None
        self._observadores_status: list[Callable[[str, Optional[str]], None]] = []
        self._ultimo_texto_transcrito: str = ""
        self._ultima_duracao_audio_ms: int = 0
        self._erros_consecutivos: int = 0
        self._instante_tecla_pressionada: float = 0.0
        self._reparo_em_andamento: bool = False

        self._id_registro_atual: Optional[str] = None
        self._caminho_audio_atual: Optional[Path] = None
        self._sessoes_streaming: dict[str, SessaoStreamingFatias] = {}
        self._ultimo_aviso_emergencia_ts: float = 0.0

        self._esta_gravando = False
        self._fila_transcricoes: queue.Queue = queue.Queue()
        self._itens_em_processamento: int = 0
        self._trava_fila = threading.Lock()
        self._thread_trabalhador_fila: Optional[threading.Thread] = None
        self._modo_atual = "ocioso"  # "ocioso" | "segurando" | "alternado"
        self._estado_atual = "idle"
        self._detalhe_atual = "Pronto"

        self._tecla_atalho_pressionada = False
        self._ignorar_proxima_soltura = False
        self._inicio_pressionamento = 0.0
        self._info_app_ativo: dict = {}
        self._papel_focado: Optional[str] = None
        self._tinha_foco_no_inicio = False

        self._trava = threading.RLock()
        self._trava_escuta = threading.RLock()
        self._laco_eventos: Optional[asyncio.AbstractEventLoop] = None
        self._escutador: Optional[keyboard.Listener] = None
        self._escuta_desejada = False
        self._evento_parar_supervisao = threading.Event()
        self._thread_supervisao_escuta: Optional[threading.Thread] = None

    @property
    def esta_gravando(self) -> bool:
        return self._esta_gravando

    @property
    def esta_processando(self) -> bool:
        return self._itens_em_processamento > 0

    @property
    def tamanho_fila(self) -> int:
        return self._itens_em_processamento

    @property
    def modo_atual(self) -> str:
        return self._modo_atual

    @property
    def escuta_ativa(self) -> bool:
        with self._trava_escuta:
            return self._escutador is not None and bool(self._escutador.is_alive())

    def registrar_observador_status(
        self, observador: Callable[[str, Optional[str]], None]
    ) -> None:
        """Registra um observador adicional para receber mudanças de status do serviço."""
        if observador is not None and observador not in self._observadores_status:
            self._observadores_status.append(observador)

    def obter_ultimo_texto_transcrito(self) -> str:
        """Retorna o texto final da última transcrição concluída em memória."""
        return self._ultimo_texto_transcrito

    def obter_ultima_duracao_audio_ms(self) -> int:
        """Retorna a duração (em ms) da última gravação concluída para dimensionar o toast de cópia."""
        return int(self._ultima_duracao_audio_ms or 0)

    def copiar_ultimo_texto(self, texto_opcional: Optional[str] = None) -> bool:
        """Copia o texto informado (ou a última transcrição) para a área de transferência."""
        texto = (texto_opcional if texto_opcional is not None else self._ultimo_texto_transcrito).strip()
        if not texto:
            return False
        try:
            pyperclip.copy(texto)
            return True
        except Exception:
            return False

    def colar_texto_com_atraso(self, texto: str, atraso_segundos: float = 2.0) -> None:
        """Aguarda `atraso_segundos` em segundo plano e insere o texto no cursor ativo."""
        texto_limpo = (texto or "").strip()
        if not texto_limpo:
            return

        def _executar_colagem() -> None:
            if atraso_segundos > 0:
                time.sleep(atraso_segundos)
            try:
                configuracoes = obter_configuracoes()
                inserido = inseridor.inserir_texto(
                    texto_limpo, metodo=configuracoes.metodo_insercao
                )
                if not inserido:
                    pyperclip.copy(texto_limpo)
                    self._definir_status("no_focus", "Texto copiado — dê Cmd+V")
                else:
                    self._definir_status("idle", "Colado no cursor ativo")
            except Exception:
                try:
                    pyperclip.copy(texto_limpo)
                except Exception:
                    pass

        threading.Thread(
            target=_executar_colagem,
            name="ColagemAtrasoBolhaThread",
            daemon=True,
        ).start()

    def _notificar_conclusao_transcricao(
        self, texto_final: str, inserido_confirmado: bool
    ) -> None:
        """Notifica a interface quando uma transcrição termina, informando se houve inserção confirmada."""
        if self.ao_concluir_transcricao is None:
            return
        try:
            self.ao_concluir_transcricao(texto_final, inserido_confirmado)
        except Exception:
            pass

    def _emitir_toast(
        self,
        titulo: str,
        subtitulo: str = "",
        tipo: str = "info",
        duracao_segundos: float = 2.8,
        persistente: bool = False,
        chave_grupo: Optional[str] = None,
        progresso: Optional[float] = None,
        progresso_automatico_tempo: bool = False,
        progresso_estimado_segundos: Optional[float] = None,
        ao_clicar=None,
        rotulo_progresso: Optional[str] = None,
    ) -> None:
        """Dispara notificação toast nativa em pilha caso habilitada nas configurações."""
        if not bool(getattr(obter_configuracoes(), "exibir_toasts_nativos", True)):
            return
        if self.ao_exibir_toast is None:
            return
        try:
            self.ao_exibir_toast(
                titulo,
                subtitulo,
                tipo,
                duracao_segundos,
                persistente,
                chave_grupo,
                progresso=progresso,
                progresso_automatico_tempo=progresso_automatico_tempo,
                progresso_estimado_segundos=progresso_estimado_segundos,
                ao_clicar=ao_clicar,
                rotulo_progresso=rotulo_progresso,
            )
        except TypeError:
            try:
                self.ao_exibir_toast(
                    titulo, subtitulo, tipo, duracao_segundos, persistente, chave_grupo
                )
            except TypeError:
                try:
                    self.ao_exibir_toast(
                        titulo, subtitulo, tipo, duracao_segundos, persistente
                    )
                except Exception:
                    pass
            except Exception:
                pass
        except Exception:
            pass

    def _notificar_emergencia_local_uma_vez(self, provedor_local: str) -> None:
        """Avisa discretamente quando todas as chaves Groq esgotam e o local de emergência assume."""
        agora = time.monotonic()
        if agora - self._ultimo_aviso_emergencia_ts < 45.0:
            return
        self._ultimo_aviso_emergencia_ts = agora
        self._emitir_toast(
            "Emergência local ativada",
            f"Chaves Groq indisponíveis · usando {_rotular_provedor(provedor_local)}",
            tipo="aviso",
            duracao_segundos=4.2,
            chave_grupo="emergencia_local",
        )

    def verificar_e_notificar_alertas_chaves(self) -> list[dict]:
        """Verifica chaves em quarentena permanente ou erro persistente e notifica até 2x/dia com sininho."""
        try:
            alertas = roteador_chaves_groq.verificar_alertas_chaves_persistentes()
        except Exception:
            return []
        for alerta in alertas:
            apelido = alerta.get("apelido") or "Chave Groq"
            escopo = str(alerta.get("escopo") or "stt").upper()
            eh_perm = bool(alerta.get("quarentena_permanente"))
            dias = alerta.get("dias_com_erro", 1)
            num_hoje = alerta.get("alerta_numero_hoje", 1)
            lim_dia = alerta.get("limite_alertas_dia", 2)
            titulo = (
                f"Quarentena permanente ({escopo})"
                if eh_perm
                else f"Chave {escopo} falhando há {dias}d"
            )
            subtitulo = (
                f"{apelido} ({alerta.get('chave_mascarada', '')}) · aviso {num_hoje}/{lim_dia}"
            )
            try:
                central_notificacoes.adicionar(
                    titulo=titulo,
                    mensagem=f"{apelido} ({alerta.get('chave_mascarada', '')}): {alerta.get('ultimo_erro_motivo', '')}",
                    tipo="quarentena_permanente" if eh_perm else "alerta_modelo",
                    escopo=str(alerta.get("escopo") or "stt"),
                    id_chave=str(alerta.get("id_chave") or ""),
                    apelido_chave=apelido,
                    acoes=["testar_chave", "liberar_molho"] if escopo in ("STT", "LLM") else ["testar_decisao"],
                    chave_dedupe=f"alerta_{alerta.get('escopo')}_{alerta.get('id_chave')}",
                )
            except Exception:
                pass
            self._emitir_toast(
                titulo,
                subtitulo,
                tipo="alerta_modelo",
                duracao_segundos=6.5,
                chave_grupo=f"alerta_chave_{alerta.get('escopo')}_{alerta.get('id_chave')}",
            )
        return alertas

    def _disparar_animacao_colagem_cursor(self, elemento_alvo=None) -> None:
        """Dispara a animação de inserção configurada exatamente no cursor no momento da colagem."""
        try:
            cfg = obter_configuracoes()
            estilo = str(getattr(cfg, "animacao_insercao_estilo", "raio") or "raio").lower()
            if estilo == "desativado":
                return
            coord = obter_coordenada_cursor_ou_campo_focado(elemento_preferido=elemento_alvo)
            motor_animacoes_insercao.disparar_na_colagem(
                alvo_x=float(coord.get("x", 720.0)),
                alvo_y=float(coord.get("y", 420.0)),
            )
        except Exception:
            pass

    def _inserir_trecho_no_campo(
        self,
        texto: str,
        configuracoes,
        exigir_foco_confirmado: bool = False,
        forcar_espaco_inicial: bool = False,
    ) -> tuple[bool, bool]:
        """Insere um trecho de texto no campo focado (ou caça campo visível), retornando `(inseriu, foco_confirmado)`."""
        texto_limpo = (texto or "").strip()
        if not texto_limpo:
            return False, False

        def _chamar_inseridor(conteudo: str) -> bool:
            if forcar_espaco_inicial:
                try:
                    return bool(
                        inseridor.inserir_texto(
                            conteudo,
                            metodo=configuracoes.metodo_insercao,
                            forcar_espaco_inicial=True,
                        )
                    )
                except TypeError:
                    pass
            return bool(inseridor.inserir_texto(conteudo, metodo=configuracoes.metodo_insercao))

        possui_foco_estrito, _nome_app, elemento_focado = encontrar_editavel_focado()
        foco_confirmado = bool(possui_foco_estrito)

        if possui_foco_estrito:
            self._disparar_animacao_colagem_cursor(elemento_focado)
            return _chamar_inseridor(texto_limpo), foco_confirmado

        if configuracoes.cacar_input_automatico:
            campo_alvo = cacar_input_visivel(
                profundidade_maxima=configuracoes.profundidade_busca_ax
            )
            if campo_alvo is not None:
                focou_ok = focar_elemento(
                    campo_alvo,
                    permitir_clique_fallback=configuracoes.clicar_para_focar_input,
                )
                if focou_ok:
                    foco_confirmado = True
                    time.sleep(0.06)
            if exigir_foco_confirmado and not foco_confirmado:
                return False, False
            self._disparar_animacao_colagem_cursor(campo_alvo)
            return _chamar_inseridor(texto_limpo), foco_confirmado

        if exigir_foco_confirmado:
            return False, False

        self._disparar_animacao_colagem_cursor(None)
        return _chamar_inseridor(texto_limpo), foco_confirmado

    def _ocultar_toast(self, chave_grupo: Optional[str] = None) -> None:
        """Solicita fechamento suave de um toast específico pelo seu `chave_grupo`."""
        if self.ao_ocultar_toast is None:
            return
        try:
            self.ao_ocultar_toast(chave_grupo)
        except Exception:
            pass

    def _ocultar_toasts_por_tipo(self, tipo: str) -> None:
        """Solicita fechamento suave de todos os toasts residuais de um tipo (ex.: 'transcrevendo')."""
        if self.ao_ocultar_toasts_por_tipo is None:
            return
        try:
            self.ao_ocultar_toasts_por_tipo(tipo)
        except Exception:
            pass

    def _arquivo_estado_reinicio(self) -> Path:
        return modulo_config.DIRETORIO_BASE_APP / ".estado_reinicio.json"

    def _pode_auto_reiniciar(self) -> bool:
        """Respeita o teto anti-loop de no máximo 3 auto-reinícios em 5 minutos."""
        agora = time.time()
        arquivo = self._arquivo_estado_reinicio()
        instantes: list[float] = []
        try:
            if arquivo.exists():
                dados = json.loads(arquivo.read_text(encoding="utf-8"))
                instantes = [
                    float(t)
                    for t in (dados.get("instantes") or [])
                    if agora - float(t) < _JANELA_AUTO_REINICIO_SEGUNDOS
                ]
        except Exception:
            instantes = []
        if len(instantes) >= _MAX_AUTO_REINICIOS_JANELA:
            return False
        instantes.append(agora)
        try:
            arquivo.parent.mkdir(parents=True, exist_ok=True)
            arquivo.write_text(json.dumps({"instantes": instantes}), encoding="utf-8")
        except Exception:
            pass
        return True

    def _registrar_falha_operacional(self, motivo: str) -> None:
        """
        Contabiliza falhas consecutivas; ao atingir o limiar configurado, executa
        auto-reparo em quente + nova bateria de testes e, persistindo erro, solicita auto-reinício.
        """
        self._erros_consecutivos += 1
        limiar = max(2, int(getattr(obter_configuracoes(), "auto_reiniciar_apos_erros", 3) or 3))
        if self._erros_consecutivos < limiar or self._reparo_em_andamento:
            return

        self._reparo_em_andamento = True
        self._erros_consecutivos = 0

        def _rotina_auto_recuperacao() -> None:
            try:
                self._emitir_toast(
                    "Auto-recuperação em andamento",
                    "Executando bateria de testes novamente...",
                    tipo="aviso",
                    duracao_segundos=4.0,
                )
                relatorio = protocolo_inicializacao.executar_autoteste_com_auto_reparo(
                    servico_voz_ref=self,
                    recarregar_audio=True,
                    executar_teste_gravacao=not self._esta_gravando,
                )
                if relatorio.get("ok"):
                    self._emitir_toast(
                        "Serviço recuperado",
                        "Bateria de 10 testes concluída com sucesso",
                        tipo="sucesso",
                        duracao_segundos=3.0,
                    )
                    return

                if self.ao_solicitar_reinicio is not None and self._pode_auto_reiniciar():
                    self._emitir_toast(
                        "Reiniciando serviço",
                        f"Motivo: {redigir_segredos(motivo)[:60]}",
                        tipo="aviso",
                        duracao_segundos=3.5,
                    )
                    self.ao_solicitar_reinicio(redigir_segredos(motivo))
            except Exception as erro:
                print(f"[DAEMON] Aviso na rotina de auto-recuperação: {type(erro).__name__}")
            finally:
                self._reparo_em_andamento = False

        threading.Thread(
            target=_rotina_auto_recuperacao,
            name="AutoRecuperacaoServicoThread",
            daemon=True,
        ).start()

    def tratar_despertar_sistema(self) -> None:
        """Recarrega PortAudio e recria o CGEventTap do atalho quando o MacBook acorda do repouso."""
        def _recuperar_apos_despertar() -> None:
            try:
                self._tecla_atalho_pressionada = False
                self._ignorar_proxima_soltura = False
                if not self._esta_gravando:
                    gravador.recarregar_dispositivos()
                self.forcar_recriacao_escutador()
                protocolo_inicializacao.executar_autoteste_com_auto_reparo(
                    servico_voz_ref=self,
                    recarregar_audio=False,
                    executar_teste_gravacao=not self._esta_gravando,
                )
            except Exception as erro:
                print(f"[DAEMON] Aviso ao recuperar após despertar do macOS: {type(erro).__name__}")

        threading.Thread(
            target=_recuperar_apos_despertar,
            name="RecuperacaoDespertarMacThread",
            daemon=True,
        ).start()

    def _definir_status(self, status: str, detalhe: Optional[str] = None) -> None:
        """Notifica todos os observadores e o callback principal sobre mudança de status."""
        anterior = self._estado_atual
        self._estado_atual = status
        self._detalhe_atual = detalhe or ""
        if anterior != status or status in ("error", "no_focus"):
            registrar_evento(
                "daemon",
                "status",
                f"{anterior} -> {status}",
                nivel="WARNING" if status in ("error", "no_focus") else "INFO",
                detalhe=self._detalhe_atual,
                gravando=self._esta_gravando,
                fila=self._itens_em_processamento,
            )

        if self.ao_mudar_status is not None:
            try:
                self.ao_mudar_status(status, detalhe)
            except Exception:
                pass

        for observador in list(self._observadores_status):
            if observador is self.ao_mudar_status:
                continue
            try:
                observador(status, detalhe)
            except Exception:
                pass

    def _eh_tecla_atalho(self, tecla) -> bool:
        """Verifica se a tecla recebida corresponde ao modificador de atalho configurado."""
        configuracoes = obter_configuracoes()
        nome_atalho = (configuracoes.atalho or "Alt").strip().lower()

        if nome_atalho in ("alt", "option"):
            if tecla in (
                keyboard.Key.alt,
                getattr(keyboard.Key, "alt_l", keyboard.Key.alt),
                getattr(keyboard.Key, "alt_r", keyboard.Key.alt),
            ):
                return True
            nome_tecla = getattr(tecla, "name", "")
            if nome_tecla and "alt" in nome_tecla:
                return True
            if hasattr(tecla, "vk") and tecla.vk in (58, 61):
                return True
            return False

        if nome_atalho in ("ctrl", "control"):
            if tecla in (
                keyboard.Key.ctrl,
                getattr(keyboard.Key, "ctrl_l", keyboard.Key.ctrl),
                getattr(keyboard.Key, "ctrl_r", keyboard.Key.ctrl),
            ):
                return True
            nome_tecla = getattr(tecla, "name", "")
            if nome_tecla and "ctrl" in nome_tecla:
                return True
            if hasattr(tecla, "vk") and tecla.vk in (59, 62):
                return True
            return False

        if nome_atalho in ("cmd", "command"):
            if tecla in (
                keyboard.Key.cmd,
                getattr(keyboard.Key, "cmd_l", keyboard.Key.cmd),
                getattr(keyboard.Key, "cmd_r", keyboard.Key.cmd),
            ):
                return True
            nome_tecla = getattr(tecla, "name", "")
            if nome_tecla and "cmd" in nome_tecla:
                return True
            if hasattr(tecla, "vk") and tecla.vk in (55, 54):
                return True
            return False

        if nome_atalho == "shift":
            if tecla in (
                keyboard.Key.shift,
                getattr(keyboard.Key, "shift_l", keyboard.Key.shift),
                getattr(keyboard.Key, "shift_r", keyboard.Key.shift),
            ):
                return True
            nome_tecla = getattr(tecla, "name", "")
            if nome_tecla and "shift" in nome_tecla:
                return True
            if hasattr(tecla, "vk") and tecla.vk in (56, 60):
                return True
            return False

        return False

    def ao_pressionar(self, tecla) -> None:
        """Trata o evento de pressionamento de tecla respeitando `modo_acionamento` e anti-repetição."""
        if tecla == keyboard.Key.esc:
            self.cancelar_gravacao()
            return

        if not self._eh_tecla_atalho(tecla):
            return

        with self._trava:
            # Destrava automaticamente caso o evento de soltura tenha se perdido no macOS
            if self._tecla_atalho_pressionada:
                tempo_presa = time.monotonic() - self._instante_tecla_pressionada
                if not self._esta_gravando and tempo_presa > _LIMITE_TECLA_PRESA_SEGUNDOS:
                    self._tecla_atalho_pressionada = False
                else:
                    return

            self._tecla_atalho_pressionada = True
            self._instante_tecla_pressionada = time.monotonic()

            configuracoes = obter_configuracoes()
            modo_configurado = configuracoes.modo_acionamento

            if modo_configurado == "segurar":
                if self._esta_gravando and self._modo_atual == "alternado":
                    self._modo_atual = "ocioso"
                    self._executar_parada()
                    return
                if not self._esta_gravando:
                    self._modo_atual = "segurando"
                    self._inicio_pressionamento = time.time()
                    self._ignorar_proxima_soltura = False
                    self._executar_inicio(modo_historico="segurar")
                return

            if modo_configurado == "alternar":
                if not self._esta_gravando:
                    self._modo_atual = "alternado"
                    self._inicio_pressionamento = time.time()
                    self._ignorar_proxima_soltura = True
                    self._executar_inicio(modo_historico="alternar")
                else:
                    self._modo_atual = "ocioso"
                    self._ignorar_proxima_soltura = True
                    self._executar_parada()
                return

            # Modo "hibrido" (padrão)
            if self._esta_gravando and self._modo_atual == "alternado":
                self._modo_atual = "ocioso"
                self._ignorar_proxima_soltura = True
                self._executar_parada()
                return

            if not self._esta_gravando:
                self._modo_atual = "segurando"
                self._inicio_pressionamento = time.time()
                self._ignorar_proxima_soltura = False
                self._executar_inicio(modo_historico="hibrido")

    def ao_soltar(self, tecla) -> None:
        """Trata o evento de soltura da tecla de atalho conforme o modo ativo."""
        if not self._eh_tecla_atalho(tecla):
            return

        with self._trava:
            self._tecla_atalho_pressionada = False

            if self._ignorar_proxima_soltura:
                self._ignorar_proxima_soltura = False
                return

            if not self._esta_gravando:
                return

            configuracoes = obter_configuracoes()
            modo_configurado = configuracoes.modo_acionamento

            if modo_configurado == "segurar":
                # Modo segurar estrito: SEMPRE para e envia ao soltar, mesmo abaixo de 0.35s
                self._modo_atual = "ocioso"
                self._executar_parada()
                return

            if modo_configurado == "alternar":
                # No modo alternar puro, soltar a tecla nunca encerra a gravação
                return

            # Modo "hibrido"
            if self._modo_atual == "segurando":
                duracao_pressionada = time.time() - self._inicio_pressionamento
                limiar_toque = configuracoes.limiar_toque_segundos
                if duracao_pressionada >= limiar_toque:
                    self._modo_atual = "ocioso"
                    self._executar_parada()
                else:
                    self._modo_atual = "alternado"
                    self._definir_status(
                        "listening",
                        "Gravando contínuo (toque novamente para enviar)...",
                    )

    def iniciar_gravacao_manual(self) -> bool:
        """Inicia uma gravação manual mesmo enquanto transcrições anteriores rodam na fila."""
        with self._trava:
            if self._esta_gravando:
                return False
            self._modo_atual = "alternado"
            self._tecla_atalho_pressionada = False
            self._ignorar_proxima_soltura = False
            self._inicio_pressionamento = time.time()
            self._executar_inicio(modo_historico="alternar")
            return self._esta_gravando

    def parar_gravacao_manual(self) -> bool:
        """Encerra uma gravação ativa acionada manualmente."""
        with self._trava:
            if not self._esta_gravando:
                return False
            self._modo_atual = "ocioso"
            self._tecla_atalho_pressionada = False
            self._ignorar_proxima_soltura = False
            self._executar_parada()
            return True

    def _ao_salvar_fatia_em_disco(
        self, id_sessao: str, arquivos_fatias: list[Path]
    ) -> None:
        """Persiste fatias no SQLite e, com streaming ativo, inicia transcrição imediata da nova fatia."""
        if not id_sessao or not arquivos_fatias:
            return
        try:
            gerenciador_historico.atualizar_fatias_sessao(
                id_sessao, [str(p) for p in arquivos_fatias]
            )
        except Exception:
            pass

        sessao = self._sessoes_streaming.get(id_sessao)
        if sessao is not None:
            for caminho_fatia in arquivos_fatias:
                sessao.enfileirar_fatia(Path(caminho_fatia))

    def _executar_inicio(self, modo_historico: str = "hibrido") -> None:
        configuracoes = obter_configuracoes()
        limpar_cache_campo_ax()

        possui_foco, _nome_app, papel = possui_campo_texto_focado()
        self._tinha_foco_no_inicio = possui_foco

        self._esta_gravando = True
        self._info_app_ativo = obter_aplicativo_ativo() or {}
        self._papel_focado = papel

        id_registro = str(uuid.uuid4())
        self._id_registro_atual = id_registro
        diretorio_audios = _obter_diretorio_audios()
        diretorio_audios.mkdir(parents=True, exist_ok=True)
        caminho_audio = diretorio_audios / f"{id_registro}.ogg"
        self._caminho_audio_atual = caminho_audio

        gerenciador_historico.criar_registro_pendente(
            caminho_audio=str(caminho_audio),
            id_registro=id_registro,
            aplicativo_ativo=self._info_app_ativo.get("name"),
            elemento_focado=papel,
            modo=modo_historico,
            idioma=configuracoes.idioma,
            provedor=configuracoes.provedor,
            tom=configuracoes.tom,
        )

        # Prepara sessão de streaming progressivo por fatias (se habilitado)
        if (
            bool(getattr(configuracoes, "backup_fatias_ativo", True))
            and bool(getattr(configuracoes, "transcricao_progressiva_ativa", True))
        ):
            deve_traduzir_sessao = bool(configuracoes.traduzir_para_ingles)
            nome_app_min = (self._info_app_ativo.get("name") or "").lower()
            if not deve_traduzir_sessao and configuracoes.apps_traducao_automatica:
                for app_auto in configuracoes.apps_traducao_automatica:
                    if app_auto.lower() in nome_app_min:
                        deve_traduzir_sessao = True
                        break
            self._sessoes_streaming[id_registro] = SessaoStreamingFatias(
                id_sessao=id_registro,
                servico_ref=self,
                info_app=self._info_app_ativo,
                idioma=configuracoes.idioma,
                tom=configuracoes.tom,
                correcao_gramatical=configuracoes.correcao_gramatical,
                deve_traduzir=deve_traduzir_sessao,
                inserir_progressivo=bool(
                    getattr(configuracoes, "insercao_progressiva_ativa", True)
                ),
                reescrever_por_fatia=bool(
                    getattr(configuracoes, "reescrever_no_streaming", True)
                ),
            )

        gravador.ao_salvar_fatia = self._ao_salvar_fatia_em_disco
        iniciou_ok, mensagem = gravador.iniciar(id_sessao=id_registro)
        if not iniciou_ok:
            self._sessoes_streaming.pop(id_registro, None)
            self._esta_gravando = False
            self._modo_atual = "ocioso"
            gerenciador_historico.marcar_erro(id_registro, 0, mensagem)
            self._definir_status("error", mensagem)
            self._emitir_toast("Erro ao iniciar gravação", mensagem[:70], tipo="erro", duracao_segundos=4.0)
            self._registrar_falha_operacional(mensagem)
            return

        # Dispara alertas diários de chaves com falha persistente (>1–2 dias) quando em uso
        threading.Thread(
            target=self.verificar_e_notificar_alertas_chaves,
            name="AlertaChavesGroqThread",
            daemon=True,
        ).start()

        nome_app_destino = self._info_app_ativo.get("name") or "aplicativo ativo"
        pendentes_fila = self._itens_em_processamento
        if pendentes_fila > 0:
            self._definir_status(
                "listening",
                f"Gravando para {nome_app_destino} ({pendentes_fila} na fila)...",
            )
            self._emitir_toast(
                "Gravando áudio",
                f"{nome_app_destino} · {pendentes_fila} na fila",
                tipo="gravando",
                duracao_segundos=3.0,
                chave_grupo="gravando",
            )
        else:
            self._definir_status("listening", f"Gravando para {nome_app_destino}...")
            self._emitir_toast(
                "Gravando áudio",
                f"Destino: {nome_app_destino}",
                tipo="gravando",
                duracao_segundos=3.0,
                chave_grupo="gravando",
            )

    def _garantir_trabalhador_fila(self) -> None:
        """Mantém um único worker FIFO consumindo transcrições em ordem sem bloquear novas gravações."""
        with self._trava_fila:
            if (
                self._thread_trabalhador_fila is not None
                and self._thread_trabalhador_fila.is_alive()
            ):
                return

            def _laco_fila() -> None:
                laco_fifo = asyncio.new_event_loop()
                asyncio.set_event_loop(laco_fifo)
                ultimo_trabalho = time.monotonic()
                try:
                    while True:
                        try:
                            tarefa = self._fila_transcricoes.get(timeout=1.0)
                        except queue.Empty:
                            with self._trava_fila:
                                ocioso_seg = time.monotonic() - ultimo_trabalho
                                # Mantém o loop + pool TLS keep-alive aquecidos por 120s entre falas
                                if (
                                    self._fila_transcricoes.empty()
                                    and self._itens_em_processamento <= 0
                                    and ocioso_seg >= 120.0
                                ):
                                    self._thread_trabalhador_fila = None
                                    break
                            continue

                        ultimo_trabalho = time.monotonic()

                        try:
                            (
                                id_item,
                                caminho_item,
                                duracao_item,
                                fatias_item,
                                info_app_item,
                            ) = tarefa
                            registrar_evento(
                                "daemon",
                                "fila_inicio",
                                "Iniciando processamento da fila FIFO",
                                id_registro=id_item,
                                duracao_ms=duracao_item,
                                fatias=len(fatias_item or []),
                            )
                            laco_fifo.run_until_complete(
                                self._processar_fluxo_completo(
                                    id_item,
                                    caminho_item,
                                    duracao_item,
                                    arquivos_fatias=fatias_item,
                                    info_app_origem=info_app_item,
                                )
                            )
                        except Exception as erro:
                            registrar_evento(
                                "daemon",
                                "fila_erro",
                                "Erro não tratado ao processar item da fila FIFO",
                                nivel="ERROR",
                                incluir_traceback=True,
                                id_registro=id_item if "id_item" in locals() else "",
                                erro=redigir_segredos(str(erro)),
                            )
                        finally:
                            if "id_item" in locals() and id_item:
                                self._ocultar_toast(f"transcrevendo_{id_item}")
                            with self._trava_fila:
                                self._itens_em_processamento = max(0, self._itens_em_processamento - 1)
                                restantes = self._itens_em_processamento
                            registrar_evento(
                                "daemon",
                                "fila_fim",
                                "Item concluído na fila FIFO",
                                id_registro=id_item if "id_item" in locals() else "",
                                restantes=restantes,
                                gravando=self._esta_gravando,
                            )

                            if self._esta_gravando:
                                if restantes == 0:
                                    self._ocultar_toast("transcrevendo")
                            elif restantes > 0:
                                self._definir_status(
                                    "processing",
                                    f"Transcrevendo fila ({restantes} restante(s))...",
                                )
                                self._emitir_toast(
                                    f"Na fila ({restantes} áudio(s))",
                                    "Processando próxima gravação...",
                                    tipo="transcrevendo",
                                    persistente=True,
                                    chave_grupo="transcrevendo",
                                )
                            else:
                                self._ocultar_toast("transcrevendo")
                                self._ocultar_toasts_por_tipo("transcrevendo")
                                if self._estado_atual == "processing":
                                    self._definir_status("idle", "Concluído")
                            self._fila_transcricoes.task_done()
                finally:
                    async def _fechar_pools_fifo() -> None:
                        try:
                            if hasattr(transcritor, "provedor_groq") and hasattr(
                                transcritor.provedor_groq, "fechar_cliente_loop_atual"
                            ):
                                await transcritor.provedor_groq.fechar_cliente_loop_atual()
                        except Exception:
                            pass
                        try:
                            if hasattr(reescritor, "fechar_cliente_loop_atual"):
                                await reescritor.fechar_cliente_loop_atual()
                        except Exception:
                            pass

                    try:
                        laco_fifo.run_until_complete(_fechar_pools_fifo())
                    except Exception:
                        pass
                    try:
                        laco_fifo.close()
                    except Exception:
                        pass

            self._thread_trabalhador_fila = threading.Thread(
                target=_laco_fila,
                name="FilaTranscricoesFIFOThread",
                daemon=True,
            )
            self._thread_trabalhador_fila.start()

    def _executar_parada(self) -> None:
        self._esta_gravando = False
        self._modo_atual = "ocioso"
        self._tecla_atalho_pressionada = False
        self._ignorar_proxima_soltura = False

        id_registro = self._id_registro_atual
        caminho_audio = self._caminho_audio_atual
        copia_info_app = dict(self._info_app_ativo or {})
        self._id_registro_atual = None
        self._caminho_audio_atual = None

        if not id_registro or not caminho_audio:
            if not self.esta_processando:
                self._definir_status("idle", "Pronto")
            return

        t_parar_ini = time.perf_counter()
        info_gravacao = gravador.parar(caminho_destino=caminho_audio, limpar_fatias=False)
        coletor_desempenho.registrar_etapa(
            "parar_gravacao", (time.perf_counter() - t_parar_ini) * 1000.0
        )
        duracao_ms = int(info_gravacao.get("duration_ms", 0) or 0)
        fatias_sessao = [
            str(item) for item in (info_gravacao.get("chunks_paths") or []) if item
        ]

        if not info_gravacao.get("ok"):
            sessao_falha = self._sessoes_streaming.pop(id_registro, None)
            if sessao_falha is not None:
                sessao_falha.cancelar()
            motivo = info_gravacao.get("reason", "Erro de captura")
            gerenciador_historico.marcar_erro(
                id_registro,
                duracao_ms,
                motivo,
                arquivos_fatias=fatias_sessao or None,
            )
            if not self.esta_processando:
                self._definir_status("error", "Erro ao salvar áudio")
            self._emitir_toast("Erro ao salvar áudio", motivo[:60], tipo="erro", duracao_segundos=3.5)
            return

        caminho_final_audio = Path(info_gravacao.get("path") or caminho_audio)

        sessao_previa = self._sessoes_streaming.get(id_registro)
        streaming_ja_produziu = bool(
            sessao_previa is not None
            and (sessao_previa.fatias_processadas > 0 or sessao_previa.inseriu_alguma_parte)
        )
        if (duracao_ms < 200 or info_gravacao.get("is_silent")) and not streaming_ja_produziu:
            sessao_vazia = self._sessoes_streaming.pop(id_registro, None)
            if sessao_vazia is not None:
                sessao_vazia.cancelar()
            for caminho_fatia in fatias_sessao:
                try:
                    Path(caminho_fatia).unlink(missing_ok=True)
                except Exception:
                    pass
            gerenciador_historico.marcar_vazio(
                id_registro, duracao_ms, caminho_audio=str(caminho_final_audio)
            )
            if not self.esta_processando:
                self._definir_status("idle", "Áudio vazio ou muito curto")
            return

        # Se a sessão já iniciou streaming progressivo durante a fala, enfileira a fatia residual final
        sessao_streaming = self._sessoes_streaming.get(id_registro)
        if sessao_streaming is not None:
            if sessao_streaming.possui_fatias_enfileiradas and fatias_sessao:
                for caminho_fatia in fatias_sessao:
                    sessao_streaming.enfileirar_fatia(Path(caminho_fatia))
                sessao_streaming.finalizar_enfileiramento()
            else:
                sessao_streaming.finalizar_enfileiramento()
                self._sessoes_streaming.pop(id_registro, None)

        # Calcula e emite o toast ANTES de enfileirar no worker FIFO para eliminar corrida
        # em que o worker concluía e chamava _ocultar_toast antes do toast ser exibido.
        usando_streaming = id_registro in self._sessoes_streaming
        with self._trava_fila:
            total_fila = self._itens_em_processamento + 1
            self._itens_em_processamento = total_fila

        detalhe_fila = (
            f"Transcrevendo ({total_fila} na fila)..."
            if total_fila > 1
            else "Transcrevendo..."
        )
        self._definir_status("processing", detalhe_fila)
        modo_toasts_cfg = getattr(obter_configuracoes(), "modo_toasts_fatias", "individual") or "individual"
        chave_toast_fila = (
            f"transcrevendo_{id_registro}"
            if modo_toasts_cfg == "individual"
            else "transcrevendo"
        )
        if not usando_streaming:
            self._emitir_toast(
                "Transcrevendo áudio..." if total_fila == 1 else f"Na fila ({total_fila} áudios)",
                "Pode apertar Option para gravar outro",
                tipo="transcrevendo",
                persistente=True,
                chave_grupo=chave_toast_fila,
                progresso_estimado_segundos=5.0,
            )

        registrar_evento(
            "daemon",
            "parada_gravacao",
            "Gravação encerrada e enfileirada para transcrição",
            id_registro=id_registro,
            duracao_ms=duracao_ms,
            fatias=len(fatias_sessao),
            streaming=usando_streaming,
            total_fila=total_fila,
        )

        self._fila_transcricoes.put(
            (
                id_registro,
                caminho_final_audio,
                duracao_ms,
                fatias_sessao,
                copia_info_app,
            )
        )
        self._garantir_trabalhador_fila()

    async def _processar_fluxo_completo(
        self,
        id_registro: str,
        caminho_audio: Path,
        duracao_ms: int,
        arquivos_fatias: Optional[list[str]] = None,
        info_app_origem: Optional[dict] = None,
    ) -> None:
        configuracoes = obter_configuracoes()
        t_fluxo_ini = time.perf_counter()
        lista_fatias = [str(f) for f in (arquivos_fatias or []) if f]
        info_app_sessao = info_app_origem if info_app_origem is not None else self._info_app_ativo
        modo_toasts = getattr(configuracoes, "modo_toasts_fatias", "individual") or "individual"
        chave_toast_item = (
            f"transcrevendo_{id_registro}" if modo_toasts == "individual" else "transcrevendo"
        )

        # Caminho 1: sessão já transcrita progressivamente por fatias durante a fala
        sessao_streaming = self._sessoes_streaming.pop(id_registro, None)
        if sessao_streaming is not None and sessao_streaming.possui_fatias_enfileiradas:
            await self._finalizar_sessao_streaming(
                sessao_streaming,
                id_registro=id_registro,
                caminho_audio=caminho_audio,
                duracao_ms=duracao_ms,
                lista_fatias=lista_fatias,
                configuracoes=configuracoes,
            )
            return

        def _ao_progredir_transcricao(parte: int, total: int, provedor_nome: str) -> None:
            rotulo = _rotular_provedor(provedor_nome) if provedor_nome != "iniciando" else ""
            if provedor_nome not in ("iniciando", "groq", ""):
                self._notificar_emergencia_local_uma_vez(provedor_nome)
            if total > 1 and modo_toasts == "individual":
                chave_parte = f"parte_{id_registro}_{parte}"
                self._emitir_toast(
                    f"Transcrevendo parte {parte}/{total}",
                    f"Motor: {rotulo}" if rotulo else "Processando fatia...",
                    tipo="transcrevendo",
                    persistente=True,
                    chave_grupo=chave_parte,
                    progresso_estimado_segundos=5.0,
                    rotulo_progresso=f"{parte}/{total}",
                )
            else:
                if total > 1:
                    subtitulo = f"Parte {parte}/{total}" + (f" · {rotulo}" if rotulo else "")
                    progresso_parcial = max(0.08, (parte - 1) / float(total))
                else:
                    subtitulo = f"Motor: {rotulo}" if rotulo else "Processando áudio..."
                    progresso_parcial = None
                self._emitir_toast(
                    "Transcrevendo áudio...",
                    subtitulo,
                    tipo="transcrevendo",
                    persistente=True,
                    chave_grupo=chave_toast_item,
                    progresso=progresso_parcial,
                    progresso_estimado_segundos=5.0 if progresso_parcial is None else None,
                    rotulo_progresso=f"{parte}/{total}" if total > 1 else None,
                )

        def _ao_concluir_fatia_lote(
            parte: int,
            total: int,
            resultado_fatia: dict,
            _acumulado: str,
            _delta: str,
        ) -> None:
            if total > 1 and modo_toasts == "individual":
                chave_parte = f"parte_{id_registro}_{parte}"
                rotulo_p = _rotular_provedor(str(resultado_fatia.get("provider") or "groq"))
                self._emitir_toast(
                    f"Parte {parte}/{total} pronta",
                    f"Motor: {rotulo_p}",
                    tipo="sucesso",
                    duracao_segundos=1.25,
                    persistente=False,
                    chave_grupo=chave_parte,
                    progresso=1.0,
                    rotulo_progresso="100%",
                )

        try:
            fatias_validas = [
                Path(f) for f in lista_fatias if Path(f).exists() and Path(f).stat().st_size > 0
            ]
            t_stt_ini = time.perf_counter()
            if fatias_validas:
                if len(fatias_validas) > 1 and modo_toasts == "individual":
                    self._ocultar_toast(chave_toast_item)
                    self._ocultar_toast("transcrevendo")
                try:
                    resultado_stt = await asyncio.wait_for(
                        transcritor.transcrever_fatias(
                            fatias_validas,
                            idioma=configuracoes.idioma,
                            ao_progredir=_ao_progredir_transcricao,
                            ao_concluir_fatia=_ao_concluir_fatia_lote,
                        ),
                        timeout=180.0,
                    )
                except TypeError:
                    try:
                        resultado_stt = await asyncio.wait_for(
                            transcritor.transcrever_fatias(
                                fatias_validas,
                                idioma=configuracoes.idioma,
                                ao_progredir=_ao_progredir_transcricao,
                            ),
                            timeout=180.0,
                        )
                    except TypeError:
                        resultado_stt = await asyncio.wait_for(
                            transcritor.transcrever_fatias(
                                fatias_validas,
                                idioma=configuracoes.idioma,
                            ),
                            timeout=180.0,
                        )
            else:
                try:
                    resultado_stt = await asyncio.wait_for(
                        transcritor.transcrever(
                            caminho_audio,
                            idioma=configuracoes.idioma,
                            ao_progredir=_ao_progredir_transcricao,
                        ),
                        timeout=180.0,
                    )
                except TypeError:
                    resultado_stt = await asyncio.wait_for(
                        transcritor.transcrever(
                            caminho_audio,
                            idioma=configuracoes.idioma,
                        ),
                        timeout=180.0,
                    )
            self._ocultar_toast(chave_toast_item)
            t_stt_ms = (time.perf_counter() - t_stt_ini) * 1000.0
            coletor_desempenho.registrar_etapa("upload_stt", t_stt_ms)
            registrar_evento(
                "daemon",
                "stt_concluido",
                "Etapa STT finalizada",
                nivel="INFO" if resultado_stt.get("ok") else "ERROR",
                id_registro=id_registro,
                provedor=resultado_stt.get("provider"),
                ok=resultado_stt.get("ok"),
                took_ms=resultado_stt.get("took_ms"),
                caracteres=len(str(resultado_stt.get("text") or "")),
            )
            if not resultado_stt.get("ok") or not resultado_stt.get("text"):
                if resultado_stt.get("ok") and resultado_stt.get("alucinacao_filtrada"):
                    registrar_evento(
                        "daemon",
                        "alucinacao_descartada",
                        "Texto fantasma de silêncio descartado pelo filtro anti-alucinação",
                        id_registro=id_registro,
                        provedor=resultado_stt.get("provider"),
                    )
                    gerenciador_historico.marcar_vazio(
                        id_registro,
                        duracao_ms,
                        caminho_audio=str(caminho_audio),
                    )
                    if not self._esta_gravando and self._itens_em_processamento <= 1:
                        self._definir_status("idle", "Silêncio detectado — nada inserido")
                    return
                mensagem_erro = redigir_segredos(
                    resultado_stt.get("error") or "Transcrição não retornou texto"
                )
                texto_parcial = (resultado_stt.get("text_parcial") or resultado_stt.get("text") or "").strip()
                if texto_parcial:
                    self._ultimo_texto_transcrito = texto_parcial
                    gerenciador_historico.marcar_escrito_nao_enviado(
                        id_registro=id_registro,
                        duracao_ms=duracao_ms,
                        texto_bruto=texto_parcial,
                        texto_final=texto_parcial,
                        tom=configuracoes.tom,
                        provedor=resultado_stt.get("provider"),
                        caminho_audio=str(caminho_audio),
                        motivo=f"Transcrição parcial preservada — {mensagem_erro}",
                        arquivos_fatias=lista_fatias or None,
                    )
                    try:
                        pyperclip.copy(texto_parcial)
                    except Exception:
                        pass
                    self._emitir_toast(
                        "Transcrição parcial salva",
                        "Texto parcial copiado — fatias preservadas",
                        tipo="aviso",
                        duracao_segundos=4.0,
                    )
                    if not self._esta_gravando and self._itens_em_processamento <= 1:
                        self._definir_status("error", mensagem_erro)
                    self._ultima_duracao_audio_ms = duracao_ms
                    self._notificar_conclusao_transcricao(texto_parcial, False)
                    self._registrar_falha_operacional(mensagem_erro)
                    return

                gerenciador_historico.marcar_erro(
                    id_registro,
                    duracao_ms,
                    mensagem_erro,
                    provedor=resultado_stt.get("provider"),
                    caminho_audio=str(caminho_audio),
                    arquivos_fatias=lista_fatias or None,
                )
                self._emitir_toast(
                    "Falha na transcrição",
                    "Áudio e fatias salvos para recuperação",
                    tipo="erro",
                    duracao_segundos=4.0,
                )
                if not self._esta_gravando and self._itens_em_processamento <= 1:
                    self._definir_status("error", mensagem_erro)
                self._registrar_falha_operacional(mensagem_erro)
                return

            self._erros_consecutivos = 0
            texto_bruto = resultado_stt["text"].strip()
            provedor_usado = resultado_stt.get("provider", configuracoes.provedor)
            chave_apelido_usada = resultado_stt.get("chave_apelido")
            if bool(getattr(configuracoes, "filtro_silencio_alucinacao_ativo", True)):
                texto_bruto_limpo, foi_aluc = filtrar_alucinacao_whisper(
                    texto_bruto,
                    no_speech_prob=float(resultado_stt.get("no_speech_prob_media") or 0.0),
                    duracao_ms=duracao_ms,
                )
                if foi_aluc or not texto_bruto_limpo:
                    gerenciador_historico.marcar_vazio(
                        id_registro,
                        duracao_ms,
                        caminho_audio=str(caminho_audio),
                    )
                    if not self._esta_gravando and self._itens_em_processamento <= 1:
                        self._definir_status("idle", "Silêncio detectado — nada inserido")
                    return
                texto_bruto = texto_bruto_limpo

            deve_traduzir = configuracoes.traduzir_para_ingles
            nome_app_ativo = (info_app_sessao.get("name") or "").lower()
            if not deve_traduzir and configuracoes.apps_traducao_automatica:
                for app_auto in configuracoes.apps_traducao_automatica:
                    if app_auto.lower() in nome_app_ativo:
                        deve_traduzir = True
                        break

            t_llm_ini = time.perf_counter()
            resultado_reescrita = await asyncio.wait_for(
                reescritor.reescrever(
                    texto_bruto=texto_bruto,
                    tom=configuracoes.tom,
                    correcao_gramatical=configuracoes.correcao_gramatical,
                    traduzir_para_ingles=deve_traduzir,
                ),
                timeout=45.0,
            )
            t_llm_ms = (time.perf_counter() - t_llm_ini) * 1000.0
            coletor_desempenho.registrar_etapa("reescrita_llm", t_llm_ms)
            texto_final = resultado_reescrita.get("text", texto_bruto).strip()
            gramatica_aplicada = bool(resultado_reescrita.get("grammar_fixed", False))
            self._ultimo_texto_transcrito = texto_final

            t_campo_ini = time.perf_counter()
            inserido = False
            possui_foco_estrito, _nome_app, elemento_focado = encontrar_editavel_focado()
            foco_confirmado = bool(possui_foco_estrito)

            if possui_foco_estrito:
                coletor_desempenho.registrar_etapa("cacar_campo", (time.perf_counter() - t_campo_ini) * 1000.0)
                t_colar_ini = time.perf_counter()
                self._disparar_animacao_colagem_cursor(elemento_focado)
                inserido = inseridor.inserir_texto(
                    texto_final, metodo=configuracoes.metodo_insercao
                )
                coletor_desempenho.registrar_etapa("colar", (time.perf_counter() - t_colar_ini) * 1000.0)
            elif configuracoes.cacar_input_automatico:
                campo_alvo = cacar_input_visivel(
                    profundidade_maxima=configuracoes.profundidade_busca_ax
                )
                if campo_alvo is not None:
                    focou_ok = focar_elemento(
                        campo_alvo,
                        permitir_clique_fallback=configuracoes.clicar_para_focar_input,
                    )
                    if focou_ok:
                        foco_confirmado = True
                        time.sleep(0.06)
                coletor_desempenho.registrar_etapa("cacar_campo", (time.perf_counter() - t_campo_ini) * 1000.0)
                if foco_confirmado or campo_alvo is not None:
                    t_colar_ini = time.perf_counter()
                    self._disparar_animacao_colagem_cursor(campo_alvo)
                    inserido = inseridor.inserir_texto(
                        texto_final, metodo=configuracoes.metodo_insercao
                    )
                    coletor_desempenho.registrar_etapa("colar", (time.perf_counter() - t_colar_ini) * 1000.0)
                else:
                    inserido = False
            else:
                coletor_desempenho.registrar_etapa("cacar_campo", (time.perf_counter() - t_campo_ini) * 1000.0)
                t_colar_ini = time.perf_counter()
                self._disparar_animacao_colagem_cursor(None)
                inserido = inseridor.inserir_texto(
                    texto_final, metodo=configuracoes.metodo_insercao
                )
                coletor_desempenho.registrar_etapa("colar", (time.perf_counter() - t_colar_ini) * 1000.0)

            t_total_ms = (time.perf_counter() - t_fluxo_ini) * 1000.0
            coletor_desempenho.registrar_etapa("fluxo_total", t_total_ms)
            coletor_desempenho.registrar_sessao(
                {
                    "id_registro": id_registro,
                    "provedor": provedor_usado,
                    "duracao_audio_ms": duracao_ms,
                    "upload_stt_ms": round(t_stt_ms, 1),
                    "reescrita_llm_ms": round(t_llm_ms, 1),
                    "fluxo_total_ms": round(t_total_ms, 1),
                }
            )

            if not inserido:
                if bool(getattr(configuracoes, "alerta_modal_sem_foco", False)):
                    inserido = exibir_alerta_selecao_campo(texto_final)
                else:
                    try:
                        pyperclip.copy(texto_final)
                    except Exception:
                        pass

            if inserido:
                gerenciador_historico.marcar_enviado(
                    id_registro=id_registro,
                    duracao_ms=duracao_ms,
                    texto_bruto=texto_bruto,
                    texto_final=texto_final,
                    tom=configuracoes.tom,
                    gramatica_corrigida=gramatica_aplicada,
                    provedor=provedor_usado,
                    caminho_audio=str(caminho_audio),
                )
                # Remove fatias temporárias apenas após envio bem-sucedido e consolidado existente
                if caminho_audio.exists() and caminho_audio.stat().st_size > 0:
                    for caminho_fatia in lista_fatias:
                        try:
                            Path(caminho_fatia).unlink(missing_ok=True)
                        except Exception:
                            pass
                if not self._esta_gravando and self._itens_em_processamento <= 1:
                    self._definir_status("idle", "Concluído e enviado")
                self._emitir_toast(
                    "Texto inserido",
                    f"Motor: {_rotular_provedor(provedor_usado, chave_apelido_usada)}",
                    tipo="sucesso",
                    duracao_segundos=2.6,
                    chave_grupo=f"concluido_{id_registro}",
                    progresso=1.0,
                )
            else:
                gerenciador_historico.marcar_escrito_nao_enviado(
                    id_registro=id_registro,
                    duracao_ms=duracao_ms,
                    texto_bruto=texto_bruto,
                    texto_final=texto_final,
                    tom=configuracoes.tom,
                    gramatica_corrigida=gramatica_aplicada,
                    provedor=provedor_usado,
                    caminho_audio=str(caminho_audio),
                    motivo="Texto transcrito e copiado — inserção automática no cursor não confirmada",
                    arquivos_fatias=lista_fatias or None,
                )
                duracao_rec = calcular_duracao_recuperacao_segundos(duracao_ms, configuracoes)
                if not self._esta_gravando and self._itens_em_processamento <= 1:
                    self._definir_status("idle", "Copiado — clique no campo e dê Cmd+V")
                self._emitir_toast(
                    "Copiado para Cmd+V",
                    f"Nenhum campo focado — recuperação ativa por {duracao_rec}s",
                    tipo="aviso",
                    duracao_segundos=3.8,
                    chave_grupo=f"concluido_{id_registro}",
                )

            self._ultima_duracao_audio_ms = duracao_ms
            self._notificar_conclusao_transcricao(
                texto_final, bool(foco_confirmado and inserido)
            )

        except Exception as erro:
            erro_seguro = redigir_segredos(str(erro))
            registrar_evento(
                "daemon",
                "fluxo_erro",
                "Erro inesperado no fluxo completo de transcrição",
                nivel="ERROR",
                incluir_traceback=True,
                id_registro=id_registro,
                erro=erro_seguro,
            )
            gerenciador_historico.marcar_erro(
                id_registro,
                duracao_ms,
                f"Erro inesperado no fluxo de transcrição: {erro_seguro}",
                caminho_audio=str(caminho_audio),
                arquivos_fatias=lista_fatias or None,
            )
            if not self._esta_gravando and self._itens_em_processamento <= 1:
                self._definir_status("error", erro_seguro)
            self._emitir_toast("Erro inesperado", erro_seguro[:70], tipo="erro", duracao_segundos=4.0)
            self._registrar_falha_operacional(erro_seguro)
        finally:
            self._ocultar_toast(chave_toast_item)

    async def _finalizar_sessao_streaming(
        self,
        sessao: SessaoStreamingFatias,
        id_registro: str,
        caminho_audio: Path,
        duracao_ms: int,
        lista_fatias: list[str],
        configuracoes,
    ) -> None:
        """Consolida o resultado de uma sessão transcrita progressivamente durante a gravação."""
        concluiu = await asyncio.to_thread(sessao.aguardar_conclusao, 180.0)
        if not concluiu:
            sessao.cancelar()
            await asyncio.to_thread(sessao.aguardar_conclusao, 2.0)
        self._ocultar_toast(f"transcrevendo_{id_registro}")
        self._ocultar_toast("transcrevendo")
        for chave_emitida in list(sessao._chaves_toasts_emitidos):
            if chave_emitida == "transcrevendo":
                self._ocultar_toast(chave_emitida)

        # Se sobrou cauda retida na costura final, reescreve (se aplicável) e consolida em texto_final
        cauda_residual = sessao.cauda_costura_pendente.strip()
        sessao.cauda_costura_pendente = ""
        if cauda_residual:
            if sessao.reescrever_por_fatia:
                res_cauda = await reescritor.reescrever(
                    texto_bruto=cauda_residual,
                    tom=sessao.tom,
                    correcao_gramatical=sessao.correcao_gramatical,
                    traduzir_para_ingles=sessao.deve_traduzir,
                    tempo_limite_segundos=12.0,
                )
                cauda_final = (res_cauda.get("text") or cauda_residual).strip()
            else:
                cauda_final = cauda_residual
            if cauda_final:
                sessao.trechos_pendentes_insercao.append(cauda_final)
                sessao.texto_final_acumulado = (
                    f"{sessao.texto_final_acumulado} {cauda_final}".strip()
                    if sessao.texto_final_acumulado
                    else cauda_final
                )

        texto_bruto = sessao.texto_bruto_acumulado.strip()
        texto_final = (sessao.texto_final_acumulado or texto_bruto).strip()
        provedor_usado = sessao.provedor_principal or configuracoes.provedor

        if not texto_final:
            for chave_emitida in list(sessao._chaves_toasts_emitidos):
                self._ocultar_toast(chave_emitida)
            if not sessao.erros_fatias and sessao.fatias_silenciosas > 0:
                gerenciador_historico.marcar_vazio(
                    id_registro,
                    duracao_ms,
                    caminho_audio=str(caminho_audio),
                )
                if not self._esta_gravando and self._itens_em_processamento <= 1:
                    self._definir_status("idle", "Silêncio detectado — nada inserido")
                return
            motivo = redigir_segredos(
                " | ".join(sessao.erros_fatias)
                if sessao.erros_fatias
                else "Transcrição progressiva não retornou texto"
            )
            registrar_evento(
                "daemon",
                "streaming_vazio",
                "Sessão de streaming concluída sem texto",
                nivel="ERROR",
                id_registro=id_registro,
                motivo=motivo,
            )
            gerenciador_historico.marcar_erro(
                id_registro,
                duracao_ms,
                motivo,
                provedor=provedor_usado,
                caminho_audio=str(caminho_audio),
                arquivos_fatias=lista_fatias or None,
            )
            self._emitir_toast(
                "Falha na transcrição",
                "Áudio e fatias salvos para recuperação",
                tipo="erro",
                duracao_segundos=4.0,
            )
            if not self._esta_gravando and self._itens_em_processamento <= 1:
                self._definir_status("error", motivo)
            self._registrar_falha_operacional(motivo)
            return

        self._erros_consecutivos = 0
        self._ultimo_texto_transcrito = texto_final

        # Insere o restante pendente (ou tudo de uma vez se insercao_progressiva_ativa=False)
        inserido_final = sessao.inseriu_alguma_parte
        foco_confirmado = sessao.foco_confirmado

        if not sessao.inserir_progressivo:
            if not sessao.reescrever_por_fatia:
                res_re = await reescritor.reescrever(
                    texto_bruto=texto_bruto,
                    tom=sessao.tom,
                    correcao_gramatical=sessao.correcao_gramatical,
                    traduzir_para_ingles=sessao.deve_traduzir,
                )
                texto_final = (res_re.get("text") or texto_bruto).strip()
                sessao.gramatica_aplicada = bool(res_re.get("grammar_fixed", False))
                self._ultimo_texto_transcrito = texto_final
            inserido_final, foco_confirmado = self._inserir_trecho_no_campo(
                texto_final, configuracoes
            )
        elif sessao.trechos_pendentes_insercao:
            trecho_pendente = " ".join(sessao.trechos_pendentes_insercao).strip()
            ok_pend, foco_pend = self._inserir_trecho_no_campo(
                trecho_pendente,
                configuracoes,
                exigir_foco_confirmado=True,
                forcar_espaco_inicial=sessao.inseriu_alguma_parte,
            )
            if ok_pend:
                sessao.trechos_pendentes_insercao.clear()
                inserido_final = True
                foco_confirmado = foco_confirmado or foco_pend
            else:
                # Se alguma parte pendente não pôde ser inserida, não marca como totalmente enviado
                inserido_final = False
                foco_confirmado = False

        houve_erro_fatia = bool(sessao.erros_fatias)
        sucesso_total = bool(inserido_final and not houve_erro_fatia)

        if not sucesso_total:
            try:
                pyperclip.copy(texto_final)
            except Exception:
                pass

        if sucesso_total:
            gerenciador_historico.marcar_enviado(
                id_registro=id_registro,
                duracao_ms=duracao_ms,
                texto_bruto=texto_bruto,
                texto_final=texto_final,
                tom=sessao.tom,
                gramatica_corrigida=sessao.gramatica_aplicada,
                provedor=provedor_usado,
                caminho_audio=str(caminho_audio),
            )
            if caminho_audio.exists() and caminho_audio.stat().st_size > 0:
                for caminho_fatia in lista_fatias:
                    try:
                        Path(caminho_fatia).unlink(missing_ok=True)
                    except Exception:
                        pass
            if not self._esta_gravando and self._itens_em_processamento <= 1:
                self._definir_status("idle", "Concluído em tempo real")
            self._emitir_toast(
                "Transcrição finalizada",
                f"{sessao.fatias_processadas} parte(s) · {_rotular_provedor(provedor_usado)}",
                tipo="sucesso",
                duracao_segundos=2.8,
                chave_grupo=f"concluido_{id_registro}",
                progresso=1.0,
            )
        else:
            motivo_parcial = redigir_segredos(
                " | ".join(sessao.erros_fatias)
                if houve_erro_fatia
                else "Texto transcrito em tempo real e copiado para Cmd+V"
            )
            gerenciador_historico.marcar_escrito_nao_enviado(
                id_registro=id_registro,
                duracao_ms=duracao_ms,
                texto_bruto=texto_bruto,
                texto_final=texto_final,
                tom=sessao.tom,
                gramatica_corrigida=sessao.gramatica_aplicada,
                provedor=provedor_usado,
                caminho_audio=str(caminho_audio),
                motivo=motivo_parcial,
                arquivos_fatias=lista_fatias or None,
            )
            if not self._esta_gravando and self._itens_em_processamento <= 1:
                self._definir_status("idle", "Copiado — dê Cmd+V se necessário")

        self._ultima_duracao_audio_ms = duracao_ms
        self._notificar_conclusao_transcricao(
            texto_final, bool(foco_confirmado and sucesso_total)
        )

    def cancelar_gravacao(self) -> bool:
        """Cancela a gravação atual preservando o áudio em OGG e marcando como cancelado no histórico."""
        with self._trava:
            self._tecla_atalho_pressionada = False
            self._ignorar_proxima_soltura = False

            if self._esta_gravando or gravador.esta_gravando:
                self._esta_gravando = False
                self._modo_atual = "ocioso"

                id_cancelado = self._id_registro_atual
                caminho_cancelado = self._caminho_audio_atual
                self._id_registro_atual = None
                self._caminho_audio_atual = None

                if id_cancelado:
                    sessao_ativa = self._sessoes_streaming.pop(id_cancelado, None)
                    if sessao_ativa is not None:
                        sessao_ativa.cancelar()

                diretorio_audios = _obter_diretorio_audios()
                diretorio_audios.mkdir(parents=True, exist_ok=True)
                caminho_destino = caminho_cancelado or (
                    diretorio_audios / f"{id_cancelado or 'cancelado'}.ogg"
                )
                resultado = gravador.cancelar(caminho_destino=caminho_destino)

                audio_salvo = resultado.get("path") if resultado.get("ok") else None
                duracao_ms = int(resultado.get("duration_ms", 0) or 0)

                if id_cancelado:
                    gerenciador_historico.marcar_cancelado(
                        id_cancelado,
                        duracao_ms=duracao_ms,
                        caminho_audio=str(audio_salvo)
                        if audio_salvo
                        else str(caminho_destino),
                    )
                self._definir_status("idle", "Gravação cancelada (áudio preservado)")
                return True
            return False

    def _tratar_parada_automatica(self) -> None:
        """Acionado pelo gravador quando o tempo máximo de silêncio contínuo é atingido."""
        with self._trava:
            if self._esta_gravando or gravador.esta_gravando:
                self._modo_atual = "ocioso"
                self._definir_status(
                    "processing", "Silêncio detectado — transcrevendo..."
                )
                self._executar_parada()

    async def recuperar_e_inserir(self, id_registro: str) -> bool:
        """Recupera uma gravação pendente/cancelada do histórico e insere no cursor ativo."""
        await asyncio.sleep(0.6)

        registro = gerenciador_historico.obter_registro(id_registro)
        if not registro:
            return False

        texto_para_inserir = registro.get("text_final") or registro.get("text_raw")
        configuracoes = obter_configuracoes()

        if not texto_para_inserir:
            caminho_audio = Path(registro.get("audio_path") or "")
            tem_fatias = bool(registro.get("chunk_files_json"))
            if not tem_fatias and (not caminho_audio.exists() or caminho_audio.stat().st_size == 0):
                self._definir_status(
                    "error", "Arquivo de áudio não encontrado para recuperação"
                )
                return False

            self._definir_status("processing", "Transcrevendo áudio recuperado...")
            resultado_stt = await transcritor.transcrever_registro(
                registro,
                idioma=registro.get("language") or configuracoes.idioma,
            )
            if not resultado_stt.get("ok") or not resultado_stt.get("text"):
                self._definir_status("error", "Falha ao transcrever áudio recuperado")
                return False

            texto_bruto = resultado_stt["text"].strip()
            resultado_reescrita = await reescritor.reescrever(
                texto_bruto=texto_bruto,
                tom=registro.get("tone") or configuracoes.tom,
                correcao_gramatical=configuracoes.correcao_gramatical,
                traduzir_para_ingles=configuracoes.traduzir_para_ingles,
            )
            texto_para_inserir = resultado_reescrita.get("text", texto_bruto).strip()

        if not texto_para_inserir:
            return False

        inserido_ok = inseridor.inserir_texto(
            texto_para_inserir, metodo=configuracoes.metodo_insercao
        )
        if inserido_ok:
            gerenciador_historico.marcar_enviado(
                id_registro=id_registro,
                duracao_ms=registro.get("duration_ms") or 0,
                texto_bruto=registro.get("text_raw") or texto_para_inserir,
                texto_final=texto_para_inserir,
                tom=registro.get("tone") or "verbatim",
                caminho_audio=registro.get("audio_path"),
            )
            self._definir_status("idle", "Áudio recuperado e colado no cursor")
            return True

        self._definir_status("error", "Não foi possível colar no cursor (verifique foco)")
        return False

    def _criar_ou_garantir_escutador(self) -> bool:
        """Cria um único `keyboard.Listener` de forma estritamente idempotente sob trava."""
        with self._trava_escuta:
            if self._escutador is not None:
                if bool(self._escutador.is_alive()):
                    return True
                fila_ant = getattr(self, "_fila_teclas_ativa", None)
                if fila_ant is not None:
                    try:
                        fila_ant.put(None)
                    except Exception:
                        pass
                    self._fila_teclas_ativa = None
                try:
                    self._escutador.stop()
                except Exception:
                    pass
                self._escutador = None

            try:
                # Despacha eventos do CGEventTap para uma fila ordenada sem jamais bloquear o WindowServer
                fila_teclas: queue.Queue = queue.Queue()

                def _consumir_eventos_teclado() -> None:
                    while True:
                        ev = fila_teclas.get()
                        if ev is None:
                            break
                        acao, tecla_ev = ev
                        try:
                            if acao == "press":
                                self.ao_pressionar(tecla_ev)
                            else:
                                self.ao_soltar(tecla_ev)
                        except Exception:
                            pass
                        finally:
                            fila_teclas.task_done()

                threading.Thread(
                    target=_consumir_eventos_teclado,
                    name="DespachoEventosTecladoThread",
                    daemon=True,
                ).start()

                novo_escutador = keyboard.Listener(
                    on_press=lambda t: fila_teclas.put(("press", t)),
                    on_release=lambda t: fila_teclas.put(("release", t)),
                )
                novo_escutador.daemon = True
                novo_escutador.start()
                self._fila_teclas_ativa = fila_teclas
                self._escutador = novo_escutador
                return bool(novo_escutador.is_alive())
            except Exception:
                self._escutador = None
                return False

    def forcar_recriacao_escutador(self) -> bool:
        """Encerra o listener atual (mesmo se vivo com CGEventTap travado) e cria uma nova instância."""
        with self._trava_escuta:
            fila_ant = getattr(self, "_fila_teclas_ativa", None)
            if fila_ant is not None:
                try:
                    fila_ant.put(None)
                except Exception:
                    pass
                self._fila_teclas_ativa = None
            if self._escutador is not None:
                try:
                    self._escutador.stop()
                except Exception:
                    pass
                self._escutador = None
            return self._criar_ou_garantir_escutador()

    def _laco_supervisao_escutador(self) -> None:
        """Verifica a cada 8s se o listener global morreu e tenta recriá-lo silenciosamente."""
        while not self._evento_parar_supervisao.wait(timeout=8.0):
            if not self._escuta_desejada:
                break
            if not self.escuta_ativa:
                self._criar_ou_garantir_escutador()

    def iniciar_escuta(
        self, laco_eventos: Optional[asyncio.AbstractEventLoop] = None
    ) -> bool:
        """
        Inicia o escutador global de teclado de forma estritamente idempotente.
        Se já houver um listener vivo, reutiliza a mesma instância e retorna `True`.
        """
        gravador.ao_parar_automatico = self._tratar_parada_automatica
        gravador.ao_salvar_fatia = self._ao_salvar_fatia_em_disco

        if laco_eventos is not None:
            self._laco_eventos = laco_eventos

        with self._trava_escuta:
            self._escuta_desejada = True
            self._evento_parar_supervisao.clear()

            ja_estava_ativo = (
                self._escutador is not None and bool(self._escutador.is_alive())
            )
            escuta_ok = self._criar_ou_garantir_escutador()

            if (
                self._thread_supervisao_escuta is None
                or not self._thread_supervisao_escuta.is_alive()
            ):
                self._thread_supervisao_escuta = threading.Thread(
                    target=self._laco_supervisao_escutador,
                    daemon=True,
                )
                self._thread_supervisao_escuta.start()

        if not ja_estava_ativo and escuta_ok and not self._esta_gravando and not self.esta_processando:
            self._definir_status("idle", "Pronto")

        return escuta_ok

    def parar_escuta(self) -> None:
        """Encerra o escutador global de teclado e sua thread de supervisão."""
        with self._trava_escuta:
            self._escuta_desejada = False
            self._evento_parar_supervisao.set()
            fila_ant = getattr(self, "_fila_teclas_ativa", None)
            if fila_ant is not None:
                try:
                    fila_ant.put(None)
                except Exception:
                    pass
                self._fila_teclas_ativa = None
            if self._escutador is not None:
                try:
                    self._escutador.stop()
                except Exception:
                    pass
                self._escutador = None

    def obter_estado_tempo_real(self) -> dict:
        """Retorna snapshot em tempo real para o stream SSE `/eventos` e API `/status`."""
        bandas = (
            gravador.obter_bandas_voz()
            if hasattr(gravador, "obter_bandas_voz")
            else [0.0] * 13
        )
        grave, medio, agudo = (
            gravador.obter_faixas_voz()
            if hasattr(gravador, "obter_faixas_voz")
            else (0.0, 0.0, 0.0)
        )
        cfg = obter_configuracoes()
        return {
            "estado": self._estado_atual,
            "detalhe": self._detalhe_atual,
            "esta_gravando": self.esta_gravando,
            "esta_processando": self.esta_processando,
            "tamanho_fila": self._itens_em_processamento,
            "modo_atual": self.modo_atual,
            "nivel_voz": float(gravador.nivel_atual),
            "bandas_voz": bandas,
            "faixas_voz": {"grave": grave, "medio": medio, "agudo": agudo},
            "overlay_style": cfg.estilo_overlay,
            "toast_style": cfg.estilo_toast,
            "escuta_ativa": self.escuta_ativa,
            "erros_consecutivos": self._erros_consecutivos,
            "provedor_ativo_efetivo": transcritor.obter_ultimo_provedor_utilizado(),
        }


servico_voz = ServicoVoz()
