"""
Roteador Multi-Chaves Groq estilo OpenRouter BYOK com escopos isolados (`stt`, `llm`, `decisao`),
circuit breaker ("molho") escalonado (5m → 10m → 2h → 12h → quarentena permanente),
cofre local seguro (chmod 0600, fora do Git), cache em memória e alertas diários (2x/dia).
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

import config as modulo_config

URL_VALIDACAO_GROQ = "https://api.groq.com/openai/v1/models"
DEGRAUS_MOLHO_PADRAO_MINUTOS = (5, 10, 120, 720)  # 5m -> 10m -> 2h -> 12h -> quarentena permanente
ESCOPOS_ROTEADOR_PADRAO = ("stt", "llm", "decisao")
CODIGOS_MOLHO_IMEDIATO = (429, 403, 503)
INTERVALO_MINIMO_ALERTAS_SEGUNDOS = 4 * 3600  # 4h entre 2 notificações no mesmo dia
TAMANHO_MAXIMO_APELIDO = 60
TAMANHO_MINIMO_CHAVE = 12
LIMITE_MAXIMO_CHAVES_COFRE = 50

_PADRAO_SEGREDO_BEARER = re.compile(r"(?i)(Bearer\s+)([^\s\"',;\]\}]+)")
_PADRAO_SEGREDO_GSK = re.compile(r"gsk_[^\s\"',;\]\}]+")
_PADRAO_SEGREDO_GOOGLE = re.compile(r"(?:AIza|AQ\.)[A-Za-z0-9._-]{16,}")


def redigir_segredos(texto: str) -> str:
    """Remove qualquer token Bearer, chave `gsk_...` ou chave Google antes de gravar logs/SQLite/respostas."""
    bruto = str(texto or "")
    if not bruto:
        return ""
    limpo = _PADRAO_SEGREDO_BEARER.sub(r"\1••••", bruto)
    limpo = _PADRAO_SEGREDO_GSK.sub("gsk_••••", limpo)
    limpo = _PADRAO_SEGREDO_GOOGLE.sub("chave_••••", limpo)
    return limpo


def _normalizar_escopo(escopo: Optional[str]) -> str:
    """Normaliza o escopo de quarentena (`stt`, `llm` ou `decisao`), com padrão `stt`."""
    limpo = str(escopo or "stt").strip().lower()
    if limpo in ("stt", "transcricao", "transcrição", "whisper"):
        return "stt"
    if limpo in ("llm", "reescrita", "chat"):
        return "llm"
    if limpo in ("decisao", "decisão", "decision", "continuidade"):
        return "decisao"
    return "stt"


def _int_seguro(valor: Any, padrao: int = 0) -> int:
    try:
        if valor is None or isinstance(valor, bool):
            return padrao
        return int(valor)
    except (TypeError, ValueError):
        return padrao


def _float_seguro(valor: Any, padrao: float = 0.0) -> float:
    try:
        if valor is None or isinstance(valor, bool):
            return padrao
        convertido = float(valor)
        if convertido != convertido:  # NaN
            return padrao
        return convertido
    except (TypeError, ValueError):
        return padrao


@dataclass
class ChaveGroqCandidata:
    """Representa uma chave Groq elegível para execução no roteador BYOK."""

    id_chave: str
    apelido: str
    chave_api: str
    origem: str  # "ambiente" | "painel"
    prioridade: int
    ativa: bool = True


def mascarar_chave_api(chave: str) -> str:
    """Mascara a chave de API exibindo apenas prefixo curto e últimos 4 caracteres."""
    limpa = (chave or "").strip()
    if not limpa:
        return "••••"
    if len(limpa) <= 10:
        return f"••••{limpa[-3:]}" if len(limpa) >= 3 else "••••"
    prefixo = limpa[:4] if limpa.startswith("gsk_") else limpa[:3]
    return f"{prefixo}••••{limpa[-4:]}"


def gerar_identificador_chave(chave: str) -> str:
    """Gera identificador estável via SHA-256 curto sem expor o valor da chave."""
    resumo = hashlib.sha256((chave or "").strip().encode("utf-8")).hexdigest()[:12]
    return f"groq_{resumo}"


def sanitizar_apelido_chave(apelido: str, padrao: str = "Conta Groq") -> str:
    """Remove caracteres de controle/HTML perigosos mantendo o apelido limpo em PT-BR."""
    limpo = re.sub(r"[\x00-\x1f\x7f<>]+", "", (apelido or "").strip())
    limpo = re.sub(r"\s+", " ", limpo).strip()
    if not limpo:
        return padrao
    return limpo[:TAMANHO_MAXIMO_APELIDO]


def validar_formato_chave_groq(chave: str) -> tuple[bool, str]:
    """Valida formato estritamente ASCII imprimível sem espaços nem caracteres de controle."""
    limpa = (chave or "").strip()
    if len(limpa) < TAMANHO_MINIMO_CHAVE:
        return False, "Chave de API muito curta (mínimo 12 caracteres)."
    if len(limpa) > 256:
        return False, "Chave de API excede o tamanho máximo suportado."
    if any(not (33 <= ord(ch) <= 126) for ch in limpa):
        return False, "Chave de API contém espaços ou caracteres de controle inválidos."
    return True, "Formato válido"


def aplicar_permissao_restrita(caminho: Path) -> bool:
    """Aplica permissão POSIX 0600 (somente dono) recusando symlinks."""
    try:
        if caminho.exists() and not caminho.is_symlink():
            os.chmod(caminho, 0o600)
        return True
    except Exception:
        return False


def verificar_permissao_restrita(caminho: Path) -> bool:
    """Verifica via lstat que o arquivo (caso exista) não é symlink nem legível por grupo/outros."""
    try:
        info = os.lstat(caminho)
    except FileNotFoundError:
        return True
    except Exception:
        return False
    if stat.S_ISLNK(info.st_mode):
        return False
    return (stat.S_IMODE(info.st_mode) & 0o077) == 0


def _gravar_json_atomico_restrito(caminho: Path, dados: Any) -> None:
    """
    Persiste JSON de forma atômica sem TOCTOU:
    - diretório pai em 0700;
    - arquivo temporário com sufixo aleatório aberto com O_EXCL | O_NOFOLLOW e fchmod 0600 antes de escrever.
    """
    caminho.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not caminho.parent.is_symlink():
            os.chmod(caminho.parent, 0o700)
    except Exception:
        pass
    temporario = caminho.with_name(
        f".tmp_{os.getpid()}_{secrets.token_hex(8)}_{caminho.name}"
    )
    conteudo = json.dumps(dados, indent=2, ensure_ascii=False)
    bandeiras = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(temporario), bandeiras, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as arquivo:
            arquivo.write(conteudo)
    except Exception:
        try:
            temporario.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    os.replace(temporario, caminho)
    aplicar_permissao_restrita(caminho)


def _formatar_duracao_curta(segundos: int) -> str:
    """Formata tempo restante de molho em texto amigável PT-BR (ex.: 5m, 2h 15m)."""
    seg = max(0, int(segundos))
    if seg < 60:
        return f"{seg}s"
    minutos = seg // 60
    if minutos < 60:
        return f"{minutos}m"
    horas = minutos // 60
    min_restantes = minutos % 60
    if min_restantes == 0:
        return f"{horas}h"
    return f"{horas}h {min_restantes}m"


def _criar_registro_vazio() -> dict[str, Any]:
    """Cria estrutura padrão zerada de telemetria e quarentena para um par (escopo, chave)."""
    return {
        "erros_consecutivos": 0,
        "nivel_molho": 0,
        "molho_ate_ts": 0.0,
        "molho_duracao_segundos": 0,
        "quarentena_permanente": False,
        "quarentena_permanente_desde_ts": 0.0,
        "ciclos_no_teto": 0,
        "primeiro_erro_persistente_ts": 0.0,
        "ultimo_erro_ts": 0.0,
        "ultimo_erro_motivo": "",
        "ultimo_sucesso_ts": 0.0,
        "total_sucessos": 0,
        "total_erros": 0,
        "total_429": 0,
        "alertas_dia_data": "",
        "alertas_dia_contagem": 0,
        "ultimo_alerta_ts": 0.0,
    }


def _normalizar_registro_estado(bruto: Any) -> dict[str, Any]:
    """Garante presença de todos os campos da versão 2 em registros carregados do disco."""
    base = _criar_registro_vazio()
    if isinstance(bruto, dict):
        base.update(bruto)
    base["quarentena_permanente"] = bool(base.get("quarentena_permanente", False))
    base["ciclos_no_teto"] = _int_seguro(base.get("ciclos_no_teto"), 0)
    return base


class RoteadorChavesGroq:
    """
    Orquestra múltiplas chaves da API Groq com failover automático por escopo isolado
    (`stt`, `llm`, `decisao`), circuit breaker progressivo (5m → 10m → 2h → 12h → permanente)
    e alertas diários (2x/dia) com cache em memória validado por assinatura de arquivo.
    """

    def __init__(self, relogio: Optional[Callable[[], float]] = None) -> None:
        self._trava = threading.RLock()
        self._relogio = relogio or time.time
        self._indices_rodizio: dict[str, int] = {"stt": 0, "llm": 0, "decisao": 0}
        self._cache_cofre: Optional[tuple[str, int, int, list[dict[str, Any]]]] = None
        self._cache_estado: Optional[tuple[str, int, int, dict[str, Any]]] = None

    def _agora(self) -> float:
        return float(self._relogio())

    def _caminho_cofre(self) -> Path:
        return Path(modulo_config.DIRETORIO_BASE_APP) / "cofre_chaves.json"

    def _caminho_estado(self) -> Path:
        return Path(modulo_config.DIRETORIO_BASE_APP) / "estado_chaves_groq.json"

    def _assinatura_arquivo(self, caminho: Path) -> Optional[tuple[str, int, int]]:
        try:
            info = caminho.stat()
            return (str(caminho), int(info.st_mtime_ns), int(info.st_size))
        except OSError:
            return None

    def _ler_cofre(self) -> list[dict[str, Any]]:
        caminho = self._caminho_cofre()
        assinatura = self._assinatura_arquivo(caminho)
        if assinatura is None:
            self._cache_cofre = None
            return []
        if (
            self._cache_cofre is not None
            and self._cache_cofre[:3] == assinatura
        ):
            return copy.deepcopy(self._cache_cofre[3])

        try:
            bruto = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                chaves = bruto.get("chaves")
                lista = list(chaves) if isinstance(chaves, list) else []
            elif isinstance(bruto, list):
                lista = list(bruto)
            else:
                lista = []
            self._cache_cofre = (*assinatura, copy.deepcopy(lista))
            return lista
        except Exception:
            return []

    def _gravar_cofre(self, registros: list[dict[str, Any]]) -> None:
        caminho = self._caminho_cofre()
        _gravar_json_atomico_restrito(
            caminho,
            {"versao": 1, "chaves": registros},
        )
        assinatura = self._assinatura_arquivo(caminho)
        if assinatura is not None:
            self._cache_cofre = (*assinatura, copy.deepcopy(registros))
        else:
            self._cache_cofre = None

    def _estrutura_estado_vazia(self) -> dict[str, Any]:
        return {
            "versao": 2,
            "escopos": {escopo: {} for escopo in ESCOPOS_ROTEADOR_PADRAO},
            "metadados_ambiente": {},
        }

    def _migrar_estado_legado_para_v2(self, bruto: dict[str, Any]) -> dict[str, Any]:
        """
        Migra o formato legado v1 (`estados`) para v2 (`escopos: {stt, llm, decisao}`).
        Erros antigos originados no LLM (ex.: `LLM HTTP 429`) ficam restritos ao escopo `llm`,
        liberando imediatamente as chaves saudáveis para o STT!
        """
        nova = self._estrutura_estado_vazia()
        metas = bruto.get("metadados_ambiente")
        if isinstance(metas, dict):
            nova["metadados_ambiente"] = dict(metas)

        estados_antigos = bruto.get("estados")
        if not isinstance(estados_antigos, dict):
            return nova

        for id_chave, reg_antigo in estados_antigos.items():
            if not isinstance(reg_antigo, dict):
                continue
            motivo = str(reg_antigo.get("ultimo_erro_motivo") or "")
            motivo_upper = motivo.upper()
            eh_erro_llm = "LLM" in motivo_upper
            eh_401 = "401" in motivo_upper or "REVOGADA" in motivo_upper or "INVÁLIDA" in motivo_upper

            if eh_401:
                nova["escopos"]["stt"][id_chave] = _normalizar_registro_estado(reg_antigo)
                nova["escopos"]["llm"][id_chave] = _normalizar_registro_estado(reg_antigo)
            elif eh_erro_llm:
                # Limpa molho indevido no STT e mantém histórico de molho apenas no escopo LLM
                reg_stt_limpo = _criar_registro_vazio()
                reg_stt_limpo["total_sucessos"] = _int_seguro(reg_antigo.get("total_sucessos"), 0)
                reg_stt_limpo["ultimo_sucesso_ts"] = _float_seguro(reg_antigo.get("ultimo_sucesso_ts"), 0.0)
                nova["escopos"]["stt"][id_chave] = reg_stt_limpo
                nova["escopos"]["llm"][id_chave] = _normalizar_registro_estado(reg_antigo)
            else:
                nova["escopos"]["stt"][id_chave] = _normalizar_registro_estado(reg_antigo)
        return nova

    def _ler_estado(self) -> dict[str, Any]:
        caminho = self._caminho_estado()
        assinatura = self._assinatura_arquivo(caminho)
        if assinatura is None:
            self._cache_estado = None
            return self._estrutura_estado_vazia()
        if (
            self._cache_estado is not None
            and self._cache_estado[:3] == assinatura
        ):
            return copy.deepcopy(self._cache_estado[3])

        try:
            bruto = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                if isinstance(bruto.get("escopos"), dict):
                    escopos_norm: dict[str, dict[str, Any]] = {
                        esc: {} for esc in ESCOPOS_ROTEADOR_PADRAO
                    }
                    for nome_esc, mapa_chaves in bruto["escopos"].items():
                        esc_key = _normalizar_escopo(nome_esc)
                        destino = escopos_norm.setdefault(esc_key, {})
                        if isinstance(mapa_chaves, dict):
                            for cid, reg in mapa_chaves.items():
                                destino[str(cid)] = _normalizar_registro_estado(reg)
                    metas = bruto.get("metadados_ambiente")
                    estrutura = {
                        "versao": 2,
                        "escopos": escopos_norm,
                        "metadados_ambiente": dict(metas) if isinstance(metas, dict) else {},
                    }
                    self._cache_estado = (*assinatura, copy.deepcopy(estrutura))
                    return estrutura

                # Formato v1 legado -> migra automaticamente e persiste em v2
                migrada = self._migrar_estado_legado_para_v2(bruto)
                try:
                    self._gravar_estado(migrada)
                except Exception:
                    pass
                return migrada
        except Exception:
            pass
        return self._estrutura_estado_vazia()

    def _gravar_estado(self, estrutura: dict[str, Any]) -> None:
        caminho = self._caminho_estado()
        estrutura["versao"] = 2
        _gravar_json_atomico_restrito(caminho, estrutura)
        assinatura = self._assinatura_arquivo(caminho)
        if assinatura is not None:
            self._cache_estado = (*assinatura, copy.deepcopy(estrutura))
        else:
            self._cache_estado = None

    def _obter_mapa_escopo(
        self, estrutura: dict[str, Any], escopo: str = "stt"
    ) -> dict[str, dict[str, Any]]:
        chave_escopo = _normalizar_escopo(escopo)
        escopos = estrutura.setdefault("escopos", {})
        mapa = escopos.get(chave_escopo)
        if not isinstance(mapa, dict):
            mapa = {}
            escopos[chave_escopo] = mapa
        return mapa

    def _obter_ou_criar_registro_estado(
        self, estrutura: dict[str, Any], id_chave: str, escopo: str = "stt"
    ) -> dict[str, Any]:
        estados = self._obter_mapa_escopo(estrutura, escopo)
        if id_chave not in estados or not isinstance(estados[id_chave], dict):
            estados[id_chave] = _criar_registro_vazio()
        else:
            estados[id_chave] = _normalizar_registro_estado(estados[id_chave])
        return estados[id_chave]

    def _coletar_chaves_ambiente(self) -> list[tuple[str, str]]:
        """Coleta chave principal (respeitando monkeypatch de `obter_chave_groq`) e extras."""
        resultado: list[tuple[str, str]] = []
        vistas: set[str] = set()

        chave_principal = modulo_config.obter_chave_groq()
        if chave_principal and chave_principal.strip():
            limpa = chave_principal.strip()
            vistas.add(limpa)
            resultado.append(("GROQ_API_KEY", limpa))

        for rotulo, valor in modulo_config.resolver_multiplas_chaves_api("GROQ_API_KEY"):
            if rotulo == "GROQ_API_KEY" and not chave_principal:
                continue
            if valor not in vistas:
                vistas.add(valor)
                resultado.append((rotulo, valor))

        return resultado

    def _coletar_todas_chaves(self) -> list[ChaveGroqCandidata]:
        """Unifica chaves do ambiente e do cofre local ordenadas por prioridade."""
        estrutura_estado = self._ler_estado()
        metas_ambiente = estrutura_estado.get("metadados_ambiente") or {}
        chaves_cofre = self._ler_cofre()

        por_valor: dict[str, ChaveGroqCandidata] = {}
        ordem_base = 0

        for rotulo_env, valor_chave in self._coletar_chaves_ambiente():
            valida_env, _mot = validar_formato_chave_groq(valor_chave)
            if not valida_env:
                continue
            id_chave = gerar_identificador_chave(valor_chave)
            meta = metas_ambiente.get(id_chave) if isinstance(metas_ambiente.get(id_chave), dict) else {}
            apelido_padrao = (
                "Conta Principal (CLI/Env)"
                if rotulo_env == "GROQ_API_KEY"
                else f"Conta {rotulo_env} (Env)"
            )
            candidata = ChaveGroqCandidata(
                id_chave=id_chave,
                apelido=sanitizar_apelido_chave(meta.get("apelido") or apelido_padrao, apelido_padrao),
                chave_api=valor_chave,
                origem="ambiente",
                prioridade=_int_seguro(meta.get("prioridade"), ordem_base),
                ativa=bool(meta.get("ativa", True)),
            )
            por_valor[valor_chave] = candidata
            ordem_base += 1

        for indice, item in enumerate(chaves_cofre):
            if not isinstance(item, dict):
                continue
            valor_chave = str(item.get("chave_api") or "").strip()
            valida_cofre, _mot_c = validar_formato_chave_groq(valor_chave)
            if not valida_cofre:
                continue
            if valor_chave in por_valor:
                existente = por_valor[valor_chave]
                if item.get("apelido"):
                    existente.apelido = sanitizar_apelido_chave(item["apelido"], existente.apelido)
                if "ativa" in item and item["ativa"] is not None:
                    existente.ativa = bool(item["ativa"])
                if "prioridade" in item and item["prioridade"] is not None:
                    existente.prioridade = _int_seguro(item["prioridade"], existente.prioridade)
                continue
            id_chave = str(item.get("id_chave") or gerar_identificador_chave(valor_chave))
            apelido_padrao = f"Conta Reserva {indice + 1}"
            por_valor[valor_chave] = ChaveGroqCandidata(
                id_chave=id_chave,
                apelido=sanitizar_apelido_chave(item.get("apelido") or apelido_padrao, apelido_padrao),
                chave_api=valor_chave,
                origem="painel",
                prioridade=_int_seguro(item.get("prioridade"), ordem_base + indice),
                ativa=bool(item.get("ativa", True)),
            )

        lista = list(por_valor.values())
        lista.sort(key=lambda c: (c.prioridade, 0 if c.origem == "ambiente" else 1, c.apelido.lower()))
        return lista

    def _chave_em_quarentena_permanente(self, registro_estado: dict[str, Any]) -> bool:
        return bool(registro_estado.get("quarentena_permanente", False))

    def _chave_em_molho_segundos(
        self, registro_estado: dict[str, Any], agora: float
    ) -> int:
        if self._chave_em_quarentena_permanente(registro_estado):
            return 0
        molho_ate = _float_seguro(registro_estado.get("molho_ate_ts"), 0.0)
        restante = molho_ate - agora
        if restante <= 0.0:
            return 0
        return int(round(restante))

    def _chave_bloqueada_no_escopo(
        self, registro_estado: dict[str, Any], agora: float
    ) -> bool:
        if self._chave_em_quarentena_permanente(registro_estado):
            return True
        return self._chave_em_molho_segundos(registro_estado, agora) > 0

    def obter_chaves_candidatas(
        self, escopo: str = "stt", avancar_rodizio: bool = True
    ) -> list[ChaveGroqCandidata]:
        """
        Retorna as chaves elegíveis no `escopo` (`stt` ou `llm`) conforme `modo_roteamento_groq`,
        pulando chaves desativadas, em molho temporário ou em quarentena permanente.
        Use `avancar_rodizio=False` em consultas somente-leitura para não pular chaves.
        """
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            modo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
            estrategia = getattr(configuracoes, "estrategia_roteamento_groq", "prioridade") or "prioridade"

            todas_ativas = [c for c in self._coletar_todas_chaves() if c.ativa]
            if not todas_ativas:
                return []

            if modo == "unica":
                todas_ativas = todas_ativas[:1]

            estrutura = self._ler_estado()
            estados = self._obter_mapa_escopo(estrutura, chave_escopo)
            agora = self._agora()

            disponiveis = [
                c
                for c in todas_ativas
                if not self._chave_bloqueada_no_escopo(estados.get(c.id_chave) or {}, agora)
            ]
            if not disponiveis:
                return []

            if modo == "roteamento_byok" and estrategia == "rodizio" and len(disponiveis) > 1:
                indice_atual = self._indices_rodizio.get(chave_escopo, 0)
                deslocamento = indice_atual % len(disponiveis)
                if avancar_rodizio:
                    self._indices_rodizio[chave_escopo] = (indice_atual + 1) % len(disponiveis)
                return disponiveis[deslocamento:] + disponiveis[:deslocamento]

            return disponiveis

    def possui_chave_cadastrada(self) -> bool:
        """Indica se há ao menos uma chave ativa configurada (mesmo que em molho/quarentena)."""
        with self._trava:
            return any(c.ativa for c in self._coletar_todas_chaves())

    def possui_chave_disponivel(self, escopo: str = "stt") -> bool:
        """Indica se há ao menos uma chave ativa livre no escopo informado (sem mutar rodízio)."""
        return len(self.obter_chaves_candidatas(escopo=escopo, avancar_rodizio=False)) > 0

    def chave_disponivel_no_escopo(self, id_chave: str, escopo: str = "decisao") -> bool:
        """Verifica se um identificador arbitrário (ex.: provedor Decision 2) está livre no escopo."""
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            estrutura = self._ler_estado()
            estados = self._obter_mapa_escopo(estrutura, chave_escopo)
            return not self._chave_bloqueada_no_escopo(estados.get(id_chave) or {}, self._agora())

    def obter_estado_identificador(self, id_chave: str, escopo: str = "decisao") -> dict[str, Any]:
        """Retorna estado detalhado de um identificador específico em qualquer escopo."""
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            estrutura = self._ler_estado()
            estados = self._obter_mapa_escopo(estrutura, chave_escopo)
            reg = _normalizar_registro_estado(estados.get(id_chave))
            agora = self._agora()
            restante = self._chave_em_molho_segundos(reg, agora)
            permanente = self._chave_em_quarentena_permanente(reg)
            return {
                "id_chave": id_chave,
                "escopo": chave_escopo,
                "disponivel": not (permanente or restante > 0),
                "em_molho": restante > 0 or permanente,
                "quarentena_permanente": permanente,
                "nivel_molho": _int_seguro(reg.get("nivel_molho"), 0),
                "molho_restante_segundos": restante,
                "ultimo_erro_motivo": redigir_segredos(reg.get("ultimo_erro_motivo") or ""),
                "total_sucessos": _int_seguro(reg.get("total_sucessos"), 0),
                "total_erros": _int_seguro(reg.get("total_erros"), 0),
            }

    def obter_menor_espera_molho_segundos(self, escopo: str = "stt") -> int:
        """Retorna o menor tempo restante de molho temporário entre chaves ativas (0 se alguma estiver livre)."""
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            modo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
            todas_ativas = [c for c in self._coletar_todas_chaves() if c.ativa]
            if modo == "unica":
                todas_ativas = todas_ativas[:1]
            if not todas_ativas:
                return 0

            estados = self._obter_mapa_escopo(self._ler_estado(), chave_escopo)
            agora = self._agora()
            restantes_temporarios: list[int] = []
            for chave in todas_ativas:
                reg = estados.get(chave.id_chave) or {}
                if not self._chave_bloqueada_no_escopo(reg, agora):
                    return 0
                if not self._chave_em_quarentena_permanente(reg):
                    seg = self._chave_em_molho_segundos(reg, agora)
                    if seg > 0:
                        restantes_temporarios.append(seg)
            if restantes_temporarios:
                return min(restantes_temporarios)
            # Todas estão em quarentena permanente -> retorna 12h simbólicas para não zerar status de bloqueio
            return 12 * 3600

    def registrar_sucesso(self, id_chave: str, escopo: str = "stt") -> None:
        """Reseta erros consecutivos, molho e quarentena permanente no escopo após chamada bem-sucedida."""
        if not id_chave:
            return
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            estrutura = self._ler_estado()
            reg = self._obter_ou_criar_registro_estado(estrutura, id_chave, chave_escopo)
            reg["erros_consecutivos"] = 0
            reg["nivel_molho"] = 0
            reg["molho_ate_ts"] = 0.0
            reg["molho_duracao_segundos"] = 0
            reg["quarentena_permanente"] = False
            reg["quarentena_permanente_desde_ts"] = 0.0
            reg["ciclos_no_teto"] = 0
            reg["primeiro_erro_persistente_ts"] = 0.0
            reg["ultimo_erro_motivo"] = ""
            reg["ultimo_sucesso_ts"] = self._agora()
            reg["total_sucessos"] = _int_seguro(reg.get("total_sucessos"), 0) + 1
            self._gravar_estado(estrutura)

    def _aplicar_erro_em_registro(
        self,
        reg: dict[str, Any],
        id_chave: str,
        escopo: str,
        motivo: str,
        codigo_http: int,
        cota_esgotada: bool,
        chave_invalida: bool,
        degraus: list[int],
        erros_limite: int,
        molho_imediato_429: bool,
        ciclos_teto_antes_permanente: int,
        agora: float,
    ) -> dict[str, Any]:
        """Aplica a máquina de estados de quarentena (5m → 10m → 2h → 12h → permanente) num escopo."""
        reg["total_erros"] = _int_seguro(reg.get("total_erros"), 0) + 1
        if cota_esgotada or codigo_http == 429:
            reg["total_429"] = _int_seguro(reg.get("total_429"), 0) + 1

        reg["ultimo_erro_ts"] = agora
        reg["ultimo_erro_motivo"] = redigir_segredos(
            str(motivo or f"Erro HTTP {codigo_http}")
        )[:180]

        # Se já está em quarentena permanente, mantém sem reescalonar
        if self._chave_em_quarentena_permanente(reg):
            return {
                "entrou_em_molho": True,
                "quarentena_permanente": True,
                "molho_minutos": int(degraus[-1]),
                "molho_segundos": 0,
                "nivel_molho": len(degraus),
                "erros_consecutivos": 0,
                "escopo": escopo,
            }

        # Proteção contra rajada concorrente: se a chave JÁ está em molho ativo,
        # não salta vários degraus simultaneamente em chamadas paralelas (inclusive 401 no teto).
        restante_molho_atual = self._chave_em_molho_segundos(reg, agora)
        nivel_atual = _int_seguro(reg.get("nivel_molho"), 0)
        if restante_molho_atual > 0 and (not chave_invalida or nivel_atual >= len(degraus)):
            return {
                "entrou_em_molho": True,
                "quarentena_permanente": False,
                "molho_minutos": max(1, int(round(restante_molho_atual / 60.0))),
                "molho_segundos": restante_molho_atual,
                "nivel_molho": max(1, nivel_atual),
                "erros_consecutivos": _int_seguro(reg.get("erros_consecutivos"), 0),
                "escopo": escopo,
            }

        reg["erros_consecutivos"] = _int_seguro(reg.get("erros_consecutivos"), 0) + 1
        gatilho_imediato = (
            cota_esgotada or codigo_http in CODIGOS_MOLHO_IMEDIATO
        ) and molho_imediato_429
        deve_colocar_molho = (
            chave_invalida
            or gatilho_imediato
            or (nivel_atual > 0)
            or (reg["erros_consecutivos"] >= erros_limite)
        )

        entrou_em_molho = False
        quarentena_permanente = False
        molho_minutos = 0
        molho_segundos = 0

        if deve_colocar_molho:
            if _float_seguro(reg.get("primeiro_erro_persistente_ts"), 0.0) <= 0.0:
                reg["primeiro_erro_persistente_ts"] = agora

            ciclos_no_teto = _int_seguro(reg.get("ciclos_no_teto"), 0)
            if chave_invalida:
                novo_nivel = len(degraus)
                if (
                    ciclos_teto_antes_permanente > 0
                    and nivel_atual >= len(degraus)
                    and ciclos_no_teto >= ciclos_teto_antes_permanente
                ):
                    quarentena_permanente = True
                else:
                    ciclos_no_teto = max(1, ciclos_no_teto + 1)
            elif nivel_atual >= len(degraus):
                novo_nivel = len(degraus)
                if ciclos_teto_antes_permanente > 0 and ciclos_no_teto >= ciclos_teto_antes_permanente:
                    quarentena_permanente = True
                else:
                    ciclos_no_teto += 1
            else:
                novo_nivel = min(len(degraus), nivel_atual + 1)
                if novo_nivel == len(degraus):
                    ciclos_no_teto = 1

            reg["nivel_molho"] = novo_nivel
            reg["ciclos_no_teto"] = ciclos_no_teto
            reg["erros_consecutivos"] = 0
            entrou_em_molho = True

            if quarentena_permanente:
                reg["quarentena_permanente"] = True
                reg["quarentena_permanente_desde_ts"] = agora
                reg["molho_ate_ts"] = 0.0
                reg["molho_duracao_segundos"] = 0
                molho_minutos = int(degraus[-1])
                molho_segundos = 0
            else:
                molho_minutos = int(degraus[novo_nivel - 1])
                molho_segundos = molho_minutos * 60
                reg["molho_duracao_segundos"] = molho_segundos
                reg["molho_ate_ts"] = agora + molho_segundos

        return {
            "entrou_em_molho": entrou_em_molho,
            "quarentena_permanente": quarentena_permanente,
            "molho_minutos": molho_minutos,
            "molho_segundos": molho_segundos,
            "nivel_molho": _int_seguro(reg.get("nivel_molho"), 0),
            "erros_consecutivos": _int_seguro(reg.get("erros_consecutivos"), 0),
            "escopo": escopo,
        }

    def registrar_erro(
        self,
        id_chave: str,
        motivo: str,
        codigo_http: int = 0,
        cota_esgotada: bool = False,
        chave_invalida: bool = False,
        escopo: str = "stt",
    ) -> dict[str, Any]:
        """
        Contabiliza erro na chave dentro do `escopo` (`stt`, `llm` ou `decisao`) e aplica a escada
        de quarentena (5m → 10m → 2h → 12h → permanente).
        Somente `401` (chave revogada/inválida) propaga entre `stt` e `llm`.
        """
        chave_escopo = _normalizar_escopo(escopo)
        if not id_chave:
            return {
                "entrou_em_molho": False,
                "quarentena_permanente": False,
                "molho_minutos": 0,
                "molho_segundos": 0,
                "nivel_molho": 0,
                "erros_consecutivos": 0,
                "escopo": chave_escopo,
            }

        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            degraus = list(
                getattr(configuracoes, "degraus_molho_minutos", None)
                or DEGRAUS_MOLHO_PADRAO_MINUTOS
            )
            if not degraus:
                degraus = list(DEGRAUS_MOLHO_PADRAO_MINUTOS)

            erros_limite = max(
                1, int(getattr(configuracoes, "erros_para_molho_groq", 2) or 2)
            )
            molho_imediato_429 = bool(
                getattr(configuracoes, "molho_imediato_em_429", True)
            )
            ciclos_teto = _int_seguro(
                getattr(configuracoes, "ciclos_teto_antes_permanente", 1), 1
            )

            agora = self._agora()
            estrutura = self._ler_estado()
            eh_invalida = bool(chave_invalida or codigo_http == 401)
            escopos_alvo = (
                ["stt", "llm"]
                if (eh_invalida and chave_escopo in ("stt", "llm"))
                else [chave_escopo]
            )

            resultado_principal: Optional[dict[str, Any]] = None
            for esc in escopos_alvo:
                reg = self._obter_ou_criar_registro_estado(estrutura, id_chave, esc)
                res_esc = self._aplicar_erro_em_registro(
                    reg=reg,
                    id_chave=id_chave,
                    escopo=esc,
                    motivo=motivo,
                    codigo_http=codigo_http,
                    cota_esgotada=cota_esgotada,
                    chave_invalida=eh_invalida,
                    degraus=degraus,
                    erros_limite=erros_limite,
                    molho_imediato_429=molho_imediato_429,
                    ciclos_teto_antes_permanente=ciclos_teto,
                    agora=agora,
                )
                if esc == chave_escopo or resultado_principal is None:
                    resultado_principal = res_esc

            self._gravar_estado(estrutura)
            assert resultado_principal is not None

            if resultado_principal.get("entrou_em_molho"):
                try:
                    from registrador_logs import registrar_evento

                    evento_nome = (
                        "chave_quarentena_permanente"
                        if resultado_principal.get("quarentena_permanente")
                        else "chave_molho"
                    )
                    registrar_evento(
                        "roteador_byok",
                        evento_nome,
                        (
                            "Chave entrou em quarentena permanente"
                            if resultado_principal.get("quarentena_permanente")
                            else "Chave colocada de molho"
                        ),
                        nivel="WARNING",
                        escopo=chave_escopo,
                        id_chave=id_chave,
                        nivel_molho=resultado_principal.get("nivel_molho"),
                        molho_minutos=resultado_principal.get("molho_minutos"),
                        quarentena_permanente=resultado_principal.get("quarentena_permanente"),
                        codigo_http=codigo_http,
                        motivo=redigir_segredos(str(motivo or ""))[:140],
                    )
                except Exception:
                    pass
            return resultado_principal

    def verificar_alertas_chaves_persistentes(
        self, escopo: Optional[str] = None
    ) -> list[dict[str, Any]]:
        """
        Verifica se alguma chave ativa está em quarentena permanente ou com erro persistente
        há >= `dias_alerta_chave_falha` dias, respeitando o teto diário (padrão: 2x/dia)
        e o espaçamento mínimo de 4 horas entre alertas.
        """
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            dias_limite = max(
                1, int(getattr(configuracoes, "dias_alerta_chave_falha", 1) or 1)
            )
            max_por_dia = max(
                0, int(getattr(configuracoes, "alertas_chave_por_dia", 2))
            )
            if max_por_dia <= 0:
                return []

            agora = self._agora()
            data_hoje = datetime.datetime.fromtimestamp(agora).strftime("%Y-%m-%d")
            estrutura = self._ler_estado()
            chaves_ativas = [c for c in self._coletar_todas_chaves() if c.ativa]
            escopos_inspecao = (
                [_normalizar_escopo(escopo)] if escopo else ["stt", "llm", "decisao"]
            )

            alertas: list[dict[str, Any]] = []
            alterou = False

            for esc in escopos_inspecao:
                mapa_escopo = self._obter_mapa_escopo(estrutura, esc)
                alvos: list[tuple[str, str, str]] = []
                if esc in ("stt", "llm"):
                    for chave in chaves_ativas:
                        alvos.append(
                            (chave.id_chave, chave.apelido, mascarar_chave_api(chave.chave_api))
                        )
                else:
                    modo_cont = str(
                        getattr(configuracoes, "modo_verificador_continuidade", "decision_api")
                        or "decision_api"
                    ).lower()
                    if modo_cont == "decision_api":
                        for cid in list(mapa_escopo.keys()):
                            alvos.append((cid, f"Modelo de Decisão ({cid})", "cofre_decisao"))

                for id_chave, apelido, mascarada in alvos:
                    reg = mapa_escopo.get(id_chave)
                    if not isinstance(reg, dict):
                        continue
                    reg = _normalizar_registro_estado(reg)
                    mapa_escopo[id_chave] = reg

                    eh_permanente = self._chave_em_quarentena_permanente(reg)
                    em_molho_agora = self._chave_em_molho_segundos(reg, agora) > 0
                    primeiro_erro = _float_seguro(reg.get("primeiro_erro_persistente_ts"), 0.0)
                    ultimo_erro = _float_seguro(reg.get("ultimo_erro_ts"), 0.0)
                    tempo_com_erro_seg = (agora - primeiro_erro) if primeiro_erro > 0.0 else 0.0
                    recorrencia_ativa = bool(
                        em_molho_agora
                        or (
                            ultimo_erro > 0.0
                            and (ultimo_erro - primeiro_erro) >= (dias_limite * 86400)
                            and (agora - ultimo_erro) <= 86400
                        )
                    )
                    atingiu_dias = (
                        primeiro_erro > 0.0
                        and tempo_com_erro_seg >= (dias_limite * 86400)
                        and recorrencia_ativa
                    )

                    if not eh_permanente and not atingiu_dias:
                        continue

                    if reg.get("alertas_dia_data") != data_hoje:
                        reg["alertas_dia_data"] = data_hoje
                        reg["alertas_dia_contagem"] = 0

                    enviados_hoje = _int_seguro(reg.get("alertas_dia_contagem"), 0)
                    if enviados_hoje >= max_por_dia:
                        continue

                    ultimo_alerta = _float_seguro(reg.get("ultimo_alerta_ts"), 0.0)
                    if ultimo_alerta > 0.0 and (agora - ultimo_alerta) < INTERVALO_MINIMO_ALERTAS_SEGUNDOS:
                        continue

                    dias_falhando = max(0, int(tempo_com_erro_seg // 86400)) if primeiro_erro > 0.0 else 0
                    reg["alertas_dia_data"] = data_hoje
                    reg["alertas_dia_contagem"] = enviados_hoje + 1
                    reg["ultimo_alerta_ts"] = agora
                    alterou = True

                    alertas.append(
                        {
                            "id_chave": id_chave,
                            "escopo": esc,
                            "apelido": apelido,
                            "chave_mascarada": mascarada,
                            "quarentena_permanente": eh_permanente,
                            "dias_com_erro": max(1, dias_falhando) if atingiu_dias else dias_falhando,
                            "alerta_numero_hoje": enviados_hoje + 1,
                            "limite_alertas_dia": max_por_dia,
                            "ultimo_erro_motivo": redigir_segredos(
                                reg.get("ultimo_erro_motivo") or "Erro recorrente na API"
                            ),
                        }
                    )

            if alterou:
                self._gravar_estado(estrutura)
            return alertas

    def liberar_molho(
        self, id_chave: Optional[str] = None, escopo: Optional[str] = None
    ) -> int:
        """Remove molho e quarentena permanente de uma chave (ou todas) em um ou todos os escopos."""
        with self._trava:
            estrutura = self._ler_estado()
            escopos_alvo = (
                [_normalizar_escopo(escopo)]
                if escopo
                else list((estrutura.get("escopos") or {}).keys())
            )
            liberadas = 0

            for esc in escopos_alvo:
                estados = self._obter_mapa_escopo(estrutura, esc)
                alvos = [id_chave] if id_chave else list(estados.keys())
                for alvo in alvos:
                    reg = estados.get(alvo)
                    if not isinstance(reg, dict):
                        continue
                    tinha_bloqueio = (
                        _float_seguro(reg.get("molho_ate_ts"), 0.0) > 0.0
                        or _int_seguro(reg.get("nivel_molho"), 0) > 0
                        or _int_seguro(reg.get("erros_consecutivos"), 0) > 0
                        or bool(reg.get("quarentena_permanente", False))
                    )
                    if tinha_bloqueio:
                        reg["molho_ate_ts"] = 0.0
                        reg["molho_duracao_segundos"] = 0
                        reg["nivel_molho"] = 0
                        reg["erros_consecutivos"] = 0
                        reg["quarentena_permanente"] = False
                        reg["quarentena_permanente_desde_ts"] = 0.0
                        reg["ciclos_no_teto"] = 0
                        reg["primeiro_erro_persistente_ts"] = 0.0
                        liberadas += 1

            self._gravar_estado(estrutura)
            return liberadas

    def adicionar_chave(
        self,
        chave_api: str,
        apelido: str = "",
        ativa: bool = True,
    ) -> dict[str, Any]:
        """Adiciona uma nova chave Groq ao cofre local (chmod 0600) sem duplicação."""
        valida, detalhe = validar_formato_chave_groq(chave_api)
        if not valida:
            raise ValueError(detalhe)

        limpa = chave_api.strip()
        with self._trava:
            todas = self._coletar_todas_chaves()
            for existente in todas:
                if existente.chave_api == limpa:
                    raise ValueError("Esta chave Groq já está cadastrada no roteador.")

            registros_cofre = self._ler_cofre()
            if len(registros_cofre) >= LIMITE_MAXIMO_CHAVES_COFRE:
                raise ValueError(
                    f"Limite máximo de {LIMITE_MAXIMO_CHAVES_COFRE} chaves no cofre local atingido."
                )
            id_chave = gerar_identificador_chave(limpa)
            apelido_final = sanitizar_apelido_chave(
                apelido, f"Conta Groq {len(todas) + 1}"
            )
            prioridade_nova = max((c.prioridade for c in todas), default=-1) + 1

            registros_cofre.append(
                {
                    "id_chave": id_chave,
                    "apelido": apelido_final,
                    "chave_api": limpa,
                    "ativa": bool(ativa),
                    "prioridade": prioridade_nova,
                    "criada_em": datetime.datetime.now().astimezone().isoformat(),
                }
            )
            self._gravar_cofre(registros_cofre)

            return self._serializar_chave_mascarada_por_id(id_chave) or {
                "id_chave": id_chave,
                "apelido": apelido_final,
                "chave_mascarada": mascarar_chave_api(limpa),
                "ativa": bool(ativa),
                "prioridade": prioridade_nova,
                "origem": "painel",
            }

    def importar_chaves_em_lote(self, texto_bruto: str) -> dict[str, Any]:
        """
        Importa várias chaves separadas por linha (`gsk_...` ou `Apelido=gsk_...`) com escrita
        única atômica em disco e limite de segurança de chaves no cofre.
        """
        linhas = [linha.strip() for linha in (texto_bruto or "").splitlines() if linha.strip()]
        adicionadas = 0
        ignoradas: list[str] = []

        with self._trava:
            todas = self._coletar_todas_chaves()
            chaves_existentes = {c.chave_api for c in todas}
            registros_cofre = self._ler_cofre()
            proxima_prioridade = max((c.prioridade for c in todas), default=-1) + 1
            total_atual = len(todas)

            for numero, linha in enumerate(linhas, start=1):
                if linha.startswith("#"):
                    continue
                if len(registros_cofre) >= LIMITE_MAXIMO_CHAVES_COFRE:
                    ignoradas.append(
                        f"Linha {numero}: Limite máximo de {LIMITE_MAXIMO_CHAVES_COFRE} chaves atingido."
                    )
                    continue
                apelido = ""
                valor_chave = linha
                if "=" in linha:
                    parte_esq, parte_dir = linha.split("=", 1)
                    if parte_dir.strip():
                        apelido = parte_esq.strip()
                        valor_chave = parte_dir.strip()
                elif ":" in linha and not linha.startswith("gsk_"):
                    parte_esq, parte_dir = linha.split(":", 1)
                    if parte_dir.strip():
                        apelido = parte_esq.strip()
                        valor_chave = parte_dir.strip()

                valida, detalhe_val = validar_formato_chave_groq(valor_chave)
                if not valida:
                    ignoradas.append(f"Linha {numero}: {detalhe_val}")
                    continue

                limpa = valor_chave.strip()
                if limpa in chaves_existentes:
                    ignoradas.append(f"Linha {numero}: Esta chave Groq já está cadastrada no roteador.")
                    continue

                chaves_existentes.add(limpa)
                total_atual += 1
                id_chave = gerar_identificador_chave(limpa)
                apelido_final = sanitizar_apelido_chave(apelido, f"Conta Groq {total_atual}")
                registros_cofre.append(
                    {
                        "id_chave": id_chave,
                        "apelido": apelido_final,
                        "chave_api": limpa,
                        "ativa": True,
                        "prioridade": proxima_prioridade,
                        "criada_em": datetime.datetime.now().astimezone().isoformat(),
                    }
                )
                proxima_prioridade += 1
                adicionadas += 1

            if adicionadas > 0:
                self._gravar_cofre(registros_cofre)

            return {
                "adicionadas": adicionadas,
                "ignoradas": len(ignoradas),
                "detalhes_ignoradas": ignoradas,
                "chaves": self.listar_chaves_mascaradas(),
            }

    def atualizar_chave(
        self,
        id_chave: str,
        apelido: Optional[str] = None,
        ativa: Optional[bool] = None,
        prioridade: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """Atualiza apelido, estado ativo ou prioridade de qualquer chave (cofre ou ambiente)."""
        with self._trava:
            todas = self._coletar_todas_chaves()
            alvo = next((c for c in todas if c.id_chave == id_chave), None)
            if alvo is None:
                return None

            registros_cofre = self._ler_cofre()
            alterou_cofre = False
            for item in registros_cofre:
                if item.get("id_chave") == id_chave or gerar_identificador_chave(
                    str(item.get("chave_api") or "")
                ) == id_chave:
                    if apelido is not None:
                        item["apelido"] = sanitizar_apelido_chave(apelido, alvo.apelido)
                    if ativa is not None:
                        item["ativa"] = bool(ativa)
                    if prioridade is not None:
                        item["prioridade"] = int(prioridade)
                    alterou_cofre = True
                    break

            if alterou_cofre:
                self._gravar_cofre(registros_cofre)
            else:
                estrutura = self._ler_estado()
                metas = estrutura.setdefault("metadados_ambiente", {})
                meta = metas.setdefault(id_chave, {})
                if apelido is not None:
                    meta["apelido"] = sanitizar_apelido_chave(apelido, alvo.apelido)
                if ativa is not None:
                    meta["ativa"] = bool(ativa)
                if prioridade is not None:
                    meta["prioridade"] = int(prioridade)
                self._gravar_estado(estrutura)

            return self._serializar_chave_mascarada_por_id(id_chave)

    def reordenar_chaves(self, ordem_ids: list[str]) -> list[dict[str, Any]]:
        """Aplica nova ordem explícita de prioridade para todas as chaves cadastradas."""
        with self._trava:
            todas = self._coletar_todas_chaves()
            ids_existentes = [c.id_chave for c in todas]
            ordem_final: list[str] = [
                cid for cid in (ordem_ids or []) if cid in ids_existentes
            ]
            for cid in ids_existentes:
                if cid not in ordem_final:
                    ordem_final.append(cid)

            mapa_prioridade = {cid: idx for idx, cid in enumerate(ordem_final)}

            registros_cofre = self._ler_cofre()
            alterou_cofre = False
            for item in registros_cofre:
                cid = item.get("id_chave") or gerar_identificador_chave(
                    str(item.get("chave_api") or "")
                )
                if cid in mapa_prioridade:
                    item["prioridade"] = mapa_prioridade[cid]
                    alterou_cofre = True
            if alterou_cofre:
                self._gravar_cofre(registros_cofre)

            estrutura = self._ler_estado()
            metas = estrutura.setdefault("metadados_ambiente", {})
            for candidata in todas:
                if candidata.origem == "ambiente" and candidata.id_chave in mapa_prioridade:
                    meta = metas.setdefault(candidata.id_chave, {})
                    meta["prioridade"] = mapa_prioridade[candidata.id_chave]
            self._gravar_estado(estrutura)

            return self.listar_chaves_mascaradas()

    def remover_chave(self, id_chave: str) -> tuple[bool, str]:
        """Remove uma chave salva no cofre local (chaves de ambiente devem ser pausadas)."""
        with self._trava:
            registros_cofre = self._ler_cofre()
            restantes = [
                item
                for item in registros_cofre
                if (item.get("id_chave") or gerar_identificador_chave(str(item.get("chave_api") or "")))
                != id_chave
            ]
            if len(restantes) == len(registros_cofre):
                todas = self._coletar_todas_chaves()
                eh_ambiente = any(
                    c.id_chave == id_chave and c.origem == "ambiente" for c in todas
                )
                if eh_ambiente:
                    return (
                        False,
                        "Chave carregada de variável de ambiente/CLI — pause-a ou remova do seu .env/.zshenv.",
                    )
                return False, "Chave não encontrada."

            self._gravar_cofre(restantes)
            estrutura = self._ler_estado()
            for esc in list((estrutura.get("escopos") or {}).keys()):
                (estrutura["escopos"].get(esc) or {}).pop(id_chave, None)
            self._gravar_estado(estrutura)
            return True, "Chave removida do cofre local."

    def _serializar_escopo_registro(
        self,
        ativa: bool,
        registro_estado: dict[str, Any],
        agora: float,
        dias_alerta: int,
    ) -> dict[str, Any]:
        reg = _normalizar_registro_estado(registro_estado)
        permanente = self._chave_em_quarentena_permanente(reg)
        restante_seg = self._chave_em_molho_segundos(reg, agora)
        duracao_molho = _int_seguro(reg.get("molho_duracao_segundos"), 0)
        em_molho = permanente or restante_seg > 0
        progresso_molho = 0.0
        if restante_seg > 0 and duracao_molho > 0:
            decorrido = max(0.0, float(duracao_molho - restante_seg))
            progresso_molho = max(0.0, min(1.0, decorrido / float(duracao_molho)))
        elif permanente:
            progresso_molho = 1.0

        primeiro_erro = _float_seguro(reg.get("primeiro_erro_persistente_ts"), 0.0)
        ultimo_erro = _float_seguro(reg.get("ultimo_erro_ts"), 0.0)
        recorrencia_ativa = bool(
            em_molho
            or (
                ultimo_erro > 0.0
                and (ultimo_erro - primeiro_erro) >= (dias_alerta * 86400)
                and (agora - ultimo_erro) <= 86400
            )
        )
        falha_persistente = bool(
            permanente
            or (
                primeiro_erro > 0.0
                and (agora - primeiro_erro) >= (dias_alerta * 86400)
                and recorrencia_ativa
            )
        )

        if not ativa:
            status_texto = "desativada"
            detalhe = "Pausada manualmente"
        elif permanente:
            status_texto = "quarentena_permanente"
            detalhe = "Quarentena permanente (aguardando reativação manual)"
        elif restante_seg > 0:
            status_texto = "molho"
            nivel = _int_seguro(reg.get("nivel_molho"), 1)
            detalhe = f"De molho (nível {nivel}) · {_formatar_duracao_curta(restante_seg)} restante(s)"
        elif falha_persistente:
            status_texto = "alerta_persistente"
            detalhe = redigir_segredos(
                reg.get("ultimo_erro_motivo") or "Erro persistente há mais de 1 dia"
            )
        else:
            status_texto = "pronta"
            detalhe = "Pronta"

        return {
            "status": status_texto,
            "detalhe": detalhe,
            "em_molho": em_molho,
            "quarentena_permanente": permanente,
            "ciclos_no_teto": _int_seguro(reg.get("ciclos_no_teto"), 0),
            "nivel_molho": _int_seguro(reg.get("nivel_molho"), 0),
            "molho_restante_segundos": restante_seg,
            "molho_duracao_segundos": duracao_molho,
            "molho_progresso": round(progresso_molho, 3),
            "erros_consecutivos": _int_seguro(reg.get("erros_consecutivos"), 0),
            "total_sucessos": _int_seguro(reg.get("total_sucessos"), 0),
            "total_erros": _int_seguro(reg.get("total_erros"), 0),
            "total_429": _int_seguro(reg.get("total_429"), 0),
            "falha_persistente": falha_persistente,
            "ultimo_erro_motivo": redigir_segredos(reg.get("ultimo_erro_motivo") or ""),
        }

    def _serializar_candidata(
        self,
        candidata: ChaveGroqCandidata,
        estrutura: dict[str, Any],
        escopo_principal: str,
        agora: float,
        dias_alerta: int,
    ) -> dict[str, Any]:
        reg_stt = self._obter_mapa_escopo(estrutura, "stt").get(candidata.id_chave) or {}
        reg_llm = self._obter_mapa_escopo(estrutura, "llm").get(candidata.id_chave) or {}
        info_stt = self._serializar_escopo_registro(candidata.ativa, reg_stt, agora, dias_alerta)
        info_llm = self._serializar_escopo_registro(candidata.ativa, reg_llm, agora, dias_alerta)
        info_atual = info_llm if escopo_principal == "llm" else info_stt

        detalhe_principal = info_atual["detalhe"]
        if info_atual["status"] == "pronta":
            detalhe_principal = (
                "Pronta para transcrição"
                if escopo_principal == "stt"
                else "Pronta para reescrita LLM"
            )

        return {
            "id_chave": candidata.id_chave,
            "apelido": candidata.apelido,
            "chave_mascarada": mascarar_chave_api(candidata.chave_api),
            "origem": candidata.origem,
            "prioridade": candidata.prioridade,
            "ativa": candidata.ativa,
            "escopo": escopo_principal,
            **info_atual,
            "detalhe": detalhe_principal,
            "escopos": {
                "stt": info_stt,
                "llm": info_llm,
            },
        }

    def _serializar_chave_mascarada_por_id(
        self, id_chave: str, escopo: str = "stt"
    ) -> Optional[dict[str, Any]]:
        for item in self.listar_chaves_mascaradas(escopo=escopo):
            if item["id_chave"] == id_chave:
                return item
        return None

    def listar_chaves_mascaradas(self, escopo: str = "stt") -> list[dict[str, Any]]:
        """Lista todas as chaves com mascaramento estrito e telemetria por escopo (`stt` e `llm`)."""
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            dias_alerta = max(
                1, int(getattr(configuracoes, "dias_alerta_chave_falha", 1) or 1)
            )
            todas = self._coletar_todas_chaves()
            estrutura = self._ler_estado()
            agora = self._agora()

            return [
                self._serializar_candidata(
                    candidata, estrutura, chave_escopo, agora, dias_alerta
                )
                for candidata in todas
            ]

    def _resumo_escopo_compacto(
        self, chaves_serializadas: list[dict[str, Any]], modo: str, escopo: str
    ) -> dict[str, Any]:
        ativas = [c for c in chaves_serializadas if c["ativa"]]
        no_escopo = ativas[:1] if modo == "unica" else ativas
        disponiveis = [c for c in no_escopo if not c["escopos"][escopo]["em_molho"]]
        em_molho = [c for c in no_escopo if c["escopos"][escopo]["em_molho"]]
        permanentes = [
            c for c in no_escopo if c["escopos"][escopo]["quarentena_permanente"]
        ]
        persistentes = [c for c in ativas if c["escopos"][escopo]["falha_persistente"]]
        return {
            "escopo": escopo,
            "chaves_no_escopo": len(no_escopo),
            "chaves_disponiveis": len(disponiveis),
            "chaves_em_molho": len(em_molho),
            "chaves_quarentena_permanente": len(permanentes),
            "chaves_falha_persistente": len(persistentes),
            "menor_molho_segundos": self.obter_menor_espera_molho_segundos(escopo=escopo),
        }

    def obter_resumo(self, escopo: str = "stt") -> dict[str, Any]:
        """Retorna resumo consolidado do escopo principal (padrão `stt`) mais telemetria do `llm`."""
        chave_escopo = _normalizar_escopo(escopo)
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            chaves = self.listar_chaves_mascaradas(escopo=chave_escopo)
            ativas = [c for c in chaves if c["ativa"]]
            modo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
            estrategia = getattr(configuracoes, "estrategia_roteamento_groq", "prioridade") or "prioridade"

            resumo_stt = self._resumo_escopo_compacto(chaves, modo, "stt")
            resumo_llm = self._resumo_escopo_compacto(chaves, modo, "llm")
            atual = resumo_llm if chave_escopo == "llm" else resumo_stt

            degraus = list(
                getattr(configuracoes, "degraus_molho_minutos", None)
                or DEGRAUS_MOLHO_PADRAO_MINUTOS
            )

            return {
                "escopo": chave_escopo,
                "modo_roteamento": modo,
                "estrategia_roteamento": estrategia,
                "total_chaves": len(chaves),
                "chaves_ativas": len(ativas),
                "chaves_no_escopo": atual["chaves_no_escopo"],
                "chaves_disponiveis": atual["chaves_disponiveis"],
                "chaves_em_molho": atual["chaves_em_molho"],
                "chaves_quarentena_permanente": atual["chaves_quarentena_permanente"],
                "chaves_falha_persistente": atual["chaves_falha_persistente"],
                "menor_molho_segundos": atual["menor_molho_segundos"],
                "resumo_stt": resumo_stt,
                "resumo_llm": resumo_llm,
                "degraus_molho_minutos": degraus,
                "ciclos_teto_antes_permanente": _int_seguro(
                    getattr(configuracoes, "ciclos_teto_antes_permanente", 1), 1
                ),
                "erros_para_molho": int(getattr(configuracoes, "erros_para_molho_groq", 2) or 2),
                "molho_imediato_em_429": bool(getattr(configuracoes, "molho_imediato_em_429", True)),
                "dias_alerta_chave_falha": int(getattr(configuracoes, "dias_alerta_chave_falha", 1) or 1),
                "alertas_chave_por_dia": int(getattr(configuracoes, "alertas_chave_por_dia", 2)),
                "cofre_permissao_segura": verificar_permissao_restrita(self._caminho_cofre()),
                "chaves": chaves,
            }

    async def testar_chave_api(
        self,
        id_chave: str,
        escopo: str = "ambos",
        atualizar_estado: bool = True,
    ) -> dict[str, Any]:
        """Testa conectividade e validade da chave com chamada leve (`GET /models`) sem gastar tokens."""
        with self._trava:
            alvo = next(
                (c for c in self._coletar_todas_chaves() if c.id_chave == id_chave),
                None,
            )
        if alvo is None:
            return {"ok": False, "detalhe": "Chave não encontrada."}

        inicio = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=12.0) as cliente:
                resposta = await cliente.get(
                    URL_VALIDACAO_GROQ,
                    headers={"Authorization": f"Bearer {alvo.chave_api}"},
                )
            tempo_ms = int((time.monotonic() - inicio) * 1000)

            if resposta.status_code == 200:
                if atualizar_estado:
                    escopos_check = ["stt", "llm"] if escopo == "ambos" else [_normalizar_escopo(escopo)]
                    with self._trava:
                        estrutura = self._ler_estado()
                        agora = self._agora()
                        alterou = False
                        for esc in escopos_check:
                            reg = self._obter_ou_criar_registro_estado(estrutura, alvo.id_chave, esc)
                            motivo_ant = str(reg.get("ultimo_erro_motivo") or "").upper()
                            em_molho_cota = (
                                self._chave_em_molho_segundos(reg, agora) > 0
                                or self._chave_em_quarentena_permanente(reg)
                            ) and ("401" not in motivo_ant and "INVÁLIDA" not in motivo_ant and "INVALIDA" not in motivo_ant)
                            # GET /models não comprova cota STT/LLM liberada: só limpa erros 401 ou chaves já livres
                            if not em_molho_cota:
                                reg["erros_consecutivos"] = 0
                                reg["nivel_molho"] = 0
                                reg["ciclos_no_teto"] = 0
                                reg["molho_ate_ts"] = 0.0
                                reg["molho_duracao_segundos"] = 0
                                reg["quarentena_permanente"] = False
                                reg["quarentena_permanente_desde_ts"] = 0.0
                                reg["primeiro_erro_persistente_ts"] = 0.0
                                reg["ultimo_erro_motivo"] = ""
                                alterou = True
                        if alterou:
                            self._gravar_estado(estrutura)
                return {
                    "ok": True,
                    "codigo_http": 200,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' operacional ({tempo_ms}ms).",
                    "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
                }
            if resposta.status_code == 401:
                if atualizar_estado:
                    self.registrar_erro(
                        alvo.id_chave,
                        "Chave inválida ou revogada (HTTP 401)",
                        codigo_http=401,
                        chave_invalida=True,
                        escopo="stt",
                    )
                return {
                    "ok": False,
                    "codigo_http": 401,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' inválida ou revogada (HTTP 401).",
                    "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
                }
            if resposta.status_code in CODIGOS_MOLHO_IMEDIATO:
                if atualizar_estado:
                    esc_alvo = "stt" if escopo == "ambos" else _normalizar_escopo(escopo)
                    self.registrar_erro(
                        alvo.id_chave,
                        f"Limite ou bloqueio na API Groq (HTTP {resposta.status_code})",
                        codigo_http=resposta.status_code,
                        cota_esgotada=(resposta.status_code == 429),
                        escopo=esc_alvo,
                    )
                return {
                    "ok": False,
                    "codigo_http": resposta.status_code,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' indisponível no momento (HTTP {resposta.status_code}).",
                    "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
                }
            return {
                "ok": False,
                "codigo_http": resposta.status_code,
                "tempo_ms": tempo_ms,
                "detalhe": f"API Groq retornou HTTP {resposta.status_code}.",
                "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
            }
        except Exception as erro:
            tempo_ms = int((time.monotonic() - inicio) * 1000)
            return {
                "ok": False,
                "codigo_http": 0,
                "tempo_ms": tempo_ms,
                "detalhe": f"Erro de rede ao testar chave ({type(erro).__name__}).",
                "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
            }


roteador_chaves_groq = RoteadorChavesGroq()
