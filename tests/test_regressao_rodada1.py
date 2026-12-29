"""Testes de regressão cobrindo todos os achados críticos e altos da Rodada 1 de auditoria."""

import asyncio
import datetime
import os
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient


def test_invariante_stt_erro_transitorio_retenta_groq_sem_cair_no_local(
    ambiente_isolado: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Com erro transitório HTTP 500 na 1ª tentativa (chave ainda livre), deve retentar Groq e nunca cair no local."""
    import httpx
    import config
    from providers.groq import ProvedorGroqSTT
    from roteador_chaves_groq import RoteadorChavesGroq
    from transcriber import GerenciadorTranscricao

    _ = ambiente_isolado
    config.atualizar_configuracoes(
        {
            "groq_routing_mode": "roteamento_byok",
            "groq_errors_before_cooldown": 2,
            "provider_max_retries": 3,
        }
    )

    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_chave_transitoria_1_aaaaaaaaaaaa", apelido="Chave A")
    roteador.adicionar_chave("gsk_chave_transitoria_2_bbbbbbbbbbbb", apelido="Chave B")

    audio = tmp_path / "fala.ogg"
    audio.write_bytes(b"OggS" + b"\x00" * 512)

    chamadas_groq = {"total": 0}
    chamadas_local = {"total": 0}

    class RespostaSim:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)
            self.headers: dict[str, str] = {}

        def json(self):
            return self._payload

    class ClienteSim:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None, **kw):
            chamadas_groq["total"] += 1
            # 1ª passagem (2 chaves) falha com 500 transitório; 2ª passagem sucede na Groq!
            if chamadas_groq["total"] <= 2:
                return RespostaSim(500, {"error": "temporario"})
            return RespostaSim(200, {"text": "Transcrito na segunda passagem Groq"})

    monkeypatch.setattr(httpx, "AsyncClient", ClienteSim)

    class ProvedorLocalEspiao:
        nome = "whisper_local"

        def esta_disponivel(self, **_kw):
            return True

        async def transcrever(self, *_a, **_kw):
            chamadas_local["total"] += 1
            return {"ok": True, "text": "NAO DEVERIA USAR LOCAL", "provider": "whisper_local", "took_ms": 10}

    ger = GerenciadorTranscricao()
    ger.provedor_groq = ProvedorGroqSTT(roteador_chaves=roteador)
    ger.provedor_whisper_local = ProvedorLocalEspiao()  # type: ignore[assignment]
    ger._provedores["groq"] = ger.provedor_groq
    ger._provedores["whisper_local"] = ger.provedor_whisper_local

    res = asyncio.run(ger.transcrever(audio, idioma="pt"))
    assert res["ok"] is True
    assert res["provider"] == "groq"
    assert res["text"] == "Transcrito na segunda passagem Groq"
    assert chamadas_local["total"] == 0


def test_fallback_protocolo_verbose_json_e_modelo_funciona_com_max_tentativas_1(
    ambiente_isolado: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Fallback verbose_json -> json (422) e turbo -> v3 (404) não pode ser abortado por max_tentativas=1."""
    import httpx
    from providers.groq import ProvedorGroqSTT

    _ = ambiente_isolado
    audio = tmp_path / "proto.ogg"
    audio.write_bytes(b"OggS" + b"\x00" * 256)

    formatos_vistos: list[str] = []
    modelos_vistos: list[str] = []

    class RespSim:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)
            self.headers: dict[str, str] = {}

        def json(self):
            return self._payload

    class ClienteSim:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None, **kw):
            formatos_vistos.append(str((data or {}).get("response_format")))
            modelos_vistos.append(str((data or {}).get("model")))
            if len(formatos_vistos) == 1:
                return RespSim(422, {"error": "verbose_json unsupported"})
            if len(formatos_vistos) == 2:
                return RespSim(404, {"error": "model not found"})
            return RespSim(200, {"text": "Fallback de protocolo funcionou"})

    monkeypatch.setattr(httpx, "AsyncClient", ClienteSim)
    prov = ProvedorGroqSTT(chave_api="gsk_teste_protocolo_1234567890abcd")
    res = asyncio.run(prov.transcrever(audio, idioma="pt", max_tentativas=1))

    assert res["ok"] is True
    assert res["text"] == "Fallback de protocolo funcionou"
    assert formatos_vistos == ["verbose_json", "json", "json"]
    assert modelos_vistos[-1] == "whisper-large-v3"


