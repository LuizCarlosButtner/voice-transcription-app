import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Silencia warnings de sintaxe shell (zshrc/zshenv) emitidos pelo python-dotenv
logging.getLogger("dotenv.main").setLevel(logging.ERROR)
logging.getLogger("dotenv").setLevel(logging.ERROR)

_PADRAO_VAR_SHELL = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$"
)
_trava_cache_arquivos_env = threading.Lock()
_cache_arquivos_env: dict[str, tuple[int, int, dict[str, str]]] = {}


def _ler_variaveis_arquivo_seguro(caminho: Path) -> dict[str, str]:
    """
    Lê variáveis de arquivos `.env` ou perfis shell (`.zshenv`/`.zshrc`) com cache por
    `(mtime_ns, tamanho)`, sem emitir warnings de sintaxe shell no stderr.
    """
    try:
        estat = caminho.stat()
        assinatura = (int(estat.st_mtime_ns), int(estat.st_size))
    except OSError:
        return {}

    chave_cache = str(caminho)
    with _trava_cache_arquivos_env:
        entrada = _cache_arquivos_env.get(chave_cache)
        if entrada and entrada[0] == assinatura[0] and entrada[1] == assinatura[1]:
            return entrada[2]

    resultado: dict[str, str] = {}
    eh_perfil_shell = caminho.name in (".zshenv", ".zshrc", ".zprofile", ".bash_profile", ".bashrc")
    try:
        if eh_perfil_shell:
            texto = caminho.read_text(encoding="utf-8", errors="ignore")
            for linha in texto.splitlines():
                linha_limpa = linha.strip()
                if not linha_limpa or linha_limpa.startswith("#"):
                    continue
                corresp = _PADRAO_VAR_SHELL.match(linha_limpa)
                if not corresp:
                    continue
                nome_var = corresp.group(1).strip()
                valor_bruto = corresp.group(2).strip()
                # Remove comentário inline fora de aspas e depois aspas externas simples/duplas
                if valor_bruto and valor_bruto[0] in ("'", '"'):
                    aspas = valor_bruto[0]
                    fim_aspas = valor_bruto.find(aspas, 1)
                    if fim_aspas < 0:
                        continue
                    valor_final = valor_bruto[1:fim_aspas]
                else:
                    if " #" in valor_bruto:
                        valor_bruto = valor_bruto.split(" #", 1)[0].strip()
                    valor_final = valor_bruto
                if valor_final:
                    resultado[nome_var] = valor_final
        else:
            brutos = dotenv_values(caminho)
            for k, v in brutos.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    resultado[k.strip()] = v.strip()
    except Exception:
        return {}

    with _trava_cache_arquivos_env:
        _cache_arquivos_env[chave_cache] = (assinatura[0], assinatura[1], resultado)
    return resultado

# Diretórios e arquivos base de armazenamento local
DIRETORIO_BASE_APP = Path.home() / ".voice-transcription"
DIRETORIO_AUDIOS = DIRETORIO_BASE_APP / "audio"
DIRETORIO_MODELOS = DIRETORIO_BASE_APP / "models"
ARQUIVO_CONFIGURACOES = DIRETORIO_BASE_APP / "settings.json"
ARQUIVO_BANCO_HISTORICO = DIRETORIO_BASE_APP / "history.db"
ARQUIVO_COFRE_CHAVES = DIRETORIO_BASE_APP / "cofre_chaves.json"
ARQUIVO_ESTADO_CHAVES_GROQ = DIRETORIO_BASE_APP / "estado_chaves_groq.json"

MODOS_ACIONAMENTO_VALIDOS = ("hibrido", "segurar", "alternar")
MODOS_BOLHA_RECUPERACAO_VALIDOS = ("sempre", "somente_falha", "desativada")
ACOES_CLIQUE_BOLHA_VALIDAS = ("copiar", "colar_com_atraso")
FORMATOS_RECUPERACAO_VALIDOS = ("toast", "bolha", "ambos", "desativada")
MODOS_ROTEAMENTO_GROQ_VALIDOS = ("unica", "roteamento_byok")
ESTRATEGIAS_ROTEAMENTO_GROQ_VALIDAS = ("prioridade", "rodizio")
MODOS_TOASTS_FATIAS_VALIDOS = ("individual", "agrupado")
TEMAS_COR_PROGRESSO_TOAST_VALIDOS = ("semaforo", "neutro")
DEGRAUS_MOLHO_PADRAO_MINUTOS = [10, 30, 120, 1200]
ESTILOS_OVERLAY_VALIDOS = (
    "ondas_fluida",
    "barras_wave",
    "sanfona_fft",
    "gemini_barras",
    "capsula_superwhisper",
)
ESTILOS_TOAST_VALIDOS = (
    "escadinha_gaveta",
    "compacto_minimal",
    "unico_classico",
)


