"""
Telemetria de desempenho por etapa do pipeline (`parar_gravacao`, `codificar_ogg`,
`upload_stt`, `reescrita_llm`, `verificador_frase`, `cacar_campo`, `colar`, `fluxo_total`).
Calcula mediana (p50), p95 e média em memória sem I/O bloqueante, exposto em `GET /desempenho`.
"""

from __future__ import annotations

from collections import deque
import threading
import time
from typing import Any

from registrador_logs import registrar_evento

ETAPAS_PADRAO = (
    "parar_gravacao",
    "codificar_ogg",
    "upload_stt",
    "reescrita_llm",
    "verificador_frase",
    "cacar_campo",
    "colar",
    "fluxo_total",
)
MAX_AMOSTRAS_POR_ETAPA = 200


def _calcular_percentil(valores_ordenados: list[float], percentil: float) -> float:
    if not valores_ordenados:
        return 0.0
    if len(valores_ordenados) == 1:
        return float(valores_ordenados[0])
    pos = (len(valores_ordenados) - 1) * (percentil / 100.0)
    base = int(pos)
    frac = pos - base
    if base + 1 < len(valores_ordenados):
        return valores_ordenados[base] + (valores_ordenados[base + 1] - valores_ordenados[base]) * frac
    return float(valores_ordenados[base])


class ColetorDesempenho:
    """Mantém histórico circular de latências por etapa e gera relatório p50/p95."""

    def __init__(self) -> None:
        self._trava = threading.Lock()
        self._amostras: dict[str, deque[float]] = {
            etapa: deque(maxlen=MAX_AMOSTRAS_POR_ETAPA) for etapa in ETAPAS_PADRAO
        }
        self._ultimas_sessoes: deque[dict[str, Any]] = deque(maxlen=30)

    def registrar_etapa(
        self,
        etapa: str,
        duracao_ms: float,
        detalhes: dict[str, Any] | None = None,
        emitir_log: bool = False,
    ) -> None:
        """Registra a duração em milissegundos de uma etapa do pipeline."""
        valor = max(0.0, float(duracao_ms or 0.0))
        with self._trava:
            fila = self._amostras.setdefault(etapa, deque(maxlen=MAX_AMOSTRAS_POR_ETAPA))
            fila.append(valor)
        if emitir_log:
            registrar_evento(
                "desempenho",
                f"etapa_{etapa}",
                f"Etapa {etapa} medida",
                duracao_ms=round(valor, 2),
                **(detalhes or {}),
            )

    def registrar_sessao(self, resumo_sessao: dict[str, Any]) -> None:
        """Registra breakdown completo de uma transcrição (usado no relatório `/desempenho`)."""
        registro = {"registrado_em": time.time(), **resumo_sessao}
        with self._trava:
            self._ultimas_sessoes.appendleft(registro)
        registrar_evento(
            "desempenho",
            "sessao_completa",
            "Cronômetro de etapas da transcrição",
            **{k: v for k, v in resumo_sessao.items() if isinstance(v, (int, float, str, bool))},
        )

    def obter_relatorio(self) -> dict[str, Any]:
        """Retorna estatísticas (mediana p50, p95, média, min, max, contagem) por etapa."""
        with self._trava:
            etapas_resumo: dict[str, dict[str, Any]] = {}
            for nome, fila in self._amostras.items():
                ordenados = sorted(float(v) for v in fila)
                if not ordenados:
                    etapas_resumo[nome] = {
                        "amostras": 0,
                        "mediana_ms": 0.0,
                        "p95_ms": 0.0,
                        "media_ms": 0.0,
                        "min_ms": 0.0,
                        "max_ms": 0.0,
                    }
                    continue
                etapas_resumo[nome] = {
                    "amostras": len(ordenados),
                    "mediana_ms": round(_calcular_percentil(ordenados, 50.0), 2),
                    "p95_ms": round(_calcular_percentil(ordenados, 95.0), 2),
                    "media_ms": round(sum(ordenados) / len(ordenados), 2),
                    "min_ms": round(ordenados[0], 2),
                    "max_ms": round(ordenados[-1], 2),
                }
            sessoes = list(self._ultimas_sessoes)
        return {
            "etapas": etapas_resumo,
            "ultimas_sessoes": sessoes[:10],
        }

    def limpar(self) -> None:
        with self._trava:
            for fila in self._amostras.values():
                fila.clear()
            self._ultimas_sessoes.clear()


coletor_desempenho = ColetorDesempenho()
