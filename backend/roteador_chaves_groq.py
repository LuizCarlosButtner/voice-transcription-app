"""
Roteador Multi-Chaves Groq estilo OpenRouter BYOK com circuit breaker ("molho") escalonado,
cofre local seguro (chmod 0600, fora do Git) e alertas diários de falha persistente.
"""

from __future__ import annotations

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
DEGRAUS_MOLHO_PADRAO_MINUTOS = (10, 30, 120, 1200)  # 10m -> 30m -> 2h -> 20h (teto)
INTERVALO_MINIMO_ALERTAS_SEGUNDOS = 4 * 3600  # 4h entre 2 notificações no mesmo dia
TAMANHO_MAXIMO_APELIDO = 60
TAMANHO_MINIMO_CHAVE = 12
LIMITE_MAXIMO_CHAVES_COFRE = 50

_PADRAO_SEGREDO_BEARER = re.compile(r"(?i)(Bearer\s+)([^\s\"',;\]\}]+)")
_PADRAO_SEGREDO_GSK = re.compile(r"gsk_[^\s\"',;\]\}]+")


def redigir_segredos(texto: str) -> str:
    """Remove qualquer token Bearer ou chave `gsk_...` antes de gravar logs, SQLite ou respostas."""
    bruto = str(texto or "")
    if not bruto:
        return ""
    limpo = _PADRAO_SEGREDO_BEARER.sub(r"\1••••", bruto)
    limpo = _PADRAO_SEGREDO_GSK.sub("gsk_••••", limpo)
    return limpo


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
    """Formata tempo restante de molho em texto amigável PT-BR (ex.: 10m, 2h 15m)."""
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


