"""
Sistema centralizado, rotativo e seguro de logging em Português (PT-BR).

Registra eventos estruturados, diagnósticos, transições de estado, etapas de STT/LLM,
inserção e exceções com traceback em `~/.voice-transcription/logs/aplicativo.log`
(`chmod 0600`, rotação automática em 5 MB x 5 backups) garantindo redação rigorosa
de chaves de API (`gsk_...`) e tokens `Bearer`.
"""

import collections
import logging
import logging.handlers
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

import config as modulo_config

TAMANHO_MAXIMO_ARQUIVO_LOG_BYTES = 5 * 1024 * 1024  # 5 MB por arquivo
QUANTIDADE_BACKUPS_LOG = 5
LIMITE_BUFFER_MEMORIA = 600
NOME_REGISTRADOR_RAIZ = "voz_app"

_PADRAO_LINHA_LOG = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\s*\|\s*"
    r"(?P<nivel>[A-Z]+)\s*\|\s*"
    r"(?P<thread>[^|]+?)\s*\|\s*"
    r"(?P<modulo>[^|]+?)\s*\|\s*"
    r"(?P<mensagem>.*)$"
)
_PADRAO_FALLBACK_GSK = re.compile(r"gsk_[A-Za-z0-9_-]{8,}")
_PADRAO_FALLBACK_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)

_trava_configuracao = threading.RLock()
_trava_buffer = threading.Lock()
_buffer_recente: collections.deque[dict[str, str]] = collections.deque(
    maxlen=LIMITE_BUFFER_MEMORIA
)
_caminho_log_configurado: Optional[Path] = None
_manipulador_arquivo_ativo: Optional[logging.Handler] = None
_manipulador_buffer_ativo: Optional[logging.Handler] = None


def _redigir_texto_seguro(texto: str) -> str:
    """Aplica redação de segredos reutilizando o roteador Groq com fallback defensivo."""
    bruto = str(texto or "")
    try:
        from roteador_chaves_groq import redigir_segredos

        bruto = redigir_segredos(bruto)
    except Exception:
        pass
    bruto = _PADRAO_FALLBACK_BEARER.sub(r"\1••••", bruto)
    bruto = _PADRAO_FALLBACK_GSK.sub("gsk_••••", bruto)
    return bruto


def obter_diretorio_logs() -> Path:
    """Resolve dinamicamente a pasta de logs respeitando redirecionamentos de testes."""
    base = Path(modulo_config.DIRETORIO_BASE_APP)
    return base / "logs"


def obter_caminho_arquivo_log() -> Path:
    """Retorna o caminho completo de `aplicativo.log`."""
    return obter_diretorio_logs() / "aplicativo.log"


def _garantir_permissoes_restritas(caminho_log: Path) -> None:
    """Aplica `0700` no diretório de logs e `0600` no arquivo sem quebrar o app se falhar."""
    try:
        caminho_log.parent.mkdir(parents=True, exist_ok=True)
        if not caminho_log.parent.is_symlink():
            os.chmod(caminho_log.parent, 0o700)
    except Exception:
        pass
    try:
        if caminho_log.exists() and not caminho_log.is_symlink():
            os.chmod(caminho_log, 0o600)
    except Exception:
        pass


class FiltroRedacaoSegredos(logging.Filter):
    """Impede que chaves de API ou tokens `Bearer` sejam gravados nos logs."""

    def filter(self, registro: logging.LogRecord) -> bool:  # noqa: A003 - assinatura nativa logging.Filter
        try:
            mensagem_completa = registro.getMessage()
            registro.msg = _redigir_texto_seguro(mensagem_completa)
            registro.args = ()
            if registro.exc_text:
                registro.exc_text = _redigir_texto_seguro(registro.exc_text)
        except Exception:
            pass
        return True


class ManipuladorArquivoComFlush(logging.handlers.RotatingFileHandler):
    """Handler rotativo com flush imediato para evitar perda de linhas sob launchd."""

    def emit(self, registro: logging.LogRecord) -> None:
        try:
            super().emit(registro)
            self.flush()
            caminho_atual = Path(self.baseFilename)
            if caminho_atual.exists() and not caminho_atual.is_symlink():
                os.chmod(caminho_atual, 0o600)
        except Exception:
            pass


class ManipuladorBufferMemoria(logging.Handler):
    """Armazena as entradas mais recentes em deque circular para consulta rápida."""

    def emit(self, registro: logging.LogRecord) -> None:
        try:
            texto = _redigir_texto_seguro(registro.getMessage())
            if registro.exc_info and not registro.exc_text:
                try:
                    registro.exc_text = _redigir_texto_seguro(
                        self.formatException(registro.exc_info)
                    )
                except Exception:
                    pass
            if registro.exc_text:
                texto = f"{texto}\n{_redigir_texto_seguro(registro.exc_text)}"
            carimbo = self.formatter.formatTime(registro, "%Y-%m-%d %H:%M:%S") if self.formatter else ""
            milis = int(getattr(registro, "msecs", 0))
            timestamp = f"{carimbo}.{milis:03d}" if carimbo else ""
            nome_mod = str(registro.name or "").replace(f"{NOME_REGISTRADOR_RAIZ}.", "") or "app"
            entrada = {
                "timestamp": timestamp,
                "nivel": str(registro.levelname or "INFO"),
                "thread": str(registro.threadName or "")[:36],
                "modulo": nome_mod[:40],
                "mensagem": texto,
            }
            with _trava_buffer:
                _buffer_recente.append(entrada)
        except Exception:
            pass


