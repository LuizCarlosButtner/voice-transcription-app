"""Testes de escopos isolados (STT vs LLM), escada 5m→10m→2h→12h→quarentena permanente e migração v1→v2."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest


class RelogioDeterministico:
    """Relógio controlável para simular minutos, horas e dias nos testes de quarentena."""

    def __init__(self, instante: float = 1_760_000_000.0) -> None:
        self.agora = float(instante)

    def __call__(self) -> float:
        return self.agora

    def avancar_minutos(self, minutos: float) -> None:
        self.agora += float(minutos) * 60.0

    def avancar_horas(self, horas: float) -> None:
        self.agora += float(horas) * 3600.0

    def avancar_dias(self, dias: float) -> None:
        self.agora += float(dias) * 86400.0


def test_escada_padrao_5m_10m_2h_12h_e_quarentena_permanente(
    ambiente_isolado: dict[str, Path],
):
    """Confirma escada padrão [5, 10, 120, 720] → quarentena permanente e reativação manual."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    cfg = config.obter_configuracoes()
    assert cfg.degraus_molho_minutos == [5, 10, 120, 720]
    assert cfg.ciclos_teto_antes_permanente == 1

    relogio = RelogioDeterministico()
    roteador = RoteadorChavesGroq(relogio=relogio)
    id_chave = roteador.obter_chaves_candidatas(escopo="stt")[0].id_chave

    # Nível 1 -> 5m
    r1 = roteador.registrar_erro(id_chave, "HTTP 429", codigo_http=429, cota_esgotada=True, escopo="stt")
    assert r1["molho_minutos"] == 5 and r1["quarentena_permanente"] is False
    assert roteador.possui_chave_disponivel(escopo="stt") is False

    # Nível 2 -> 10m
    relogio.avancar_minutos(5.1)
    assert roteador.possui_chave_disponivel(escopo="stt") is True
    r2 = roteador.registrar_erro(id_chave, "HTTP 403", codigo_http=403, escopo="stt")
    assert r2["molho_minutos"] == 10 and r2["quarentena_permanente"] is False

    # Nível 3 -> 2h (120m)
    relogio.avancar_minutos(10.1)
    r3 = roteador.registrar_erro(id_chave, "HTTP 503", codigo_http=503, escopo="stt")
    assert r3["molho_minutos"] == 120 and r3["quarentena_permanente"] is False

    # Nível 4 -> 12h (720m)
    relogio.avancar_horas(2.1)
    r4 = roteador.registrar_erro(id_chave, "HTTP 429", codigo_http=429, cota_esgotada=True, escopo="stt")
    assert r4["molho_minutos"] == 720 and r4["quarentena_permanente"] is False

    # Após cumprir 12h -> novo erro entra em QUARENTENA PERMANENTE
    relogio.avancar_horas(12.1)
    assert roteador.possui_chave_disponivel(escopo="stt") is True
    r5 = roteador.registrar_erro(id_chave, "HTTP 429 recorrente", codigo_http=429, cota_esgotada=True, escopo="stt")
    assert r5["quarentena_permanente"] is True
    assert roteador.possui_chave_disponivel(escopo="stt") is False

    # Mesmo avançando 10 dias (alinhando no início da manhã para testar o limite no mesmo dia), continua bloqueada
    relogio.avancar_dias(10)
    relogio.agora = float(int(relogio.agora // 86400) * 86400 + 12 * 3600)  # 09:00 BRT
    assert roteador.possui_chave_disponivel(escopo="stt") is False
    assert roteador.obter_chaves_candidatas(escopo="stt") == []

    # Alerta imediato para quarentena permanente, respeitando teto 2x/dia e 4h entre alertas
    alertas_1 = roteador.verificar_alertas_chaves_persistentes(escopo="stt")
    assert len(alertas_1) == 1
    assert alertas_1[0]["quarentena_permanente"] is True
    relogio.avancar_horas(2)
    assert roteador.verificar_alertas_chaves_persistentes(escopo="stt") == []
    relogio.avancar_horas(3)
    alertas_2 = roteador.verificar_alertas_chaves_persistentes(escopo="stt")
    assert len(alertas_2) == 1
    relogio.avancar_horas(5)
    assert roteador.verificar_alertas_chaves_persistentes(escopo="stt") == []

    # Reativação manual libera imediatamente
    assert roteador.liberar_molho(id_chave, escopo="stt") == 1
    assert roteador.possui_chave_disponivel(escopo="stt") is True
    info = roteador.listar_chaves_mascaradas(escopo="stt")[0]
    assert info["quarentena_permanente"] is False
    assert info["status"] == "pronta"


def test_isolamento_escopos_llm_nunca_bloqueia_stt_nem_cai_no_whisper_local(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """429 no LLM coloca todas as chaves em molho no escopo `llm`, mas STT Groq continua 100% operacional."""
    import recorder
    import rewriter
    import transcriber
    from providers.groq import ProvedorGroqSTT
    from roteador_chaves_groq import RoteadorChavesGroq

    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_escopo_reserva_2_abcdefghij", apelido="Reserva 2")
    roteador.adicionar_chave("gsk_escopo_reserva_3_klmnopqrst", apelido="Reserva 3")
    roteador.adicionar_chave("gsk_escopo_reserva_4_uvwxyz1234", apelido="Reserva 4")

    # Simula todas as 4 chaves estourando 429 na API de Chat LLM
    class RespLLM429:
        status_code = 429
        text = "rate limit llm"

        def json(self):
            return {"error": "rate limit"}

    class ClienteLLM429:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, *_a, **_kw):
            return RespLLM429()

    monkeypatch.setattr(rewriter.httpx, "AsyncClient", ClienteLLM429)
    inst_reescritor = rewriter.ReescritorTexto(roteador_chaves=roteador)
    res_llm = asyncio.run(
        inst_reescritor.reescrever("texto importante falado", tom="verbatim", correcao_gramatical=True)
    )
    # LLM deve devolver texto bruto sem travar e todas as 4 chaves ficam de molho SOMENTE no escopo llm
    assert res_llm["ok"] is True
    assert res_llm["fallback_used"] is True
    assert res_llm["text"] == "texto importante falado"
    assert roteador.possui_chave_disponivel(escopo="llm") is False
    assert len(roteador.obter_chaves_candidatas(escopo="stt")) == 4

    # Agora testa STT: deve usar Groq diretamente e NUNCA chamar Whisper Local!
    caminho_ogg = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "escopo_stt.ogg"
    )
    chamadas_whisper_local = {"n": 0}

    class RespSTTOk:
        status_code = 200
        headers: dict[str, str] = {}
        text = '{"text": "Groq STT funcionou!"}'

        def json(self):
            return {"text": "Groq STT funcionou!"}

    class ClienteSTTOk:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, *_a, **_kw):
            return RespSTTOk()

    import providers.groq as mod_groq

    monkeypatch.setattr(mod_groq.httpx, "AsyncClient", ClienteSTTOk)

    class WhisperProibido:
        nome = "whisper_local"

        def esta_disponivel(self) -> bool:
            return True

        async def transcrever(self, *_a, **_kw) -> dict[str, Any]:
            chamadas_whisper_local["n"] += 1
            return {"ok": True, "text": "NÃO DEVERIA CHAMAR", "provider": "whisper_local"}

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(
        gestor,
        "_provedores",
        {
            "groq": ProvedorGroqSTT(roteador_chaves=roteador),
            "whisper_local": WhisperProibido(),
        },
    )
    res_stt = asyncio.run(gestor.transcrever(caminho_ogg, idioma="pt"))
    assert res_stt["ok"] is True
    assert res_stt["provider"] == "groq"
    assert res_stt["text"] == "Groq STT funcionou!"
    assert chamadas_whisper_local["n"] == 0