def _normalizar_formato_recuperacao(valor: Any) -> str:
    """Normaliza o formato visual da notificação de recuperação pós-fala."""
    if not isinstance(valor, str):
        return "toast"
    texto = valor.strip().lower()
    if texto in FORMATOS_RECUPERACAO_VALIDOS:
        return texto
    return "toast"


def _normalizar_modo_roteamento_groq(valor: Any) -> str:
    """Normaliza o modo de seleção de chaves da API Groq (conta única ou BYOK)."""
    if not isinstance(valor, str):
        return "roteamento_byok"
    texto = valor.strip().lower()
    mapeamento = {
        "unica": "unica",
        "única": "unica",
        "single": "unica",
        "conta_unica": "unica",
        "roteamento_byok": "roteamento_byok",
        "byok": "roteamento_byok",
        "roteamento": "roteamento_byok",
        "multi": "roteamento_byok",
        "auto": "roteamento_byok",
    }
    return mapeamento.get(texto, "roteamento_byok")


def _normalizar_estrategia_roteamento_groq(valor: Any) -> str:
    """Normaliza a estratégia de escolha entre chaves saudáveis no modo BYOK."""
    if not isinstance(valor, str):
        return "prioridade"
    texto = valor.strip().lower()
    if texto in ESTRATEGIAS_ROTEAMENTO_GROQ_VALIDAS:
        return texto
    if texto in ("round_robin", "round-robin", "balanceado"):
        return "rodizio"
    return "prioridade"


def _normalizar_modo_toasts_fatias(valor: Any) -> str:
    """Normaliza se cada parte/fatia gera seu próprio toast ou atualiza um único card."""
    if not isinstance(valor, str):
        return "individual"
    texto = valor.strip().lower()
    if texto in MODOS_TOASTS_FATIAS_VALIDOS:
        return texto
    return "individual"


def _normalizar_tema_cor_progresso_toast(valor: Any) -> str:
    """Normaliza o esquema de cor da barra de progresso no background dos toasts."""
    if not isinstance(valor, str):
        return "semaforo"
    texto = valor.strip().lower()
    if texto in TEMAS_COR_PROGRESSO_TOAST_VALIDOS:
        return texto
    return "semaforo"


def _normalizar_degraus_molho(valor: Any) -> list[int]:
    """Garante lista ordenada crescente de degraus de molho em minutos (padrão: 10m, 30m, 2h, 20h)."""
    if isinstance(valor, str):
        partes = [p.strip() for p in valor.replace(";", ",").split(",") if p.strip()]
        valor = partes
    if not isinstance(valor, (list, tuple)):
        return list(DEGRAUS_MOLHO_PADRAO_MINUTOS)
    convertidos: list[int] = []
    for item in valor:
        try:
            minutos = int(item)
            if minutos >= 1:
                convertidos.append(min(minutos, 10080))
        except (TypeError, ValueError):
            continue
    if not convertidos:
        return list(DEGRAUS_MOLHO_PADRAO_MINUTOS)
    return sorted(set(convertidos))[:8]


def _normalizar_host_loopback(valor: Any) -> str:
    """Garante que o servidor HTTP escute estritamente em interface loopback local."""
    if not isinstance(valor, str):
        return "127.0.0.1"
    limpo = valor.strip().lower()
    if limpo in ("127.0.0.1", "localhost", "::1"):
        return limpo
    return "127.0.0.1"


def _normalizar_estilo_overlay(valor: Any) -> str:
    """Normaliza o estilo visual do overlay flutuante para um valor canônico em PT-BR."""
    if not isinstance(valor, str):
        return "ondas_fluida"
    texto = valor.strip().lower()
    if texto in ESTILOS_OVERLAY_VALIDOS:
        return texto
    return "ondas_fluida"


def _normalizar_estilo_toast(valor: Any) -> str:
    """Normaliza o estilo de empilhamento e apresentação dos toasts nativos."""
    if not isinstance(valor, str):
        return "escadinha_gaveta"
    texto = valor.strip().lower()
    if texto in ESTILOS_TOAST_VALIDOS:
        return texto
    return "escadinha_gaveta"