class RoteadorChavesGroq:
    """
    Orquestra múltiplas chaves da API Groq com failover automático, circuit breaker
    progressivo (10m → 30m → 2h → 20h) e alertas diários de falha prolongada.
    """

    def __init__(self, relogio: Optional[Callable[[], float]] = None) -> None:
        self._trava = threading.RLock()
        self._relogio = relogio or time.time
        self._indice_rodizio = 0

    def _agora(self) -> float:
        return float(self._relogio())

    def _caminho_cofre(self) -> Path:
        return Path(modulo_config.DIRETORIO_BASE_APP) / "cofre_chaves.json"

    def _caminho_estado(self) -> Path:
        return Path(modulo_config.DIRETORIO_BASE_APP) / "estado_chaves_groq.json"

    def _ler_cofre(self) -> list[dict[str, Any]]:
        caminho = self._caminho_cofre()
        if not caminho.exists():
            return []
        try:
            bruto = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                chaves = bruto.get("chaves")
                return list(chaves) if isinstance(chaves, list) else []
            if isinstance(bruto, list):
                return list(bruto)
        except Exception:
            pass
        return []

    def _gravar_cofre(self, registros: list[dict[str, Any]]) -> None:
        _gravar_json_atomico_restrito(
            self._caminho_cofre(),
            {"versao": 1, "chaves": registros},
        )

    def _ler_estado(self) -> dict[str, Any]:
        caminho = self._caminho_estado()
        if not caminho.exists():
            return {"estados": {}, "metadados_ambiente": {}}
        try:
            bruto = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                estados = bruto.get("estados")
                metas = bruto.get("metadados_ambiente")
                return {
                    "estados": dict(estados) if isinstance(estados, dict) else {},
                    "metadados_ambiente": dict(metas) if isinstance(metas, dict) else {},
                }
        except Exception:
            pass
        return {"estados": {}, "metadados_ambiente": {}}

    def _gravar_estado(self, estrutura: dict[str, Any]) -> None:
        _gravar_json_atomico_restrito(self._caminho_estado(), estrutura)

    def _obter_ou_criar_registro_estado(
        self, estrutura: dict[str, Any], id_chave: str
    ) -> dict[str, Any]:
        estados = estrutura.setdefault("estados", {})
        if id_chave not in estados or not isinstance(estados[id_chave], dict):
            estados[id_chave] = {
                "erros_consecutivos": 0,
                "nivel_molho": 0,
                "molho_ate_ts": 0.0,
                "molho_duracao_segundos": 0,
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

        # Busca chaves adicionais (GROQ_API_KEY_2..N, GROQ_API_KEYS)
        for rotulo, valor in modulo_config.resolver_multiplas_chaves_api("GROQ_API_KEY"):
            # Se GROQ_API_KEY foi deliberadamente anulada em teste, não reintroduz por fallback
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

        # 1. Chaves descobertas do ambiente / CLI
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

        # 2. Chaves cadastradas no cofre local pelo painel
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

    def _chave_em_molho_segundos(
        self, registro_estado: dict[str, Any], agora: float
    ) -> int:
        molho_ate = _float_seguro(registro_estado.get("molho_ate_ts"), 0.0)
        restante = molho_ate - agora
        if restante <= 0.0:
            return 0
        return int(round(restante))

    def obter_chaves_candidatas(self) -> list[ChaveGroqCandidata]:
        """
        Retorna as chaves elegíveis conforme `modo_roteamento_groq` (`unica` ou `roteamento_byok`),
        pulando chaves desativadas ou atualmente em molho.
        """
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
            estados = estrutura.get("estados") or {}
            agora = self._agora()

            disponiveis = [
                c
                for c in todas_ativas
                if self._chave_em_molho_segundos(estados.get(c.id_chave) or {}, agora) == 0
            ]
            if not disponiveis:
                return []

            if modo == "roteamento_byok" and estrategia == "rodizio" and len(disponiveis) > 1:
                deslocamento = self._indice_rodizio % len(disponiveis)
                self._indice_rodizio = (self._indice_rodizio + 1) % len(disponiveis)
                return disponiveis[deslocamento:] + disponiveis[:deslocamento]

            return disponiveis

    def possui_chave_cadastrada(self) -> bool:
        """Indica se há ao menos uma chave ativa configurada (mesmo que em molho)."""
        with self._trava:
            return any(c.ativa for c in self._coletar_todas_chaves())

    def possui_chave_disponivel(self) -> bool:
        """Indica se há ao menos uma chave ativa fora de molho pronta para uso imediato."""
        return len(self.obter_chaves_candidatas()) > 0

    def obter_menor_espera_molho_segundos(self) -> int:
        """Retorna o menor tempo restante de molho entre as chaves ativas (0 se alguma estiver livre)."""
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            modo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
            todas_ativas = [c for c in self._coletar_todas_chaves() if c.ativa]
            if modo == "unica":
                todas_ativas = todas_ativas[:1]
            if not todas_ativas:
                return 0

            estados = (self._ler_estado().get("estados") or {})
            agora = self._agora()
            restantes = [
                self._chave_em_molho_segundos(estados.get(c.id_chave) or {}, agora)
                for c in todas_ativas
            ]
            if any(r == 0 for r in restantes):
                return 0
            return min(restantes) if restantes else 0

    def registrar_sucesso(self, id_chave: str) -> None:
        """Reseta erros consecutivos e nível de molho da chave após chamada bem-sucedida."""
        if not id_chave:
            return
        with self._trava:
            estrutura = self._ler_estado()
            reg = self._obter_ou_criar_registro_estado(estrutura, id_chave)
            reg["erros_consecutivos"] = 0
            reg["nivel_molho"] = 0
            reg["molho_ate_ts"] = 0.0
            reg["molho_duracao_segundos"] = 0
            reg["primeiro_erro_persistente_ts"] = 0.0
            reg["ultimo_erro_motivo"] = ""
            reg["ultimo_sucesso_ts"] = self._agora()
            reg["total_sucessos"] = int(reg.get("total_sucessos", 0)) + 1
            self._gravar_estado(estrutura)

    def registrar_erro(
        self,
        id_chave: str,
        motivo: str,
        codigo_http: int = 0,
        cota_esgotada: bool = False,
        chave_invalida: bool = False,
    ) -> dict[str, Any]:
        """
        Contabiliza erro na chave e aplica a escada de molho (10m → 30m → 2h → 20h)
        quando atingir o limite de erros consecutivos ou cota 429 / chave inválida.
        """
        if not id_chave:
            return {"entrou_em_molho": False, "molho_minutos": 0, "nivel_molho": 0}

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

            agora = self._agora()
            estrutura = self._ler_estado()
            reg = self._obter_ou_criar_registro_estado(estrutura, id_chave)

            reg["total_erros"] = _int_seguro(reg.get("total_erros"), 0) + 1
            if cota_esgotada or codigo_http == 429:
                reg["total_429"] = _int_seguro(reg.get("total_429"), 0) + 1

            reg["ultimo_erro_ts"] = agora
            reg["ultimo_erro_motivo"] = redigir_segredos(
                str(motivo or f"Erro HTTP {codigo_http}")
            )[:180]

            # Proteção contra burst concorrente: se a chave JÁ está em molho ativo,
            # não escala vários degraus simultaneamente em rajada paralela.
            restante_molho_atual = self._chave_em_molho_segundos(reg, agora)
            if restante_molho_atual > 0 and not chave_invalida:
                self._gravar_estado(estrutura)
                return {
                    "entrou_em_molho": True,
                    "molho_minutos": max(1, int(round(restante_molho_atual / 60.0))),
                    "molho_segundos": restante_molho_atual,
                    "nivel_molho": _int_seguro(reg.get("nivel_molho"), 1),
                    "erros_consecutivos": _int_seguro(reg.get("erros_consecutivos"), 0),
                }

            reg["erros_consecutivos"] = _int_seguro(reg.get("erros_consecutivos"), 0) + 1
            nivel_atual = _int_seguro(reg.get("nivel_molho"), 0)
            deve_colocar_molho = (
                chave_invalida
                or (cota_esgotada and molho_imediato_429)
                or (nivel_atual > 0)
                or (reg["erros_consecutivos"] >= erros_limite)
            )

            entrou_em_molho = False
            molho_minutos = 0
            if deve_colocar_molho:
                if _float_seguro(reg.get("primeiro_erro_persistente_ts"), 0.0) <= 0.0:
                    reg["primeiro_erro_persistente_ts"] = agora
                if chave_invalida:
                    novo_nivel = len(degraus)
                else:
                    novo_nivel = min(len(degraus), nivel_atual + 1)
                molho_minutos = int(degraus[novo_nivel - 1])
                molho_segundos = molho_minutos * 60
                reg["nivel_molho"] = novo_nivel
                reg["molho_duracao_segundos"] = molho_segundos
                reg["molho_ate_ts"] = agora + molho_segundos
                reg["erros_consecutivos"] = 0
                entrou_em_molho = True

            self._gravar_estado(estrutura)
            if entrou_em_molho:
                try:
                    from registrador_logs import registrar_evento

                    registrar_evento(
                        "roteador_byok",
                        "chave_molho",
                        "Chave Groq colocada de molho",
                        nivel="WARNING",
                        id_chave=id_chave,
                        nivel_molho=_int_seguro(reg.get("nivel_molho"), 0),
                        molho_minutos=molho_minutos,
                        codigo_http=codigo_http,
                        motivo=reg["ultimo_erro_motivo"],
                    )
                except Exception:
                    pass
            return {
                "entrou_em_molho": entrou_em_molho,
                "molho_minutos": molho_minutos,
                "molho_segundos": molho_minutos * 60,
                "nivel_molho": _int_seguro(reg.get("nivel_molho"), 0),
                "erros_consecutivos": _int_seguro(reg.get("erros_consecutivos"), 0),
            }

    def verificar_alertas_chaves_persistentes(self) -> list[dict[str, Any]]:
        """
        Verifica se alguma chave ativa apresenta erro persistente por >= 1–2 dias e
        retorna os alertas elegíveis respeitando o teto diário (padrão: 2 notificações/dia).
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
            chaves = [c for c in self._coletar_todas_chaves() if c.ativa]

            alertas: list[dict[str, Any]] = []
            alterou = False

            for chave in chaves:
                reg = self._obter_ou_criar_registro_estado(estrutura, chave.id_chave)
                primeiro_erro = float(reg.get("primeiro_erro_persistente_ts") or 0.0)
                if primeiro_erro <= 0.0:
                    continue

                tempo_com_erro_seg = agora - primeiro_erro
                if tempo_com_erro_seg < (dias_limite * 86400):
                    continue

                if reg.get("alertas_dia_data") != data_hoje:
                    reg["alertas_dia_data"] = data_hoje
                    reg["alertas_dia_contagem"] = 0

                enviados_hoje = int(reg.get("alertas_dia_contagem", 0))
                if enviados_hoje >= max_por_dia:
                    continue

                ultimo_alerta = float(reg.get("ultimo_alerta_ts") or 0.0)
                if enviados_hoje > 0 and (agora - ultimo_alerta) < INTERVALO_MINIMO_ALERTAS_SEGUNDOS:
                    continue

                dias_falhando = max(1, int(tempo_com_erro_seg // 86400))
                reg["alertas_dia_data"] = data_hoje
                reg["alertas_dia_contagem"] = enviados_hoje + 1
                reg["ultimo_alerta_ts"] = agora
                alterou = True

                alertas.append(
                    {
                        "id_chave": chave.id_chave,
                        "apelido": chave.apelido,
                        "chave_mascarada": mascarar_chave_api(chave.chave_api),
                        "dias_com_erro": dias_falhando,
                        "alerta_numero_hoje": enviados_hoje + 1,
                        "limite_alertas_dia": max_por_dia,
                        "ultimo_erro_motivo": reg.get("ultimo_erro_motivo") or "Erro recorrente na API Groq",
                    }
                )

            if alterou:
                self._gravar_estado(estrutura)
            return alertas

    def liberar_molho(self, id_chave: Optional[str] = None) -> int:
        """Remove o molho de uma chave específica ou de todas as chaves."""
        with self._trava:
            estrutura = self._ler_estado()
            estados = estrutura.get("estados") or {}
            liberadas = 0

            alvos = [id_chave] if id_chave else list(estados.keys())
            for alvo in alvos:
                reg = estados.get(alvo)
                if not isinstance(reg, dict):
                    continue
                if (
                    float(reg.get("molho_ate_ts") or 0.0) > 0.0
                    or int(reg.get("nivel_molho", 0)) > 0
                    or int(reg.get("erros_consecutivos", 0)) > 0
                ):
                    reg["molho_ate_ts"] = 0.0
                    reg["molho_duracao_segundos"] = 0
                    reg["nivel_molho"] = 0
                    reg["erros_consecutivos"] = 0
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
            (estrutura.get("estados") or {}).pop(id_chave, None)
            self._gravar_estado(estrutura)
            return True, "Chave removida do cofre local."

    def _serializar_candidata(
        self,
        candidata: ChaveGroqCandidata,
        registro_estado: dict[str, Any],
        agora: float,
        dias_alerta: int,
    ) -> dict[str, Any]:
        restante_seg = self._chave_em_molho_segundos(registro_estado, agora)
        duracao_molho = _int_seguro(registro_estado.get("molho_duracao_segundos"), 0)
        em_molho = restante_seg > 0
        progresso_molho = 0.0
        if em_molho and duracao_molho > 0:
            decorrido = max(0.0, float(duracao_molho - restante_seg))
            progresso_molho = max(0.0, min(1.0, decorrido / float(duracao_molho)))

        primeiro_erro = _float_seguro(registro_estado.get("primeiro_erro_persistente_ts"), 0.0)
        falha_persistente = bool(
            primeiro_erro > 0.0 and (agora - primeiro_erro) >= (dias_alerta * 86400)
        )

        if not candidata.ativa:
            status_texto = "desativada"
            detalhe = "Pausada manualmente"
        elif em_molho:
            status_texto = "molho"
            nivel = _int_seguro(registro_estado.get("nivel_molho"), 1)
            detalhe = f"De molho (nível {nivel}) · {_formatar_duracao_curta(restante_seg)} restante(s)"
        elif falha_persistente:
            status_texto = "alerta_persistente"
            detalhe = redigir_segredos(
                registro_estado.get("ultimo_erro_motivo") or "Erro persistente há mais de 1 dia"
            )
        else:
            status_texto = "pronta"
            detalhe = "Pronta para transcrição"

        return {
            "id_chave": candidata.id_chave,
            "apelido": candidata.apelido,
            "chave_mascarada": mascarar_chave_api(candidata.chave_api),
            "origem": candidata.origem,
            "prioridade": candidata.prioridade,
            "ativa": candidata.ativa,
            "status": status_texto,
            "detalhe": detalhe,
            "em_molho": em_molho,
            "nivel_molho": _int_seguro(registro_estado.get("nivel_molho"), 0),
            "molho_restante_segundos": restante_seg,
            "molho_duracao_segundos": duracao_molho,
            "molho_progresso": round(progresso_molho, 3),
            "erros_consecutivos": _int_seguro(registro_estado.get("erros_consecutivos"), 0),
            "total_sucessos": _int_seguro(registro_estado.get("total_sucessos"), 0),
            "total_erros": _int_seguro(registro_estado.get("total_erros"), 0),
            "total_429": _int_seguro(registro_estado.get("total_429"), 0),
            "falha_persistente": falha_persistente,
            "ultimo_erro_motivo": redigir_segredos(registro_estado.get("ultimo_erro_motivo") or ""),
        }

    def _serializar_chave_mascarada_por_id(self, id_chave: str) -> Optional[dict[str, Any]]:
        for item in self.listar_chaves_mascaradas():
            if item["id_chave"] == id_chave:
                return item
        return None

    def listar_chaves_mascaradas(self) -> list[dict[str, Any]]:
        """Lista todas as chaves com mascaramento estrito e telemetria de molho em tempo real."""
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            dias_alerta = max(
                1, int(getattr(configuracoes, "dias_alerta_chave_falha", 1) or 1)
            )
            todas = self._coletar_todas_chaves()
            estados = (self._ler_estado().get("estados") or {})
            agora = self._agora()

            return [
                self._serializar_candidata(
                    candidata, estados.get(candidata.id_chave) or {}, agora, dias_alerta
                )
                for candidata in todas
            ]

    def obter_resumo(self) -> dict[str, Any]:
        """Retorna resumo consolidado respeitando o modo ativo (`unica` vs `roteamento_byok`)."""
        with self._trava:
            configuracoes = modulo_config.obter_configuracoes()
            chaves = self.listar_chaves_mascaradas()
            ativas = [c for c in chaves if c["ativa"]]
            modo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
            estrategia = getattr(configuracoes, "estrategia_roteamento_groq", "prioridade") or "prioridade"

            chaves_no_escopo = ativas[:1] if modo == "unica" else ativas
            disponiveis = [c for c in chaves_no_escopo if not c["em_molho"]]
            em_molho = [c for c in chaves_no_escopo if c["em_molho"]]
            alertas_persistentes = [c for c in ativas if c["falha_persistente"]]

            degraus = list(
                getattr(configuracoes, "degraus_molho_minutos", None)
                or DEGRAUS_MOLHO_PADRAO_MINUTOS
            )

            return {
                "modo_roteamento": modo,
                "estrategia_roteamento": estrategia,
                "total_chaves": len(chaves),
                "chaves_ativas": len(ativas),
                "chaves_no_escopo": len(chaves_no_escopo),
                "chaves_disponiveis": len(disponiveis),
                "chaves_em_molho": len(em_molho),
                "chaves_falha_persistente": len(alertas_persistentes),
                "menor_molho_segundos": self.obter_menor_espera_molho_segundos(),
                "degraus_molho_minutos": degraus,
                "erros_para_molho": int(getattr(configuracoes, "erros_para_molho_groq", 2) or 2),
                "molho_imediato_em_429": bool(getattr(configuracoes, "molho_imediato_em_429", True)),
                "dias_alerta_chave_falha": int(getattr(configuracoes, "dias_alerta_chave_falha", 1) or 1),
                "alertas_chave_por_dia": int(getattr(configuracoes, "alertas_chave_por_dia", 2)),
                "cofre_permissao_segura": verificar_permissao_restrita(self._caminho_cofre()),
                "chaves": chaves,
            }

    async def testar_chave_api(self, id_chave: str) -> dict[str, Any]:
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
                self.registrar_sucesso(alvo.id_chave)
                return {
                    "ok": True,
                    "codigo_http": 200,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' operacional ({tempo_ms}ms).",
                    "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
                }
            if resposta.status_code == 401:
                self.registrar_erro(
                    alvo.id_chave,
                    "Chave inválida ou revogada (HTTP 401)",
                    codigo_http=401,
                    chave_invalida=True,
                )
                return {
                    "ok": False,
                    "codigo_http": 401,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' inválida ou revogada (HTTP 401).",
                    "chave": self._serializar_chave_mascarada_por_id(alvo.id_chave),
                }
            if resposta.status_code == 429:
                self.registrar_erro(
                    alvo.id_chave,
                    "Limite de cota atingido (HTTP 429)",
                    codigo_http=429,
                    cota_esgotada=True,
                )
                return {
                    "ok": False,
                    "codigo_http": 429,
                    "tempo_ms": tempo_ms,
                    "detalhe": f"Chave '{alvo.apelido}' sem cota no momento (HTTP 429).",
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