def test_http_401_bloqueia_ambos_escopos_e_403_503_rotacionam_no_stt(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """401 afeta STT+LLM; 403 e 503 no STT colocam a chave de molho no STT e rotacionam imediatamente."""
    import recorder
    import providers.groq as mod_groq
    from providers.groq import ProvedorGroqSTT
    from roteador_chaves_groq import RoteadorChavesGroq

    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_rotacao_403_abcdefghijkl", apelido="Conta 403")
    roteador.adicionar_chave("gsk_rotacao_503_mnopqrstuvwx", apelido="Conta 503")
    roteador.adicionar_chave("gsk_rotacao_ok_yz1234567890a", apelido="Conta OK")

    # 1. HTTP 401 na 1ª chave deve propagar para STT e LLM
    id_primeira = roteador.obter_chaves_candidatas(escopo="stt")[0].id_chave
    roteador.registrar_erro(id_primeira, "Chave revogada", codigo_http=401, chave_invalida=True, escopo="stt")
    assert all(c.id_chave != id_primeira for c in roteador.obter_chaves_candidatas(escopo="stt"))
    assert all(c.id_chave != id_primeira for c in roteador.obter_chaves_candidatas(escopo="llm"))

    # 2. HTTP 403 e 503 rotacionam no STT até a Conta OK responder 200
    caminho_ogg = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "rotacao_403_503.ogg"
    )
    respostas_por_chave = {
        "gsk_rotacao_403_abcdefghijkl": (403, {"error": "forbidden"}),
        "gsk_rotacao_503_mnopqrstuvwx": (503, {"error": "overloaded"}),
        "gsk_rotacao_ok_yz1234567890a": (200, {"text": "Atendido pela Conta OK"}),
    }

    class RespSim:
        def __init__(self, code: int, payload: dict[str, Any]):
            self.status_code = code
            self._payload = payload
            self.headers: dict[str, str] = {}
            self.text = str(payload)

        def json(self):
            return self._payload

    class ClienteSim:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, headers=None, **_kw):
            chave = (headers or {}).get("Authorization", "").replace("Bearer ", "").strip()
            code, payload = respostas_por_chave[chave]
            return RespSim(code, payload)

    monkeypatch.setattr(mod_groq.httpx, "AsyncClient", ClienteSim)
    prov = ProvedorGroqSTT(roteador_chaves=roteador)
    res = asyncio.run(prov.transcrever(caminho_ogg, idioma="pt"))
    assert res["ok"] is True
    assert res["chave_apelido"] == "Conta OK"
    assert res["text"] == "Atendido pela Conta OK"
    # Conta 403 e Conta 503 ficaram em molho no STT, mas livres no LLM!
    assert len(roteador.obter_chaves_candidatas(escopo="stt")) == 1
    assert len(roteador.obter_chaves_candidatas(escopo="llm")) == 3