def _normalizar_modo_bolha_recuperacao(valor: Any) -> str:
    """Normaliza o modo de exibição da bolha pós-transcrição para valores canônicos em PT-BR."""
    if not isinstance(valor, str):
        return "sempre"
    texto = valor.strip().lower()
    if texto in MODOS_BOLHA_RECUPERACAO_VALIDOS:
        return texto
    return "sempre"


def _normalizar_acao_clique_bolha(valor: Any) -> str:
    """Normaliza a ação executada ao clicar na bolha pós-transcrição."""
    if not isinstance(valor, str):
        return "copiar"
    texto = valor.strip().lower()
    if texto in ACOES_CLIQUE_BOLHA_VALIDAS:
        return texto
    return "copiar"


def _normalizar_modo_acionamento(valor: Any) -> str:
    """Normaliza valores legados ou da API para os modos canônicos em português."""
    if not isinstance(valor, str):
        return "hibrido"
    texto = valor.strip().lower()
    mapeamento = {
        "hibrido": "hibrido",
        "híbrido": "hibrido",
        "hybrid": "hibrido",
        "hybrid_tap_hold": "hibrido",
        "segurar": "segurar",
        "push_and_hold": "segurar",
        "push-and-hold": "segurar",
        "hold": "segurar",
        "alternar": "alternar",
        "alternado": "alternar",
        "toggle": "alternar",
    }
    return mapeamento.get(texto, "hibrido")


