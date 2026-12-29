"""Testes da Fase 3: Verificador de Continuidade (Gemini Decision 2 → Laya Local → VAD), cofre e guarda-costas."""

import asyncio
import stat
from pathlib import Path
from typing import Any

import pytest


def test_cofre_decisao_chmod_0600_e_mascaramento(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Salva chave de decisão em cofre 0600 sem expor segredo no status."""
    import config as mod_cfg
    from verificador_continuidade import (
        remover_chave_decisao,
        salvar_chave_decisao,
    )

    monkeypatch.setattr(mod_cfg, "resolver_chave_api", lambda _nome: None)

    chave_ficticia = "AQ" + ".TESTE_CHAVE_FICTICIA_DECISION_9876543210"
    status = salvar_chave_decisao(chave_ficticia, apelido="Gemini Ultra Teste")
    assert status["chave_configurada"] is True
    assert status["apelido"] == "Gemini Ultra Teste"
    assert chave_ficticia not in str(status)
    assert "••••" in status["chave_mascarada"]

    caminho = ambiente_isolado["diretorio_base"] / "cofre_decisao.json"
    assert caminho.exists()
    assert (stat.S_IMODE(caminho.stat().st_mode) & 0o077) == 0

    pos_rem = remover_chave_decisao()
    assert pos_rem["chave_configurada"] is False


def test_failover_decision_2_429_para_laya_local_e_quarentena_escopo_decisao(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """HTTP 429 no Decision 2 aciona quarentena no escopo `decisao` e faz failover imediato para Laya local."""
    import verificador_continuidade as mod_vc
    from roteador_chaves_groq import RoteadorChavesGroq
    from verificador_continuidade import VerificadorContinuidadeFrase, salvar_chave_decisao

    _ = ambiente_isolado
    salvar_chave_decisao("AQ.TESTE_DECISION_429_1234567890abcd", apelido="Decision 2")
    roteador = RoteadorChavesGroq()

    chamadas_api = {"n": 0}

    class Resp429:
        status_code = 429
        text = "rate limit decision"

        def json(self):
            return {"error": "quota"}

    class Cliente429:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, *_a, **_kw):
            chamadas_api["n"] += 1
            return Resp429()

    class LayaProntoSimulado:
        def consultar_decisao(self, _texto, _perguntas, _timeout=1.5):
            return {"ok": True, "respostas": {"frase_cortada": {"noul": 0.91}}}

    monkeypatch.setattr(mod_vc.httpx, "AsyncClient", Cliente429)
    verificador = VerificadorContinuidadeFrase(
        roteador_quarentena=roteador,
        trabalhador_laya=LayaProntoSimulado(),
    )

    res1 = asyncio.run(verificador.verificar_frase_cortada("então eu queria que você fizesse o"))
    assert res1["motor"] == "laya_local"
    assert res1["cortada"] is True
    assert res1["failover"] is True
    assert chamadas_api["n"] == 1
    # Decision 2 ficou em quarentena no escopo `decisao`, mas STT Groq continua 100% livre!
    assert roteador.chave_disponivel_no_escopo("decisao_gemini-decision-2", escopo="decisao") is False
    assert roteador.possui_chave_disponivel(escopo="stt") is True

    # Na chamada seguinte, não bate mais na API (economiza requisição) e vai direto ao Laya local!
    res2 = asyncio.run(verificador.verificar_frase_cortada("porque quando eu envio para"))
    assert res2["motor"] == "laya_local"
    assert chamadas_api["n"] == 1


def test_laya_em_cold_start_nao_bloqueia_e_cai_no_vad_acustico(
    ambiente_isolado: dict[str, Path],
):
    """Quando o Laya local está em cold start (`carregando=True`), cai no VAD/heurística imediatamente."""
    from verificador_continuidade import VerificadorContinuidadeFrase

    _ = ambiente_isolado

    class LayaCarregandoSimulado:
        def consultar_decisao(self, _texto, _perguntas, _timeout=1.5):
            return {"ok": False, "carregando": True, "motivo": "Carregando modelo em background"}

    verificador = VerificadorContinuidadeFrase(trabalhador_laya=LayaCarregandoSimulado())
    res = asyncio.run(
        verificador.verificar_frase_cortada(
            "preciso que você revise a entrega de",
            modo_forcado="laya_local",
        )
    )
    assert res["motor"] == "vad_acustico"
    assert res["cortada"] is True
    assert res["failover"] is True

    # Frase fechada com pontuação usa atalho instantâneo sem chamar nenhum modelo
    res_fechada = asyncio.run(
        verificador.verificar_frase_cortada("Tudo pronto por aqui.", modo_forcado="decision_api")
    )
    assert res_fechada["cortada"] is False
    assert res_fechada["motor"] == "atalho_pontuacao"


def test_buffer_costura_separa_cauda_incompleta_e_emenda_sem_duplicar():
    """Separa apenas a cauda da frase cortada e costura com a próxima fatia sem repetir palavras."""
    from verificador_continuidade import VerificadorContinuidadeFrase, separar_cauda_incompleta

    pronta, cauda = separar_cauda_incompleta(
        "Primeira frase completa. Agora eu preciso enviar o"
    )
    assert pronta == "Primeira frase completa."
    assert cauda == "Agora eu preciso enviar o"

    verificador = VerificadorContinuidadeFrase()
    costurada = verificador.costurar_fronteira(
        cauda, "preciso enviar o relatório até amanhã."
    )
    assert costurada == "Agora eu preciso enviar o relatório até amanhã."


def test_guarda_costas_laya_detecta_consumo_alto_em_idle(monkeypatch: pytest.MonkeyPatch):
    """Guarda-costas avisa se `laya-worker` em `idle` consumir >1% CPU, e aprova 0.0% CPU."""
    import trabalhador_laya_local as mod_laya

    class RespHealthIdle:
        status_code = 200

        def json(self):
            return {"state": "idle", "rss_mb": 14.5}

    class ClienteHealth:
        def __init__(self, *_a, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, *_a, **_kw):
            return RespHealthIdle()

    class ProcSim:
        def __init__(self, saida: str):
            self.stdout = saida

    monkeypatch.setattr(mod_laya.httpx, "Client", ClienteHealth)

    # Caso 1: saudável (0.0% CPU em idle)
    monkeypatch.setattr(
        mod_laya.subprocess,
        "run",
        lambda *_a, **_kw: ProcSim("590 0.0 14800 /Users/u/skill-gate/.venv/bin/python /Users/u/skill-gate/worker.py"),
    )
    ok_res = mod_laya.verificar_saude_laya_repouso()
    assert ok_res["ok"] is True
    assert ok_res["alerta_consumo_ocioso"] is False

    # Caso 2: anômalo (4.2% CPU mesmo em idle -> alerta!)
    monkeypatch.setattr(
        mod_laya.subprocess,
        "run",
        lambda *_a, **_kw: ProcSim("590 4.2 14800 /Users/u/skill-gate/.venv/bin/python /Users/u/skill-gate/worker.py"),
    )
    alerta_res = mod_laya.verificar_saude_laya_repouso()
    assert alerta_res["ok"] is False
    assert alerta_res["alerta_consumo_ocioso"] is True