def test_migracao_automatica_estado_legado_v1_libera_stt_de_erro_llm(
    ambiente_isolado: dict[str, Path],
):
    """Migra estado v1 legado onde erro de LLM bloqueou o STT, liberando imediatamente o STT."""
    from roteador_chaves_groq import RoteadorChavesGroq, gerar_identificador_chave

    relogio = RelogioDeterministico()
    roteador = RoteadorChavesGroq(relogio=relogio)
    id_principal = gerar_identificador_chave("gsk_chave_teste_isolada_1234567890abcdef")

    caminho_estado = ambiente_isolado["diretorio_base"] / "estado_chaves_groq.json"
    estado_v1_legado = {
        "estados": {
            id_principal: {
                "erros_consecutivos": 0,
                "nivel_molho": 2,
                "molho_ate_ts": relogio() + 1800.0,
                "molho_duracao_segundos": 1800,
                "ultimo_erro_motivo": "LLM HTTP 429 em 'Conta Principal (CLI/Env)'",
                "total_sucessos": 7,
                "total_erros": 2,
                "total_429": 2,
            }
        },
        "metadados_ambiente": {},
    }
    caminho_estado.write_text(json.dumps(estado_v1_legado), encoding="utf-8")

    # Ao ler no novo roteador v2: STT está livre, LLM preserva o molho, arquivo em disco vira v2!
    assert roteador.possui_chave_disponivel(escopo="stt") is True
    assert roteador.possui_chave_disponivel(escopo="llm") is False

    salvo = json.loads(caminho_estado.read_text(encoding="utf-8"))
    assert salvo["versao"] == 2
    assert "escopos" in salvo
    assert salvo["escopos"]["stt"][id_principal]["molho_ate_ts"] == 0.0
    assert salvo["escopos"]["stt"][id_principal]["total_sucessos"] == 7
    assert salvo["escopos"]["llm"][id_principal]["molho_ate_ts"] > relogio()