class Configuracoes(BaseModel):
    """Modelo central de configurações com suporte bidirecional a chaves PT-BR e JSON legado."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    # Atalho e modo de acionamento
    atalho: str = Field(default="Alt", alias="hotkey")
    modo_acionamento: str = Field(default="hibrido")
    modo_alternar: bool = Field(default=False, alias="toggle_mode")
    limiar_toque_segundos: float = Field(default=0.35, alias="tap_threshold_seconds")

    # Transcrição e idioma
    idioma: str = Field(default="pt", alias="language")
    provedor: str = Field(default="groq", alias="provider")
    provedor_contingencia: str = Field(default="apple_speech", alias="fallback_provider")
    cadeia_provedores_contingencia: list[str] = Field(
        default=["apple_speech", "whisper_local", "sensevoice"],
        alias="fallback_chain",
    )
    tentativas_por_provedor: int = Field(default=3, alias="provider_max_retries")
    modelo_whisper_local: str = Field(default="auto", alias="local_whisper_model")
    modelo_stt_groq: str = Field(default="whisper-large-v3-turbo", alias="groq_stt_model")
    modelo_llm_groq: str = Field(default="qwen/qwen3.8-27b", alias="groq_llm_model")

    # Roteamento Multi-Chaves Groq (BYOK), Circuit Breaker ("molho") e alertas diários
    modo_roteamento_groq: str = Field(
        default="roteamento_byok", alias="groq_routing_mode"
    )
    estrategia_roteamento_groq: str = Field(
        default="prioridade", alias="groq_routing_strategy"
    )
    erros_para_molho_groq: int = Field(
        default=2, alias="groq_errors_before_cooldown"
    )
    molho_imediato_em_429: bool = Field(
        default=True, alias="groq_immediate_cooldown_on_429"
    )
    degraus_molho_minutos: list[int] = Field(
        default_factory=lambda: list(DEGRAUS_MOLHO_PADRAO_MINUTOS),
        alias="groq_cooldown_steps_minutes",
    )
    dias_alerta_chave_falha: int = Field(
        default=1, alias="groq_key_alert_after_days"
    )
    alertas_chave_por_dia: int = Field(
        default=2, alias="groq_key_alerts_per_day"
    )
    local_apenas_emergencia: bool = Field(
        default=True, alias="local_emergency_only"
    )

    # Estilo de saída e tons de voz
    tom: str = Field(default="verbatim", alias="tone")
    tons_disponiveis: list[str] = Field(
        default=["verbatim", "colloquial", "semiformal", "formal"],
        alias="available_tones",
    )
    correcao_gramatical: bool = Field(default=True, alias="grammar_correction")

    # Tradução instantânea PT -> EN
    traduzir_para_ingles: bool = Field(default=False, alias="translate_to_english")
    apps_traducao_automatica: list[str] = Field(default=[], alias="translate_auto_apps")

    # Inserção de texto e busca de campo editável
    adicionar_no_cursor: bool = Field(default=True, alias="append_at_cursor")
    metodo_insercao: str = Field(default="clipboard_paste", alias="insertion_method")
    cacar_input_automatico: bool = Field(default=True, alias="auto_hunt_input")
    clicar_para_focar_input: bool = Field(default=True, alias="click_to_focus_input")
    profundidade_busca_ax: int = Field(default=28, alias="ax_search_depth")
    alerta_modal_sem_foco: bool = Field(default=False, alias="no_focus_modal_alert")

    # Backup em fatias contínuas, streaming progressivo e proteção anti-perda
    backup_fatias_ativo: bool = Field(default=True, alias="chunk_backup_enabled")
    inicio_fatias_segundos: int = Field(default=60, alias="chunk_start_seconds")
    duracao_fatia_segundos: int = Field(default=30, alias="chunk_seconds")
    sobreposicao_fatia_segundos: float = Field(default=1.0, alias="chunk_overlap_seconds")
    corte_inteligente_pausa_ativo: bool = Field(
        default=True, alias="smart_pause_split_enabled"
    )
    janela_busca_pausa_segundos: float = Field(
        default=6.0, alias="smart_pause_search_window_seconds", ge=0.0, le=12.0
    )
    parada_silencio_segundos: int = Field(default=120, alias="silence_auto_stop_seconds")
    transcricao_progressiva_ativa: bool = Field(
        default=True, alias="progressive_transcription_enabled"
    )
    insercao_progressiva_ativa: bool = Field(
        default=True, alias="progressive_insertion_enabled"
    )
    reescrever_no_streaming: bool = Field(
        default=True, alias="progressive_rewrite_enabled"
    )

    # Notificação de recuperação pós-fala (Toast com barra % ou Bolha) e toasts nativos
    formato_notificacao_recuperacao: str = Field(
        default="toast", alias="recovery_notification_format"
    )
    modo_bolha_recuperacao: str = Field(default="sempre", alias="recovery_bubble_mode")
    acao_clique_bolha: str = Field(default="copiar", alias="recovery_bubble_click_action")
    duracao_bolha_recuperacao_segundos: int = Field(
        default=60, alias="recovery_bubble_seconds"
    )
    exibir_toasts_nativos: bool = Field(default=True, alias="native_toasts_enabled")
    estilo_overlay: str = Field(default="ondas_fluida", alias="overlay_style")
    estilo_toast: str = Field(default="escadinha_gaveta", alias="toast_style")
    modo_toasts_fatias: str = Field(default="individual", alias="chunk_toasts_mode")
    barra_progresso_toast_ativa: bool = Field(
        default=True, alias="toast_progress_bar_enabled"
    )
    tema_cor_progresso_toast: str = Field(
        default="semaforo", alias="toast_progress_color_theme"
    )
    max_toasts_visiveis: int = Field(default=5, alias="max_visible_toasts")
    auto_reiniciar_apos_erros: int = Field(
        default=3, alias="auto_restart_error_threshold"
    )

    # Manutenção, sistema e rede
    dias_retencao_audios: int = Field(default=0, alias="audio_retention_days")
    endereco_host: str = Field(default="127.0.0.1", alias="host")
    porta: int = Field(default=8100, alias="port")
    iniciar_no_login: bool = Field(default=True, alias="auto_start_login")

    @model_validator(mode="before")
    @classmethod
    def _sincronizar_modos_entrada(cls, dados: Any) -> Any:
        """Sincroniza `modo_acionamento` e `modo_alternar` ao carregar ou instanciar."""
        if not isinstance(dados, dict):
            return dados

        copia_dados = dict(dados)
        modo_explicito = copia_dados.get("modo_acionamento")

        if modo_explicito is not None:
            modo_normalizado = _normalizar_modo_acionamento(modo_explicito)
            copia_dados["modo_acionamento"] = modo_normalizado
            deve_alternar = modo_normalizado == "alternar"
            copia_dados["modo_alternar"] = deve_alternar
            copia_dados.pop("toggle_mode", None)
        else:
            valor_alternar = copia_dados.get(
                "modo_alternar",
                copia_dados.get("toggle_mode", False),
            )
            if bool(valor_alternar):
                copia_dados["modo_acionamento"] = "alternar"
                copia_dados["modo_alternar"] = True
            else:
                copia_dados["modo_acionamento"] = "hibrido"
                copia_dados["modo_alternar"] = False
            copia_dados.pop("toggle_mode", None)

        if "modo_bolha_recuperacao" in copia_dados:
            copia_dados["modo_bolha_recuperacao"] = _normalizar_modo_bolha_recuperacao(
                copia_dados["modo_bolha_recuperacao"]
            )
        elif "recovery_bubble_mode" in copia_dados:
            copia_dados["recovery_bubble_mode"] = _normalizar_modo_bolha_recuperacao(
                copia_dados["recovery_bubble_mode"]
            )

        if "acao_clique_bolha" in copia_dados:
            copia_dados["acao_clique_bolha"] = _normalizar_acao_clique_bolha(
                copia_dados["acao_clique_bolha"]
            )
        elif "recovery_bubble_click_action" in copia_dados:
            copia_dados["recovery_bubble_click_action"] = _normalizar_acao_clique_bolha(
                copia_dados["recovery_bubble_click_action"]
            )

        if "estilo_overlay" in copia_dados:
            copia_dados["estilo_overlay"] = _normalizar_estilo_overlay(
                copia_dados["estilo_overlay"]
            )
        elif "overlay_style" in copia_dados:
            copia_dados["overlay_style"] = _normalizar_estilo_overlay(
                copia_dados["overlay_style"]
            )

        if "estilo_toast" in copia_dados:
            copia_dados["estilo_toast"] = _normalizar_estilo_toast(
                copia_dados["estilo_toast"]
            )
        elif "toast_style" in copia_dados:
            copia_dados["toast_style"] = _normalizar_estilo_toast(
                copia_dados["toast_style"]
            )

        normalizadores_extras = (
            ("formato_notificacao_recuperacao", "recovery_notification_format", _normalizar_formato_recuperacao),
            ("modo_roteamento_groq", "groq_routing_mode", _normalizar_modo_roteamento_groq),
            ("estrategia_roteamento_groq", "groq_routing_strategy", _normalizar_estrategia_roteamento_groq),
            ("modo_toasts_fatias", "chunk_toasts_mode", _normalizar_modo_toasts_fatias),
            ("tema_cor_progresso_toast", "toast_progress_color_theme", _normalizar_tema_cor_progresso_toast),
            ("degraus_molho_minutos", "groq_cooldown_steps_minutes", _normalizar_degraus_molho),
        )
        for chave_pt, chave_alias, func_norm in normalizadores_extras:
            if chave_pt in copia_dados:
                copia_dados[chave_pt] = func_norm(copia_dados[chave_pt])
            elif chave_alias in copia_dados:
                copia_dados[chave_alias] = func_norm(copia_dados[chave_alias])

        for chave_lim, minimo, maximo in (
            ("erros_para_molho_groq", 1, 10),
            ("groq_errors_before_cooldown", 1, 10),
            ("dias_alerta_chave_falha", 1, 30),
            ("groq_key_alert_after_days", 1, 30),
            ("alertas_chave_por_dia", 0, 10),
            ("groq_key_alerts_per_day", 0, 10),
            ("max_toasts_visiveis", 1, 8),
            ("max_visible_toasts", 1, 8),
            ("dias_retencao_audios", 0, 3650),
            ("audio_retention_days", 0, 3650),
            ("porta", 1024, 65535),
            ("port", 1024, 65535),
            ("tentativas_por_provedor", 1, 5),
            ("provider_max_retries", 1, 5),
            ("profundidade_busca_ax", 1, 64),
            ("ax_search_depth", 1, 64),
        ):
            if chave_lim in copia_dados and copia_dados[chave_lim] is not None:
                try:
                    val_int = int(copia_dados[chave_lim])
                    copia_dados[chave_lim] = max(minimo, min(maximo, val_int))
                except (TypeError, ValueError):
                    copia_dados.pop(chave_lim, None)

        if "endereco_host" in copia_dados:
            copia_dados["endereco_host"] = _normalizar_host_loopback(copia_dados["endereco_host"])
        elif "host" in copia_dados:
            copia_dados["host"] = _normalizar_host_loopback(copia_dados["host"])

        return copia_dados

    def __setattr__(self, nome_atributo: str, valor: Any) -> None:
        if nome_atributo == "modo_acionamento" and "modo_acionamento" in self.__dict__:
            modo_normalizado = _normalizar_modo_acionamento(valor)
            super().__setattr__("modo_acionamento", modo_normalizado)
            super().__setattr__("modo_alternar", modo_normalizado == "alternar")
            return
        if nome_atributo == "modo_alternar" and "modo_alternar" in self.__dict__:
            booleano = bool(valor)
            super().__setattr__("modo_alternar", booleano)
            modo_corrente = getattr(self, "modo_acionamento", "hibrido")
            if booleano and modo_corrente != "alternar":
                super().__setattr__("modo_acionamento", "alternar")
            elif not booleano and modo_corrente == "alternar":
                super().__setattr__("modo_acionamento", "hibrido")
            return
        super().__setattr__(nome_atributo, valor)

    def para_dicionario_api(self) -> dict:
        """Retorna dicionário com todas as chaves JSON esperadas pela API e pelo painel web."""
        return {
            "hotkey": self.atalho,
            "modo_acionamento": self.modo_acionamento,
            "toggle_mode": self.modo_alternar,
            "tap_threshold_seconds": self.limiar_toque_segundos,
            "language": self.idioma,
            "provider": self.provedor,
            "active_provider": self.provedor,
            "fallback_provider": self.provedor_contingencia,
            "fallback_chain": list(self.cadeia_provedores_contingencia),
            "provider_max_retries": self.tentativas_por_provedor,
            "local_whisper_model": self.modelo_whisper_local,
            "groq_stt_model": self.modelo_stt_groq,
            "groq_llm_model": self.modelo_llm_groq,
            "groq_routing_mode": self.modo_roteamento_groq,
            "groq_routing_strategy": self.estrategia_roteamento_groq,
            "groq_errors_before_cooldown": self.erros_para_molho_groq,
            "groq_immediate_cooldown_on_429": self.molho_imediato_em_429,
            "groq_cooldown_steps_minutes": list(self.degraus_molho_minutos),
            "groq_key_alert_after_days": self.dias_alerta_chave_falha,
            "groq_key_alerts_per_day": self.alertas_chave_por_dia,
            "local_emergency_only": self.local_apenas_emergencia,
            "tone": self.tom,
            "available_tones": list(self.tons_disponiveis),
            "grammar_correction": self.correcao_gramatical,
            "translate_to_english": self.traduzir_para_ingles,
            "translate_auto_apps": list(self.apps_traducao_automatica),
            "append_at_cursor": self.adicionar_no_cursor,
            "insertion_method": self.metodo_insercao,
            "auto_hunt_input": self.cacar_input_automatico,
            "click_to_focus_input": self.clicar_para_focar_input,
            "ax_search_depth": self.profundidade_busca_ax,
            "no_focus_modal_alert": self.alerta_modal_sem_foco,
            "chunk_backup_enabled": self.backup_fatias_ativo,
            "chunk_start_seconds": self.inicio_fatias_segundos,
            "chunk_seconds": self.duracao_fatia_segundos,
            "chunk_overlap_seconds": self.sobreposicao_fatia_segundos,
            "smart_pause_split_enabled": self.corte_inteligente_pausa_ativo,
            "smart_pause_search_window_seconds": self.janela_busca_pausa_segundos,
            "silence_auto_stop_seconds": self.parada_silencio_segundos,
            "progressive_transcription_enabled": self.transcricao_progressiva_ativa,
            "progressive_insertion_enabled": self.insercao_progressiva_ativa,
            "progressive_rewrite_enabled": self.reescrever_no_streaming,
            "recovery_notification_format": self.formato_notificacao_recuperacao,
            "recovery_bubble_mode": self.modo_bolha_recuperacao,
            "recovery_bubble_click_action": self.acao_clique_bolha,
            "recovery_bubble_seconds": self.duracao_bolha_recuperacao_segundos,
            "native_toasts_enabled": self.exibir_toasts_nativos,
            "overlay_style": self.estilo_overlay,
            "toast_style": self.estilo_toast,
            "chunk_toasts_mode": self.modo_toasts_fatias,
            "toast_progress_bar_enabled": self.barra_progresso_toast_ativa,
            "toast_progress_color_theme": self.tema_cor_progresso_toast,
            "max_visible_toasts": self.max_toasts_visiveis,
            "auto_restart_error_threshold": self.auto_reiniciar_apos_erros,
            "audio_retention_days": self.dias_retencao_audios,
            "host": self.endereco_host,
            "port": self.porta,
            "auto_start_login": self.iniciar_no_login,
        }


def resolver_chave_api(nome_chave: str) -> Optional[str]:
    """
    Resolve chaves de API em ordem segura de precedência:
    1. Variáveis de ambiente ativas do processo (`os.environ`)
    2. Arquivo `.env` local na raiz do projeto
    3. Arquivo central `~/.dsh/.env`
    4. Arquivos de perfil do shell (`~/.zshenv` e `~/.zshrc`)
    """
    valor = os.environ.get(nome_chave)
    if valor and valor.strip():
        return valor.strip()

    env_projeto = Path(__file__).resolve().parent.parent / ".env"
    if env_projeto.exists():
        carregado = _ler_variaveis_arquivo_seguro(env_projeto)
        valor = carregado.get(nome_chave)
        if valor and valor.strip():
            return valor.strip()

    env_central = Path.home() / ".dsh" / ".env"
    if env_central.exists():
        carregado = _ler_variaveis_arquivo_seguro(env_central)
        valor = carregado.get(nome_chave)
        if valor and valor.strip():
            return valor.strip()

    for arquivo_rc in (Path.home() / ".zshenv", Path.home() / ".zshrc"):
        if arquivo_rc.exists():
            carregado = _ler_variaveis_arquivo_seguro(arquivo_rc)
            valor = carregado.get(nome_chave)
            if valor and valor.strip():
                return valor.strip()

    return None


class GerenciadorConfiguracoes:
    """Gerencia leitura, cache em memória, observadores e persistência segura de `settings.json`."""

    def __init__(self) -> None:
        self._configuracoes: Optional[Configuracoes] = None
        self._caminho_carregado: Optional[Path] = None
        self._observadores: list[Any] = []

    def registrar_observador(self, observador) -> None:
        """Registra callback chamado sempre que configurações forem salvas/atualizadas."""
        if observador is not None and observador not in self._observadores:
            self._observadores.append(observador)

    def _notificar_observadores(self, configuracoes: Configuracoes) -> None:
        for observador in list(self._observadores):
            try:
                observador(configuracoes)
            except Exception:
                pass

    def _carregar_configuracoes(self) -> Configuracoes:
        caminho_atual = ARQUIVO_CONFIGURACOES
        if caminho_atual.exists():
            try:
                with open(caminho_atual, "r", encoding="utf-8") as arquivo:
                    dados = json.load(arquivo)
                configuracoes = Configuracoes(**dados)
                self._configuracoes = configuracoes
                self._caminho_carregado = caminho_atual
                return configuracoes
            except Exception:
                pass

        padrao = Configuracoes()
        self.salvar_configuracoes(padrao)
        return padrao

    def obter_configuracoes(self) -> Configuracoes:
        if self._configuracoes is None or self._caminho_carregado != ARQUIVO_CONFIGURACOES:
            return self._carregar_configuracoes()
        return self._configuracoes

    def salvar_configuracoes(self, novas_configuracoes: Configuracoes) -> None:
        caminho_atual = ARQUIVO_CONFIGURACOES
        caminho_atual.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(caminho_atual.parent, 0o700)
        except Exception:
            pass
        self._configuracoes = novas_configuracoes
        self._caminho_carregado = caminho_atual
        conteudo = novas_configuracoes.model_dump_json(indent=2, by_alias=True)
        with open(caminho_atual, "w", encoding="utf-8") as arquivo:
            arquivo.write(conteudo)
        try:
            if not caminho_atual.is_symlink():
                os.chmod(caminho_atual, 0o600)
        except Exception:
            pass
        self._notificar_observadores(novas_configuracoes)

    def atualizar(self, atualizacoes: dict) -> Configuracoes:
        atuais = self.obter_configuracoes().model_dump()

        mapa_aliases: dict[str, str] = {}
        for nome_campo, info_campo in Configuracoes.model_fields.items():
            if info_campo.alias:
                mapa_aliases[info_campo.alias] = nome_campo

        entradas_normalizadas: dict[str, Any] = {}
        for chave, valor in (atualizacoes or {}).items():
            if valor is None:
                continue
            chave_canonica = mapa_aliases.get(chave, chave)
            entradas_normalizadas[chave_canonica] = valor

        modo_acionamento_informado = "modo_acionamento" in entradas_normalizadas
        modo_alternar_informado = "modo_alternar" in entradas_normalizadas

        atuais.update(entradas_normalizadas)

        if modo_acionamento_informado:
            modo_norm = _normalizar_modo_acionamento(entradas_normalizadas["modo_acionamento"])
            atuais["modo_acionamento"] = modo_norm
            atuais["modo_alternar"] = modo_norm == "alternar"
        elif modo_alternar_informado:
            deve_alternar = bool(entradas_normalizadas["modo_alternar"])
            atuais["modo_alternar"] = deve_alternar
            if deve_alternar:
                atuais["modo_acionamento"] = "alternar"
            elif atuais.get("modo_acionamento") == "alternar":
                atuais["modo_acionamento"] = "hibrido"

        atualizadas = Configuracoes(**atuais)
        self.salvar_configuracoes(atualizadas)
        return atualizadas


gerenciador_configuracoes = GerenciadorConfiguracoes()


def obter_configuracoes() -> Configuracoes:
    """Retorna a instância ativa de configurações."""
    return gerenciador_configuracoes.obter_configuracoes()


def atualizar_configuracoes(atualizacoes: dict) -> Configuracoes:
    """Atualiza e persiste configurações aceitando chaves em PT-BR ou aliases JSON."""
    return gerenciador_configuracoes.atualizar(atualizacoes)


def registrar_observador_configuracoes(observador) -> None:
    """Registra observador no gerenciador ativo para sincronização em tempo real."""
    gerenciador_configuracoes.registrar_observador(observador)


def obter_chave_groq() -> Optional[str]:
    """Obtém a chave `GROQ_API_KEY` nos ambientes configurados do usuário."""
    return resolver_chave_api("GROQ_API_KEY")


def _coletar_pares_ambiente_por_prefixo(
    origem: dict[str, Any], prefixo: str
) -> list[tuple[str, str]]:
    """Extrai chaves nomeadas `PREFIXO`, `PREFIXO_1..N` e `PREFIXOS` (lista separada)."""
    encontradas: list[tuple[str, str]] = []
    chave_lista = f"{prefixo}S"

    valor_principal = origem.get(prefixo)
    if isinstance(valor_principal, str) and valor_principal.strip():
        encontradas.append((prefixo, valor_principal.strip()))

    # Variáveis numeradas ou nomeadas (ex.: GROQ_API_KEY_2, GROQ_API_KEY_BACKUP)
    extras_ordenadas = sorted(
        k
        for k in origem.keys()
        if isinstance(k, str)
        and k != prefixo
        and k != chave_lista
        and k.startswith(f"{prefixo}_")
    )
    for nome_var in extras_ordenadas:
        valor = origem.get(nome_var)
        if isinstance(valor, str) and valor.strip():
            encontradas.append((nome_var, valor.strip()))

    # Lista única separada por vírgula, ponto e vírgula ou quebra de linha
    valor_lista = origem.get(chave_lista)
    if isinstance(valor_lista, str) and valor_lista.strip():
        itens = [
            trecho.strip()
            for trecho in valor_lista.replace(";", ",").replace("\n", ",").split(",")
            if trecho.strip()
        ]
        for idx, item in enumerate(itens, start=1):
            encontradas.append((f"{chave_lista}#{idx}", item))

    return encontradas


def resolver_multiplas_chaves_api(prefixo: str = "GROQ_API_KEY") -> list[tuple[str, str]]:
    """
    Descobre múltiplas chaves de API em ordem segura de precedência sem duplicatas:
    1. Variáveis de ambiente do processo (`os.environ`)
    2. Arquivo `.env` local na raiz do projeto
    3. Arquivo central `~/.dsh/.env`
    4. Arquivos de perfil do shell (`~/.zshenv` e `~/.zshrc`)
    """
    fontes: list[dict[str, Any]] = [dict(os.environ)]

    env_projeto = Path(__file__).resolve().parent.parent / ".env"
    if env_projeto.exists():
        try:
            fontes.append(_ler_variaveis_arquivo_seguro(env_projeto))
        except Exception:
            pass

    for arquivo_extra in (
        Path.home() / ".dsh" / ".env",
        Path.home() / ".zshenv",
        Path.home() / ".zshrc",
    ):
        if arquivo_extra.exists():
            try:
                fontes.append(_ler_variaveis_arquivo_seguro(arquivo_extra))
            except Exception:
                pass

    resultado: list[tuple[str, str]] = []
    chaves_vistas: set[str] = set()

    for fonte in fontes:
        for rotulo, valor in _coletar_pares_ambiente_por_prefixo(fonte, prefixo):
            # Ignora placeholders de exemplo
            if valor.lower().startswith("sua_chave_"):
                continue
            if valor not in chaves_vistas:
                chaves_vistas.add(valor)
                resultado.append((rotulo, valor))

    return resultado