def test_reescrita_multibloco_nao_trunca_quando_chaves_llm_esgotam(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Se as chaves LLM acabarem no 2º bloco de um texto longo, deve retornar texto bruto completo com fallback_used=True."""
    import httpx
    from rewriter import ReescritorTexto
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_llm_bloco_unica_1234567890abcd", apelido="Unica LLM")

    bloco_1 = "Primeira parte longa do texto " * 95
    bloco_2 = "Segunda parte importante que jamais pode sumir."
    texto_longo = f"{bloco_1.strip()}.\n{bloco_2}"

    chamadas = {"n": 0}

    class RespSim:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):
            return self._payload

    class ClienteSim:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None, **kw):
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                return RespSim(200, {"choices": [{"message": {"content": "Bloco 1 reescrito."}}]})
            return RespSim(429, {"error": "rate limit"})

    monkeypatch.setattr(httpx, "AsyncClient", ClienteSim)
    reesc = ReescritorTexto(roteador_chaves=roteador)
    res = asyncio.run(reesc.reescrever(texto_longo, tom="semiformal"))

    assert res["ok"] is True
    assert res["fallback_used"] is True
    assert bloco_2 in res["text"]


def test_alerta_persistente_sem_falso_positivo_e_intervalo_4h_na_meia_noite(
    ambiente_isolado: dict[str, Path],
):
    """Um único 429 expirado há 2 dias não deve gerar falso alarme; intervalo 4h vale na virada do dia."""
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    relogio = [datetime.datetime(2026, 6, 10, 23, 50, 0).timestamp()]
    roteador = RoteadorChavesGroq(relogio=lambda: relogio[0])
    criada = roteador.adicionar_chave("gsk_reserva_saudavel_1234567890ab", apelido="Reserva")
    id_c = criada["id_chave"]

    # 1 único 429 de 5 min e depois passa 2 dias sem novos erros: NÃO pode gerar falso alarme!
    roteador.registrar_erro(id_c, "HTTP 429", codigo_http=429, cota_esgotada=True, escopo="stt")
    relogio[0] += 2 * 86400
    assert roteador.verificar_alertas_chaves_persistentes(escopo="stt") == []

    # Agora força quarentena permanente às 23:55 e testa virada da meia-noite (00:05)
    relogio[0] = datetime.datetime(2026, 6, 15, 23, 55, 0).timestamp()
    for _ in range(5):
        roteador.registrar_erro(id_c, "HTTP 429", codigo_http=429, cota_esgotada=True, escopo="stt")
        relogio[0] += 13 * 3600
    relogio[0] = datetime.datetime(2026, 6, 20, 23, 55, 0).timestamp()
    alertas_2355 = roteador.verificar_alertas_chaves_persistentes(escopo="stt")
    assert len(alertas_2355) == 1

    # 10 minutos depois (00:05 do dia seguinte): intervalo de 4h deve bloquear!
    relogio[0] += 600
    assert roteador.verificar_alertas_chaves_persistentes(escopo="stt") == []

    # Após 4h05m: libera o próximo alerta!
    relogio[0] += 4 * 3600
    assert len(roteador.verificar_alertas_chaves_persistentes(escopo="stt")) == 1


def test_camada1_butterworth_rejeita_ruido_branco_e_aceita_fala_baixa_curta_e_48khz():
    """Garante precisão do filtro passa-banda 350-3400Hz em 16kHz e 48kHz sem falso positivo em ruído branco."""
    from recorder import possui_fala_real

    rng = np.random.default_rng(7)
    ruido_branco = rng.normal(0, 250, 16000).astype(np.int16)
    ok_ruido, _ = possui_fala_real(ruido_branco, 16000)
    assert ok_ruido is False

    t16 = np.arange(16000) / 16000.0
    ventilador = (np.sin(2 * np.pi * 120 * t16) * 900 + rng.normal(0, 90, 16000)).astype(np.int16)
    ok_vent, _ = possui_fala_real(ventilador, 16000)
    assert ok_vent is False

    fala_baixa = (
        np.sin(2 * np.pi * 420 * t16) * 380
        + np.sin(2 * np.pi * 950 * t16) * 280
        + np.sin(2 * np.pi * 1800 * t16) * 160
    ).astype(np.int16)
    ok_baixa, _ = possui_fala_real(fala_baixa, 16000)
    assert ok_baixa is True

    t06 = np.arange(9600) / 16000.0
    ptt_curto = (np.sin(2 * np.pi * 450 * t06) * 600 + np.sin(2 * np.pi * 1100 * t06) * 450).astype(np.int16)
    ok_curto, _ = possui_fala_real(ptt_curto, 16000)
    assert ok_curto is True

    t48 = np.arange(48000) / 48000.0
    fala_48k = (np.sin(2 * np.pi * 450 * t48) * 600 + np.sin(2 * np.pi * 1100 * t48) * 400).astype(np.int16)
    ok_48k, _ = possui_fala_real(fala_48k, 48000)
    assert ok_48k is True


def test_validacao_url_decisao_https_e_auto_reparo_0600_completo(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida rejeição de HTTP externo em decision_api_url e auto-reparo 0600 de cofre_decisao e notificacoes."""
    import config
    import main
    import protocolo_inicializacao as mod_proto
    from verificador_continuidade import validar_url_api_decisao

    ok_http, _ = validar_url_api_decisao("http://api.externa.invalid/v1")
    assert ok_http is False
    ok_https, _ = validar_url_api_decisao("https://generativelanguage.googleapis.com/v1beta/decisions")
    assert ok_https is True
    ok_local, _ = validar_url_api_decisao("http://127.0.0.1:8323/decide")
    assert ok_local is True

    # Testa rejeição HTTP 400 em POST /settings
    monkeypatch.setattr(main, "inicializar_servicos", lambda **_kw: None)
    monkeypatch.setattr(main, "encerrar_servicos", lambda: None)
    with TestClient(main.app) as cliente:
        resp = cliente.post("/settings", json={"decision_api_url": "http://inseguro.example.com/v1"})
        assert resp.status_code == 400

    # Testa auto-reparo 0600 em cofre_decisao.json e notificacoes.json
    cofre_dec = ambiente_isolado["diretorio_base"] / "cofre_decisao.json"
    notif_arq = ambiente_isolado["diretorio_base"] / "notificacoes.json"
    cofre_dec.write_text('{"chave_api": "AQ.teste"}', encoding="utf-8")
    notif_arq.write_text('{"versao": 1, "itens": []}', encoding="utf-8")
    os.chmod(cofre_dec, 0o644)
    os.chmod(notif_arq, 0o644)

    seg_antes = mod_proto.protocolo_inicializacao._verificar_seguranca_local_e_segredos()
    assert seg_antes["ok"] is False
    assert seg_antes["permissao_decisao_ok"] is False
    assert seg_antes["permissao_notif_ok"] is False

    # Aplica auto-reparo direto via protocolo
    mod_proto.protocolo_inicializacao.executar_autoteste_com_auto_reparo(
        servico_voz_ref=None, recarregar_audio=False, executar_teste_gravacao=False
    )
    assert stat.S_IMODE(cofre_dec.stat().st_mode) == 0o600
    assert stat.S_IMODE(notif_arq.stat().st_mode) == 0o600


def test_atualizar_toast_mesmo_grupo_nao_reinicia_animacao_entrada():
    """Atualizar título/progresso de um toast já visível não deve teleportá-lo para fora da tela."""
    import time
    from AppKit import NSMakeRect
    import floating_overlay

    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(floating_overlay.LARGURA_PAINEL_TOAST), float(floating_overlay.ALTURA_PILHA_TOASTS))
    )
    visao.exibir("Parte 1", "Enviando...", tipo="transcrevendo", persistente=True, chave_grupo="g1", progresso=0.2)
    visao._itens[0]["instante_entrada"] = time.monotonic() - 1.0
    visao._itens[0]["deslocamento_x"] = 0.0

    # Atualiza o mesmo grupo lógico
    visao.exibir("Parte 1", "Ao vivo · Groq", tipo="transcrevendo", persistente=True, chave_grupo="g1", progresso=0.7)
    visao.atualizar_animacao()
    assert abs(visao._itens[0]["deslocamento_x"]) < 0.1


