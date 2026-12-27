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
from config import DIRETORIO_AUDIOS, obter_configuracoes
from history import gerenciador_historico
from input_hunter import cacar_input_visivel, focar_elemento
from inserter import inseridor
from prompt_modal import exibir_alerta_selecao_campo
from protocolo_inicializacao import protocolo_inicializacao
from recorder import gravador
from rewriter import reescritor
from transcriber import transcritor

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


def _rotular_provedor(nome_provedor: str) -> str:
    """Converte identificador técnico do provedor em rótulo amigável em PT-BR."""
    if not nome_provedor:
        return "Local"
    base = nome_provedor.split(":", 1)[0]
    rotulo = _ROTULOS_PROVEDORES_CURTOS.get(base, base)
    if ":" in nome_provedor:
        return f"{rotulo} ({nome_provedor.split(':', 1)[1]})"
    return rotulo


def _obter_diretorio_audios() -> Path:
    """Obtém dinamicamente o diretório de áudios respeitando redirecionamentos em testes."""
    if DIRETORIO_AUDIOS != _DIRETORIO_AUDIOS_INICIAL:
        return DIRETORIO_AUDIOS
    return modulo_config.DIRETORIO_AUDIOS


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
        self.ao_solicitar_reinicio: Optional[Callable[[str], None]] = None
        self._observadores_status: list[Callable[[str, Optional[str]], None]] = []
        self._ultimo_texto_transcrito: str = ""
        self._erros_consecutivos: int = 0
        self._instante_tecla_pressionada: float = 0.0
        self._reparo_em_andamento: bool = False

        self._id_registro_atual: Optional[str] = None
        self._caminho_audio_atual: Optional[Path] = None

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
    ) -> None:
        """Dispara notificação toast nativa em pilha caso habilitada nas configurações."""
        if not bool(getattr(obter_configuracoes(), "exibir_toasts_nativos", True)):
            return
        if self.ao_exibir_toast is None:
            return
        try:
            self.ao_exibir_toast(titulo, subtitulo, tipo, duracao_segundos, persistente, chave_grupo)
        except TypeError:
            try:
                self.ao_exibir_toast(titulo, subtitulo, tipo, duracao_segundos, persistente)
            except Exception:
                pass
        except Exception:
            pass

    def _ocultar_toast(self, chave_grupo: Optional[str] = None) -> None:
        """Solicita fechamento suave de um toast específico pelo seu `chave_grupo`."""
        if self.ao_ocultar_toast is None:
            return
        try:
            self.ao_ocultar_toast(chave_grupo)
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
                        "Bateria de 7 testes concluída com sucesso",
                        tipo="sucesso",
                        duracao_segundos=3.0,
                    )
                    return

                if self.ao_solicitar_reinicio is not None and self._pode_auto_reiniciar():
                    self._emitir_toast(
                        "Reiniciando serviço",
                        f"Motivo: {motivo[:60]}",
                        tipo="aviso",
                        duracao_segundos=3.5,
                    )
                    self.ao_solicitar_reinicio(motivo)
            except Exception as erro:
                print(f"[DAEMON] Aviso na rotina de auto-recuperação: {erro}")
            finally:
                self._reparo_em_andamento = False

        threading.Thread(
            target=_rotina_auto_recuperacao,
            name="AutoRecuperacaoServicoThread",
            daemon=True,
        ).start()

    def tratar_despertar_sistema(self) -> None:
        """Recarrega PortAudio e recria o CGEventTap do atalho quando o MacBook acorda do repouso."""
        def _recuperar_pos_wake() -> None:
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
                print(f"[DAEMON] Aviso ao recuperar após despertar do macOS: {erro}")

        threading.Thread(
            target=_recuperar_pos_wake,
            name="RecuperacaoWakeMacThread",
            daemon=True,
        ).start()

    def _definir_status(self, status: str, detalhe: Optional[str] = None) -> None:
        """Notifica todos os observadores e o callback principal sobre mudança de status."""
        self._estado_atual = status
        self._detalhe_atual = detalhe or ""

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
        """Persiste as fatias já gravadas no banco SQLite enquanto a fala continua."""
        if not id_sessao or not arquivos_fatias:
            return
        try:
            gerenciador_historico.atualizar_fatias_sessao(
                id_sessao, [str(p) for p in arquivos_fatias]
            )
        except Exception:
            pass

    def _executar_inicio(self, modo_historico: str = "hibrido") -> None:
        configuracoes = obter_configuracoes()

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

        gravador.ao_salvar_fatia = self._ao_salvar_fatia_em_disco
        iniciou_ok, mensagem = gravador.iniciar(id_sessao=id_registro)
        if not iniciou_ok:
            self._esta_gravando = False
            self._modo_atual = "ocioso"
            gerenciador_historico.marcar_erro(id_registro, 0, mensagem)
            self._definir_status("error", mensagem)
            self._emitir_toast("Erro ao iniciar gravação", mensagem[:70], tipo="erro", duracao_segundos=4.0)
            self._registrar_falha_operacional(mensagem)
            return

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
                while True:
                    try:
                        tarefa = self._fila_transcricoes.get(timeout=0.5)
                    except queue.Empty:
                        with self._trava_fila:
                            if self._fila_transcricoes.empty() and self._itens_em_processamento <= 0:
                                self._thread_trabalhador_fila = None
                                break
                        continue

                    try:
                        (
                            id_item,
                            caminho_item,
                            duracao_item,
                            fatias_item,
                            info_app_item,
                        ) = tarefa
                        asyncio.run(
                            self._processar_fluxo_completo(
                                id_item,
                                caminho_item,
                                duracao_item,
                                arquivos_fatias=fatias_item,
                                info_app_origem=info_app_item,
                            )
                        )
                    except Exception as erro:
                        print(f"[DAEMON] Erro ao processar item da fila de transcrição: {erro}")
                    finally:
                        with self._trava_fila:
                            self._itens_em_processamento = max(0, self._itens_em_processamento - 1)
                            restantes = self._itens_em_processamento
                        self._fila_transcricoes.task_done()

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
                            if self._estado_atual == "processing":
                                self._definir_status("idle", "Concluído")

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
        info_app_snapshot = dict(self._info_app_ativo or {})
        self._id_registro_atual = None
        self._caminho_audio_atual = None

        if not id_registro or not caminho_audio:
            if not self.esta_processando:
                self._definir_status("idle", "Pronto")
            return

        info_gravacao = gravador.parar(caminho_destino=caminho_audio, limpar_fatias=False)
        duracao_ms = int(info_gravacao.get("duration_ms", 0) or 0)
        fatias_sessao = [
            str(item) for item in (info_gravacao.get("chunks_paths") or []) if item
        ]

        if not info_gravacao.get("ok"):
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

        if duracao_ms < 200 or info_gravacao.get("is_silent"):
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

        with self._trava_fila:
            self._itens_em_processamento += 1
            total_fila = self._itens_em_processamento

        self._fila_transcricoes.put(
            (
                id_registro,
                caminho_final_audio,
                duracao_ms,
                fatias_sessao,
                info_app_snapshot,
            )
        )
        self._garantir_trabalhador_fila()

        detalhe_fila = (
            f"Transcrevendo ({total_fila} na fila)..."
            if total_fila > 1
            else "Transcrevendo..."
        )
        self._definir_status("processing", detalhe_fila)
        self._emitir_toast(
            "Transcrevendo áudio..." if total_fila == 1 else f"Na fila ({total_fila} áudios)",
            "Pode apertar Option para gravar outro",
            tipo="transcrevendo",
            persistente=True,
            chave_grupo="transcrevendo",
        )

    async def _processar_fluxo_completo(
        self,
        id_registro: str,
        caminho_audio: Path,
        duracao_ms: int,
        arquivos_fatias: Optional[list[str]] = None,
        info_app_origem: Optional[dict] = None,
    ) -> None:
        configuracoes = obter_configuracoes()
        lista_fatias = [str(f) for f in (arquivos_fatias or []) if f]
        info_app_sessao = info_app_origem if info_app_origem is not None else self._info_app_ativo
        def _ao_progredir_transcricao(parte: int, total: int, provedor_nome: str) -> None:
            rotulo = _rotular_provedor(provedor_nome) if provedor_nome != "iniciando" else ""
            if total > 1:
                subtitulo = f"Parte {parte}/{total}" + (f" · {rotulo}" if rotulo else "")
            else:
                subtitulo = f"Motor: {rotulo}" if rotulo else "Processando áudio..."
            self._emitir_toast(
                "Transcrevendo áudio...",
                subtitulo,
                tipo="transcrevendo",
                persistente=True,
                chave_grupo="transcrevendo",
            )

        try:
            fatias_validas = [
                Path(f) for f in lista_fatias if Path(f).exists() and Path(f).stat().st_size > 0
            ]
            if fatias_validas:
                try:
                    resultado_stt = await transcritor.transcrever_fatias(
                        fatias_validas,
                        idioma=configuracoes.idioma,
                        ao_progredir=_ao_progredir_transcricao,
                    )
                except TypeError:
                    resultado_stt = await transcritor.transcrever_fatias(
                        fatias_validas,
                        idioma=configuracoes.idioma,
                    )
            else:
                try:
                    resultado_stt = await transcritor.transcrever(
                        caminho_audio,
                        idioma=configuracoes.idioma,
                        ao_progredir=_ao_progredir_transcricao,
                    )
                except TypeError:
                    resultado_stt = await transcritor.transcrever(
                        caminho_audio,
                        idioma=configuracoes.idioma,
                    )
            if not resultado_stt.get("ok") or not resultado_stt.get("text"):
                mensagem_erro = (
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

            deve_traduzir = configuracoes.traduzir_para_ingles
            nome_app_ativo = (info_app_sessao.get("name") or "").lower()
            if not deve_traduzir and configuracoes.apps_traducao_automatica:
                for app_auto in configuracoes.apps_traducao_automatica:
                    if app_auto.lower() in nome_app_ativo:
                        deve_traduzir = True
                        break

            resultado_reescrita = await reescritor.reescrever(
                texto_bruto=texto_bruto,
                tom=configuracoes.tom,
                correcao_gramatical=configuracoes.correcao_gramatical,
                traduzir_para_ingles=deve_traduzir,
            )
            texto_final = resultado_reescrita.get("text", texto_bruto).strip()
            gramatica_aplicada = bool(resultado_reescrita.get("grammar_fixed", False))
            self._ultimo_texto_transcrito = texto_final

            inserido = False
            possui_foco_estrito, _nome_app, _elemento_focado = encontrar_editavel_focado()
            foco_confirmado = bool(possui_foco_estrito)

            if possui_foco_estrito:
                inserido = inseridor.inserir_texto(
                    texto_final, metodo=configuracoes.metodo_insercao
                )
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
                        time.sleep(0.08)
                inserido = inseridor.inserir_texto(
                    texto_final, metodo=configuracoes.metodo_insercao
                )
            else:
                inserido = inseridor.inserir_texto(
                    texto_final, metodo=configuracoes.metodo_insercao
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
                    f"Motor: {_rotular_provedor(provedor_usado)}",
                    tipo="sucesso",
                    duracao_segundos=3.0,
                    chave_grupo=f"concluido_{id_registro}",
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
                if not self._esta_gravando and self._itens_em_processamento <= 1:
                    self._definir_status("idle", "Copiado — clique no campo e dê Cmd+V")
                self._emitir_toast(
                    "Copiado para Cmd+V",
                    "Nenhum campo focado — bolha ativa por 40s",
                    tipo="aviso",
                    duracao_segundos=3.8,
                    chave_grupo=f"concluido_{id_registro}",
                )

            self._notificar_conclusao_transcricao(
                texto_final, bool(foco_confirmado and inserido)
            )

        except Exception as erro:
            gerenciador_historico.marcar_erro(
                id_registro,
                duracao_ms,
                f"Erro inesperado no fluxo de transcrição: {erro}",
                caminho_audio=str(caminho_audio),
                arquivos_fatias=lista_fatias or None,
            )
            if not self._esta_gravando and self._itens_em_processamento <= 1:
                self._definir_status("error", str(erro))
            self._emitir_toast("Erro inesperado", str(erro)[:70], tipo="erro", duracao_segundos=4.0)
            self._registrar_falha_operacional(str(erro))

    def cancelar_gravacao(self) -> bool:
        """Cancela a gravação atual preservando o áudio em OGG e marcando como cancelado no histórico."""
        with self._trava:
            self._tecla_atalho_pressionada = False
            self._ignorar_proxima_soltura = False

            if self._esta_gravando or gravador.esta_gravando:
                self._esta_gravando = False
                self._modo_atual = "ocioso"

                diretorio_audios = _obter_diretorio_audios()
                diretorio_audios.mkdir(parents=True, exist_ok=True)
                caminho_destino = self._caminho_audio_atual or (
                    diretorio_audios / f"{self._id_registro_atual or 'cancelado'}.ogg"
                )
                resultado = gravador.cancelar(caminho_destino=caminho_destino)

                audio_salvo = resultado.get("path") if resultado.get("ok") else None
                duracao_ms = int(resultado.get("duration_ms", 0) or 0)

                if self._id_registro_atual:
                    gerenciador_historico.marcar_cancelado(
                        self._id_registro_atual,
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
                try:
                    self._escutador.stop()
                except Exception:
                    pass
                self._escutador = None

            try:
                novo_escutador = keyboard.Listener(
                    on_press=self.ao_pressionar,
                    on_release=self.ao_soltar,
                )
                novo_escutador.daemon = True
                novo_escutador.start()
                self._escutador = novo_escutador
                return bool(novo_escutador.is_alive())
            except Exception:
                self._escutador = None
                return False

    def forcar_recriacao_escutador(self) -> bool:
        """Encerra o listener atual (mesmo se vivo com CGEventTap travado) e cria uma nova instância."""
        with self._trava_escuta:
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
