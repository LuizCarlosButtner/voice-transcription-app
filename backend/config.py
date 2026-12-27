import json
import os
from pathlib import Path
from typing import Any, Optional

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Diretórios e arquivos base de armazenamento local
DIRETORIO_BASE_APP = Path.home() / ".voice-transcription"
DIRETORIO_AUDIOS = DIRETORIO_BASE_APP / "audio"
DIRETORIO_MODELOS = DIRETORIO_BASE_APP / "models"
ARQUIVO_CONFIGURACOES = DIRETORIO_BASE_APP / "settings.json"
ARQUIVO_BANCO_HISTORICO = DIRETORIO_BASE_APP / "history.db"

MODOS_ACIONAMENTO_VALIDOS = ("hibrido", "segurar", "alternar")
MODOS_BOLHA_RECUPERACAO_VALIDOS = ("sempre", "somente_falha", "desativada")
ACOES_CLIQUE_BOLHA_VALIDAS = ("copiar", "colar_com_atraso")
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

    # Backup em fatias contínuas e proteção anti-perda
    backup_fatias_ativo: bool = Field(default=True, alias="chunk_backup_enabled")
    inicio_fatias_segundos: int = Field(default=30, alias="chunk_start_seconds")
    duracao_fatia_segundos: int = Field(default=30, alias="chunk_seconds")
    sobreposicao_fatia_segundos: float = Field(default=1.0, alias="chunk_overlap_seconds")
    parada_silencio_segundos: int = Field(default=120, alias="silence_auto_stop_seconds")

    # Bolha circular pós-fala (recuperação rápida de 40s) e notificações nativas
    modo_bolha_recuperacao: str = Field(default="sempre", alias="recovery_bubble_mode")
    acao_clique_bolha: str = Field(default="copiar", alias="recovery_bubble_click_action")
    duracao_bolha_recuperacao_segundos: int = Field(
        default=40, alias="recovery_bubble_seconds"
    )
    exibir_toasts_nativos: bool = Field(default=True, alias="native_toasts_enabled")
    estilo_overlay: str = Field(default="ondas_fluida", alias="overlay_style")
    estilo_toast: str = Field(default="escadinha_gaveta", alias="toast_style")
    auto_reiniciar_apos_erros: int = Field(
        default=3, alias="auto_restart_error_threshold"
    )

    # Sistema e rede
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
            "silence_auto_stop_seconds": self.parada_silencio_segundos,
            "recovery_bubble_mode": self.modo_bolha_recuperacao,
            "recovery_bubble_click_action": self.acao_clique_bolha,
            "recovery_bubble_seconds": self.duracao_bolha_recuperacao_segundos,
            "native_toasts_enabled": self.exibir_toasts_nativos,
            "overlay_style": self.estilo_overlay,
            "toast_style": self.estilo_toast,
            "auto_restart_error_threshold": self.auto_reiniciar_apos_erros,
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
        carregado = dotenv_values(env_projeto)
        valor = carregado.get(nome_chave)
        if valor and valor.strip():
            return valor.strip()

    env_central = Path.home() / ".dsh" / ".env"
    if env_central.exists():
        carregado = dotenv_values(env_central)
        valor = carregado.get(nome_chave)
        if valor and valor.strip():
            return valor.strip()

    for arquivo_rc in (Path.home() / ".zshenv", Path.home() / ".zshrc"):
        if arquivo_rc.exists():
            carregado = dotenv_values(arquivo_rc)
            valor = carregado.get(nome_chave)
            if valor and valor.strip():
                return valor.strip()

    return None


class GerenciadorConfiguracoes:
    """Gerencia leitura, cache em memória e persistência atômica de `settings.json`."""

    def __init__(self) -> None:
        self._configuracoes: Optional[Configuracoes] = None
        self._caminho_carregado: Optional[Path] = None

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
        self._configuracoes = novas_configuracoes
        self._caminho_carregado = caminho_atual
        with open(caminho_atual, "w", encoding="utf-8") as arquivo:
            arquivo.write(novas_configuracoes.model_dump_json(indent=2, by_alias=True))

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


def obter_chave_groq() -> Optional[str]:
    """Obtém a chave `GROQ_API_KEY` nos ambientes configurados do usuário."""
    return resolver_chave_api("GROQ_API_KEY")