def test_curva_saida_toast_recuo_esquerda_e_disparo_direita():
    """Valida curva de antecipação: recuo -14px à esquerda (0–60ms) + disparo rápido à direita (60–260ms)."""
    from floating_overlay import calcular_deslocamento_saida_toast

    x_inicio, op_inicio = calcular_deslocamento_saida_toast(0.0, x_inicial=0.0)
    assert x_inicio == 0.0 and op_inicio == 1.0

    # Pico do recuo à esquerda aos 60ms
    x_recuo, op_recuo = calcular_deslocamento_saida_toast(0.06, x_inicial=0.0)
    assert -14.5 <= x_recuo <= -13.5
    assert op_recuo == 1.0

    # Disparo acelerado para a direita aos 180ms
    x_meio, op_meio = calcular_deslocamento_saida_toast(0.18, x_inicial=0.0)
    assert x_meio > 80.0
    assert 0.0 < op_meio < 1.0

    # Fim da saída aos 260ms
    x_fim, op_fim = calcular_deslocamento_saida_toast(0.26, x_inicial=0.0)
    assert x_fim >= 380.0 and op_fim == 0.0

    # Preferência Reduzir Movimento do macOS: zero deslocamento lateral, só fade
    x_red, op_red = calcular_deslocamento_saida_toast(0.13, x_inicial=0.0, reduzir_movimento=True)
    assert x_red == 0.0 and 0.4 <= op_red <= 0.6


def test_duracao_dinamica_toast_copiar_30s_vs_60s_e_central_notificacoes(
    ambiente_isolado: dict[str, Path],
):
    """Confirma 30s para gravações <5min, 60s para >=5min e CRUD seguro da central do sininho."""
    import stat
    import config
    from central_notificacoes import CentralNotificacoes
    from daemon import calcular_duracao_recuperacao_segundos

    assert calcular_duracao_recuperacao_segundos(45_000) == 30
    assert calcular_duracao_recuperacao_segundos(299_000) == 30
    assert calcular_duracao_recuperacao_segundos(300_000) == 60
    assert calcular_duracao_recuperacao_segundos(480_000) == 60

    config.atualizar_configuracoes(
        {
            "recovery_bubble_seconds": 20,
            "recovery_bubble_long_seconds": 90,
            "recovery_long_threshold_seconds": 180,
        }
    )
    assert calcular_duracao_recuperacao_segundos(100_000) == 20
    assert calcular_duracao_recuperacao_segundos(190_000) == 90

    central = CentralNotificacoes()
    n1 = central.adicionar(
        titulo="Quarentena permanente (STT)",
        mensagem="Falha com gsk_segredo_que_nao_pode_vazar_123456",
        tipo="quarentena_permanente",
        escopo="stt",
        id_chave="groq_abc",
        acoes=["testar_chave", "liberar_molho"],
        chave_dedupe="dedupe_1",
    )
    assert "gsk_segredo" not in n1["mensagem"]
    assert "gsk_••••" in n1["mensagem"]
    assert central.contar_nao_lidas() == 1

    # Deduplicação não lida incrementa ocorrências em vez de poluir a lista
    n2 = central.adicionar(
        titulo="Quarentena permanente (STT)",
        mensagem="Erro repetido",
        chave_dedupe="dedupe_1",
    )
    assert n2["id"] == n1["id"]
    assert n2["ocorrencias"] == 2
    assert central.contar_nao_lidas() == 1

    arq_notif = ambiente_isolado["diretorio_base"] / "notificacoes.json"
    assert arq_notif.exists()
    assert (stat.S_IMODE(arq_notif.stat().st_mode) & 0o077) == 0

    assert central.marcar_lida(n1["id"]) == 1
    assert central.contar_nao_lidas() == 0
    assert central.remover(n1["id"]) is True
    assert central.listar()["total"] == 0