def _criar_formatador() -> logging.Formatter:
    return logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d | %(levelname)s | %(threadName)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def configurar_logging_aplicacao() -> Path:
    """Inicializa (ou reconfigura se a pasta base mudou em testes) o logging rotativo."""
    global _caminho_log_configurado, _manipulador_arquivo_ativo, _manipulador_buffer_ativo
    caminho_alvo = obter_caminho_arquivo_log()

    with _trava_configuracao:
        registrador_raiz = logging.getLogger(NOME_REGISTRADOR_RAIZ)
        if _caminho_log_configurado == caminho_alvo and _manipulador_arquivo_ativo is not None:
            return caminho_alvo

        _garantir_permissoes_restritas(caminho_alvo)

        # Remove handlers antigos para evitar duplicação ou escrita no diretório anterior
        for manipulador_antigo in list(registrador_raiz.handlers):
            try:
                registrador_raiz.removeHandler(manipulador_antigo)
                manipulador_antigo.close()
            except Exception:
                pass

        with _trava_buffer:
            _buffer_recente.clear()

        formatador = _criar_formatador()
        filtro = FiltroRedacaoSegredos()

        manipulador_arquivo: Optional[logging.Handler] = None
        try:
            manipulador_arquivo = ManipuladorArquivoComFlush(
                filename=str(caminho_alvo),
                maxBytes=TAMANHO_MAXIMO_ARQUIVO_LOG_BYTES,
                backupCount=QUANTIDADE_BACKUPS_LOG,
                encoding="utf-8",
            )
            manipulador_arquivo.setLevel(logging.DEBUG)
            manipulador_arquivo.setFormatter(formatador)
            manipulador_arquivo.addFilter(filtro)
            registrador_raiz.addHandler(manipulador_arquivo)
        except Exception:
            manipulador_arquivo = None

        manipulador_buffer = ManipuladorBufferMemoria()
        manipulador_buffer.setLevel(logging.DEBUG)
        manipulador_buffer.setFormatter(formatador)
        manipulador_buffer.addFilter(filtro)
        registrador_raiz.addHandler(manipulador_buffer)

        registrador_raiz.setLevel(logging.INFO)
        registrador_raiz.propagate = False

        _manipulador_arquivo_ativo = manipulador_arquivo
        _manipulador_buffer_ativo = manipulador_buffer
        _caminho_log_configurado = caminho_alvo
        _garantir_permissoes_restritas(caminho_alvo)
        return caminho_alvo


def obter_registrador(nome_modulo: str) -> logging.Logger:
    """Retorna um logger filho sob `voz_app.<nome_modulo>` com configuração garantida."""
    configurar_logging_aplicacao()
    nome_limpo = str(nome_modulo or "app").strip()
    if nome_limpo.startswith(f"{NOME_REGISTRADOR_RAIZ}."):
        return logging.getLogger(nome_limpo)
    return logging.getLogger(f"{NOME_REGISTRADOR_RAIZ}.{nome_limpo}")


def registrar_evento(
    nome_modulo: str,
    etapa: str,
    mensagem: str,
    nivel: str = "INFO",
    incluir_traceback: bool = False,
    **contexto: Any,
) -> None:
    """Emite linha estruturada `etapa | mensagem | chave=valor` com redação garantida."""
    try:
        registrador = obter_registrador(nome_modulo)
        nivel_norm = str(nivel or "INFO").strip().upper()
        metodo_nivel = getattr(registrador, nivel_norm.lower(), registrador.info)

        partes_contexto = []
        for chave, valor in contexto.items():
            if valor is None:
                continue
            valor_str = _redigir_texto_seguro(str(valor)).replace("\n", " ").strip()
            if len(valor_str) > 260:
                valor_str = valor_str[:257] + "..."
            partes_contexto.append(f"{chave}={valor_str}")

        texto_principal = _redigir_texto_seguro(str(mensagem or "")).strip()
        etapa_limpa = str(etapa or "evento").strip()
        linha = f"[{etapa_limpa}] {texto_principal}"
        if partes_contexto:
            linha = f"{linha} | " + " ".join(partes_contexto)

        if incluir_traceback:
            metodo_nivel(linha, exc_info=True)
        else:
            metodo_nivel(linha)
    except Exception:
        pass


