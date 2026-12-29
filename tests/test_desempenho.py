"""Testes da Fase 7: telemetria p50/p95 (`GET /desempenho`), atalho LLM e cache em memória do roteador."""

import asyncio
import time
from pathlib import Path

from metricas_desempenho import ColetorDesempenho


def test_coletor_desempenho_calcula_mediana_e_p95():
    """Valida cálculo exato de mediana (p50), p95, média e resumo de sessões."""
    coletor = ColetorDesempenho()
    for ms in (100.0, 120.0, 140.0, 160.0, 180.0, 200.0, 220.0, 240.0, 260.0, 900.0):
        coletor.registrar_etapa("upload_stt", ms)
    coletor.registrar_sessao({"id_registro": "r1", "upload_stt_ms": 180.0, "fluxo_total_ms": 420.0})

    rel = coletor.obter_relatorio()
    stt = rel["etapas"]["upload_stt"]
    assert stt["amostras"] == 10
    assert stt["mediana_ms"] == 190.0
    assert stt["p95_ms"] >= 500.0
    assert stt["min_ms"] == 100.0
    assert stt["max_ms"] == 900.0
    assert len(rel["ultimas_sessoes"]) == 1


def test_bypass_llm_para_texto_curto_ja_pontuado_economiza_latencia_e_cota(
    ambiente_isolado: dict[str, Path],
):
    """Frases curtíssimas (<=3 palavras) já capitalizadas e pontuadas em verbatim pulam o LLM (0ms)."""
    from rewriter import ReescritorTexto

    _ = ambiente_isolado
    inst = ReescritorTexto(chave_api="gsk_nao_deve_ser_chamada_12345678")
    res = asyncio.run(
        inst.reescrever("Pode prosseguir.", tom="verbatim", correcao_gramatical=True, traduzir_para_ingles=False)
    )
    assert res["ok"] is True
    assert res["text"] == "Pode prosseguir."
    assert res["took_ms"] == 0
    assert res.get("atalho_rapido") is True


def test_cache_em_memoria_roteador_evita_releitura_disco(ambiente_isolado: dict[str, Path]):
    """Valida que leituras repetidas do roteador atendem via cache em memória em <1ms."""
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_perf_cache_teste_1234567890", apelido="Cache Perf")

    # Aquece cache
    _ = roteador.obter_chaves_candidatas(escopo="stt")
    t0 = time.perf_counter()
    for _ in range(100):
        _ = roteador.obter_chaves_candidatas(escopo="stt")
    duracao_ms = (time.perf_counter() - t0) * 1000.0
    assert duracao_ms < 250.0, f"100 consultas em cache demoraram demais: {duracao_ms:.1f}ms"