def test_laya_finalizar_processo_nao_da_deadlock_durante_readline_bloqueado():
    """Garante que matar um subprocesso travado em stdout.readline() nunca dá deadlock no BufferedReader."""
    import subprocess
    import sys
    import threading
    import time
    from trabalhador_laya_local import TrabalhadorLayaLocal

    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    leitor = threading.Thread(target=lambda: proc.stdout.readline() if proc.stdout else "", daemon=True)
    leitor.start()
    time.sleep(0.05)

    inicio = time.monotonic()
    TrabalhadorLayaLocal._finalizar_processo_fora_trava(proc)
    duracao = time.monotonic() - inicio

    assert duracao < 3.0
    assert proc.poll() is not None
    leitor.join(timeout=1.0)
    assert not leitor.is_alive()


def test_rodizio_nao_pula_chaves_em_consultas_de_disponibilidade(
    ambiente_isolado: dict[str, Path],
):
    """Com número par de chaves em rodízio, possui_chave_disponivel() não pode avançar o ponteiro."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    config.atualizar_configuracoes(
        {
            "groq_routing_mode": "roteamento_byok",
            "groq_routing_strategy": "rodizio",
        }
    )
    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_rodizio_par_extra_1234567890ab", apelido="Chave 2")

    # Deve haver 2 chaves (ambiente + cofre)
    primarias = []
    for _ in range(4):
        assert roteador.possui_chave_disponivel(escopo="stt") is True
        cands = roteador.obter_chaves_candidatas(escopo="stt")
        primarias.append(cands[0].id_chave)

    assert len(set(primarias)) == 2
    assert primarias[0] != primarias[1]
    assert primarias[0] == primarias[2]


def test_preflight_cors_204_sem_corpo_e_history_db_0600(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Preflight OPTIONS deve retornar 204 sem corpo (RFC HTTP/1.1) e obter_conexao() deve aplicar 0600."""
    import history
    import main

    # Remove banco pré-criado para validar criação limpa por obter_conexao()
    banco = ambiente_isolado["arquivo_banco"]
    banco.unlink(missing_ok=True)
    history._bancos_inicializados.clear()
    con = history.obter_conexao()
    con.close()
    assert stat.S_IMODE(banco.stat().st_mode) == 0o600

    monkeypatch.setattr(main, "inicializar_servicos", lambda **_kw: None)
    monkeypatch.setattr(main, "encerrar_servicos", lambda: None)
    with TestClient(main.app) as cliente:
        resp = cliente.options(
            "/status",
            headers={"Origin": "http://localhost:8100", "Host": "127.0.0.1:8100"},
        )
        assert resp.status_code == 204
        assert resp.content == b""


def test_inserter_forca_espaco_entre_fatias_longas_60s(
    monkeypatch: pytest.MonkeyPatch,
):
    """Em fatias de 60s–5min, forcar_espaco_inicial=True garante espaço separador mesmo após >=60s."""
    import inserter

    ins = inserter.InseridorTexto()
    ins._ultimo_horario_insercao = 0.0
    colados: list[str] = []
    monkeypatch.setattr(ins, "_inserir_via_area_transferencia", lambda txt: (colados.append(txt), True)[1])

    ok = ins.inserir_texto("Segunda parte.", metodo="clipboard_paste", forcar_espaco_inicial=True)
    assert ok is True
    assert colados == [" Segunda parte."]