def _parsear_linhas_arquivo(conteudo: str) -> list[dict[str, str]]:
    """Converte o texto do log em registros estruturados agrupando tracebacks multi-linha."""
    registros: list[dict[str, str]] = []
    for linha_bruta in conteudo.splitlines():
        linha_segura = _redigir_texto_seguro(linha_bruta)
        corresp = _PADRAO_LINHA_LOG.match(linha_segura)
        if corresp:
            modulo_raw = corresp.group("modulo").strip()
            if modulo_raw.startswith(f"{NOME_REGISTRADOR_RAIZ}."):
                modulo_raw = modulo_raw[len(NOME_REGISTRADOR_RAIZ) + 1 :]
            registros.append(
                {
                    "timestamp": corresp.group("timestamp").strip(),
                    "nivel": corresp.group("nivel").strip().upper(),
                    "thread": corresp.group("thread").strip(),
                    "modulo": modulo_raw,
                    "mensagem": corresp.group("mensagem").strip(),
                }
            )
        elif registros:
            registros[-1]["mensagem"] = f"{registros[-1]['mensagem']}\n{linha_segura}"
        elif linha_segura.strip():
            registros.append(
                {
                    "timestamp": "",
                    "nivel": "INFO",
                    "thread": "",
                    "modulo": "sistema",
                    "mensagem": linha_segura.strip(),
                }
            )
    return registros


def ler_ultimas_linhas_log(
    limite: int = 200,
    nivel: Optional[str] = None,
    modulo: Optional[str] = None,
    busca: Optional[str] = None,
) -> dict[str, Any]:
    """Lê e filtra os registros mais recentes de `aplicativo.log` (mais novo por último)."""
    caminho = configurar_logging_aplicacao()
    limite_seguro = max(10, min(1000, int(limite or 200)))
    nivel_filtro = str(nivel or "").strip().upper()
    modulo_filtro = str(modulo or "").strip().lower()
    busca_filtro = str(busca or "").strip().lower()

    tamanho_bytes = 0
    entradas: list[dict[str, str]] = []
    try:
        if caminho.exists() and not caminho.is_symlink():
            estat = caminho.stat()
            tamanho_bytes = int(estat.st_size)
            # Lê no máximo os últimos 1 MB do arquivo para manter resposta rápida
            with open(caminho, "rb") as arq:
                if tamanho_bytes > 1024 * 1024:
                    arq.seek(tamanho_bytes - 1024 * 1024)
                    bloco = arq.read().decode("utf-8", errors="ignore")
                    # Descarta a primeira linha possivelmente truncada
                    indice_quebra = bloco.find("\n")
                    if indice_quebra >= 0:
                        bloco = bloco[indice_quebra + 1 :]
                else:
                    bloco = arq.read().decode("utf-8", errors="ignore")
            entradas = _parsear_linhas_arquivo(bloco)
        else:
            with _trava_buffer:
                entradas = list(_buffer_recente)
    except Exception:
        with _trava_buffer:
            entradas = list(_buffer_recente)

    filtradas: list[dict[str, str]] = []
    for item in entradas:
        if nivel_filtro and nivel_filtro != "TODOS":
            if item.get("nivel") != nivel_filtro:
                continue
        if modulo_filtro and modulo_filtro not in (item.get("modulo") or "").lower():
            continue
        if busca_filtro:
            texto_busca = (
                f"{item.get('timestamp', '')} {item.get('nivel', '')} "
                f"{item.get('modulo', '')} {item.get('mensagem', '')}"
            ).lower()
            if busca_filtro not in texto_busca:
                continue
        filtradas.append(item)

    resultado_linhas = filtradas[-limite_seguro:]
    modulos_disponiveis = sorted({it.get("modulo", "") for it in entradas if it.get("modulo")})

    return {
        "ok": True,
        "caminho": str(caminho),
        "total_arquivo_bytes": tamanho_bytes,
        "total_encontradas": len(filtradas),
        "modulos": modulos_disponiveis,
        "linhas": resultado_linhas,
    }


def limpar_arquivo_log() -> bool:
    """Trunca o arquivo de log ativo preservando `chmod 0600` e limpa o buffer em memória."""
    caminho = configurar_logging_aplicacao()
    with _trava_configuracao:
        try:
            if _manipulador_arquivo_ativo is not None:
                _manipulador_arquivo_ativo.acquire()
                try:
                    if hasattr(_manipulador_arquivo_ativo, "stream") and _manipulador_arquivo_ativo.stream:
                        _manipulador_arquivo_ativo.stream.seek(0)
                        _manipulador_arquivo_ativo.stream.truncate(0)
                        _manipulador_arquivo_ativo.stream.flush()
                    elif caminho.exists() and not caminho.is_symlink():
                        caminho.write_text("", encoding="utf-8")
                finally:
                    _manipulador_arquivo_ativo.release()
            elif caminho.exists() and not caminho.is_symlink():
                caminho.write_text("", encoding="utf-8")

            _garantir_permissoes_restritas(caminho)
            with _trava_buffer:
                _buffer_recente.clear()
            registrar_evento("logs", "limpeza", "Arquivo de log limpo pelo usuário")
            return True
        except Exception:
            return False
