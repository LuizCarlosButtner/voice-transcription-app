"""Testes do Roteador Multi-Chaves Groq (BYOK), escada de molho 10m→30m→2h→20h e alertas diários."""

import asyncio
import stat
from pathlib import Path
from typing import Any

import pytest


class RelogioControlavel:
    """Relógio determinístico para validar transições de minutos, horas e dias sem esperar."""

    def __init__(self, instante_inicial: float = 1_760_000_000.0) -> None:
        self.agora = float(instante_inicial)

    def __call__(self) -> float:
        return self.agora

    def avancar_minutos(self, minutos: float) -> None:
        self.agora += float(minutos) * 60.0

    def avancar_horas(self, horas: float) -> None:
        self.agora += float(horas) * 3600.0

    def avancar_dias(self, dias: float) -> None:
        self.agora += float(dias) * 86400.0


def test_escada_molho_10m_30m_2h_20h_persistencia_e_reset_sucesso(
    ambiente_isolado: dict[str, Path],
):
    """Valida a progressão exata 10m -> 30m -> 2h -> 20h (teto), persistência em disco e reset no sucesso."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    config.atualizar_configuracoes(
        {
            "groq_routing_mode": "roteamento_byok",
            "groq_errors_before_cooldown": 2,
            "groq_immediate_cooldown_on_429": True,
            "groq_cooldown_steps_minutes": [10, 30, 120, 1200],
        }
    )

    relogio = RelogioControlavel()
    roteador = RoteadorChavesGroq(relogio=relogio)
    candidatas = roteador.obter_chaves_candidatas()
    assert len(candidatas) == 1
    id_principal = candidatas[0].id_chave

    # 1º erro genérico (500): ainda não entra de molho (limite = 2 erros consecutivos)
    r1 = roteador.registrar_erro(id_principal, "HTTP 500 transitório", codigo_http=500)
    assert r1["entrou_em_molho"] is False
    assert roteador.possui_chave_disponivel() is True

    # 2º erro consecutivo: entra no Nível 1 -> 10 minutos
    r2 = roteador.registrar_erro(id_principal, "HTTP 500 persistente", codigo_http=500)
    assert r2["entrou_em_molho"] is True
    assert r2["nivel_molho"] == 1
    assert r2["molho_minutos"] == 10
    assert roteador.possui_chave_disponivel() is False
    assert 595 <= roteador.obter_menor_espera_molho_segundos() <= 600

    # Nova instância deve enxergar exatamente o mesmo estado persistido em disco
    roteador_pos_reinicio = RoteadorChavesGroq(relogio=relogio)
    assert roteador_pos_reinicio.possui_chave_disponivel() is False

    # Passados 10 minutos, chave sai do molho; novo erro sobe imediatamente para Nível 2 -> 30 minutos
    relogio.avancar_minutos(10.1)
    assert roteador.possui_chave_disponivel() is True
    r3 = roteador.registrar_erro(id_principal, "HTTP 429 cota", codigo_http=429, cota_esgotada=True)
    assert r3["entrou_em_molho"] is True
    assert r3["nivel_molho"] == 2
    assert r3["molho_minutos"] == 30

    # Passados 30 minutos -> novo erro -> Nível 3 -> 2 horas (120 min)
    relogio.avancar_minutos(30.1)
    r4 = roteador.registrar_erro(id_principal, "HTTP 429 cota", codigo_http=429, cota_esgotada=True)
    assert r4["nivel_molho"] == 3
    assert r4["molho_minutos"] == 120

    # Passadas 2 horas -> novo erro -> Nível 4 -> 20 horas (1200 min, teto máximo)
    relogio.avancar_horas(2.05)
    r5 = roteador.registrar_erro(id_principal, "HTTP 429 cota", codigo_http=429, cota_esgotada=True)
    assert r5["nivel_molho"] == 4
    assert r5["molho_minutos"] == 1200

    # Passadas 20 horas -> novo erro após cumprir o teto aciona quarentena permanente
    relogio.avancar_horas(20.05)
    r6 = roteador.registrar_erro(id_principal, "HTTP 429 cota", codigo_http=429, cota_esgotada=True)
    assert r6["nivel_molho"] == 4
    assert r6["molho_minutos"] == 1200
    assert r6["quarentena_permanente"] is True
    assert roteador.possui_chave_disponivel() is False

    # Sucesso (ex.: reativação após teste manual OK) zera nível de molho e quarentena permanente
    relogio.avancar_horas(20.05)
    roteador.registrar_sucesso(id_principal)
    info = roteador.listar_chaves_mascaradas()[0]
    assert info["nivel_molho"] == 0
    assert info["em_molho"] is False
    assert info["quarentena_permanente"] is False
    assert info["total_sucessos"] == 1
    assert info["falha_persistente"] is False


def test_alerta_falha_persistente_apos_um_dia_limitado_duas_vezes_por_dia(
    ambiente_isolado: dict[str, Path],
):
    """Garante notificação após 1–2 dias de erro contínuo limitada a 2x/dia com espaçamento mínimo."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    config.atualizar_configuracoes(
        {
            "groq_key_alert_after_days": 1,
            "groq_key_alerts_per_day": 2,
        }
    )

    relogio = RelogioControlavel(1_760_000_000.0)
    roteador = RoteadorChavesGroq(relogio=relogio)
    id_chave = roteador.obter_chaves_candidatas()[0].id_chave

    roteador.registrar_erro(id_chave, "HTTP 429 persistente", codigo_http=429, cota_esgotada=True)
    # Antes de completar 1 dia -> sem alerta
    relogio.avancar_horas(20)
    assert roteador.verificar_alertas_chaves_persistentes() == []

    # Após 25 horas (> 1 dia) com erro recorrente contínuo -> 1º alerta do dia
    relogio.avancar_horas(5)
    roteador.registrar_erro(id_chave, "HTTP 429 persistente", codigo_http=429, cota_esgotada=True)
    alertas_1 = roteador.verificar_alertas_chaves_persistentes()
    assert len(alertas_1) == 1
    assert alertas_1[0]["alerta_numero_hoje"] == 1
    assert alertas_1[0]["limite_alertas_dia"] == 2

    # 1 hora depois -> respeita espaçamento mínimo (4h) -> não repete
    relogio.avancar_horas(1)
    assert roteador.verificar_alertas_chaves_persistentes() == []

    # 5 horas depois -> 2º alerta do dia
    relogio.avancar_horas(5)
    alertas_2 = roteador.verificar_alertas_chaves_persistentes()
    assert len(alertas_2) == 1
    assert alertas_2[0]["alerta_numero_hoje"] == 2

    # 5 horas depois no mesmo dia -> teto de 2/dia atingido -> bloqueado
    relogio.avancar_horas(5)
    assert roteador.verificar_alertas_chaves_persistentes() == []

    # No dia seguinte com erro contínuo -> contador reseta e dispara novamente
    relogio.avancar_dias(1)
    roteador.registrar_erro(id_chave, "HTTP 429 persistente", codigo_http=429, cota_esgotada=True)
    alertas_dia_seguinte = roteador.verificar_alertas_chaves_persistentes()
    assert len(alertas_dia_seguinte) == 1
    assert alertas_dia_seguinte[0]["alerta_numero_hoje"] == 1


def test_modo_conta_unica_vs_byok_rodizio_e_cofre_0600(
    ambiente_isolado: dict[str, Path],
):
    """Valida modo conta única, estratégia prioridade/rodízio, importação em lote e chmod 0600."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    roteador = RoteadorChavesGroq()
    lote = roteador.importar_chaves_em_lote(
        "Reserva 1=gsk_reserva_um_1234567890aaaa\n"
        "Reserva 2=gsk_reserva_dois_1234567890bbbb\n"
        "Reserva 3=gsk_reserva_tres_1234567890cccc\n"
    )
    assert lote["adicionadas"] == 3
    assert lote["ignoradas"] == 0

    caminho_cofre = roteador._caminho_cofre()
    assert caminho_cofre.exists()
    assert (stat.S_IMODE(caminho_cofre.stat().st_mode) & 0o077) == 0

    # Modo BYOK prioridade fixa -> retorna todas as 4 na ordem
    config.atualizar_configuracoes(
        {"groq_routing_mode": "roteamento_byok", "groq_routing_strategy": "prioridade"}
    )
    cand_byok = roteador.obter_chaves_candidatas()
    assert len(cand_byok) == 4
    primeiro_id = cand_byok[0].id_chave
    assert roteador.obter_chaves_candidatas()[0].id_chave == primeiro_id

    # Estratégia rodízio -> alterna a primeira chave a cada chamada
    config.atualizar_configuracoes({"groq_routing_strategy": "rodizio"})
    prim_a = roteador.obter_chaves_candidatas()[0].id_chave
    prim_b = roteador.obter_chaves_candidatas()[0].id_chave
    assert prim_a != prim_b

    # Modo conta única -> retorna exclusivamente a 1ª chave ativa
    config.atualizar_configuracoes({"groq_routing_mode": "unica"})
    cand_unica = roteador.obter_chaves_candidatas()
    assert len(cand_unica) == 1
    assert cand_unica[0].id_chave == primeiro_id


def test_failover_byok_quatro_chaves_e_emergencia_whisper_local(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Testa failover Chave 1 (429) -> Chave 2 (500) -> Chave 3 (200), e fallback local só quando todas esgotam."""
    import config
    import recorder
    import transcriber
    from providers.groq import ProvedorGroqSTT
    from roteador_chaves_groq import RoteadorChavesGroq

    config.atualizar_configuracoes(
        {
            "groq_routing_mode": "roteamento_byok",
            "groq_routing_strategy": "prioridade",
            "groq_immediate_cooldown_on_429": True,
            "groq_errors_before_cooldown": 1,
            "local_emergency_only": True,
        }
    )

    relogio = RelogioControlavel()
    roteador = RoteadorChavesGroq(relogio=relogio)
    roteador.adicionar_chave("gsk_chave_reserva_2_abcdefghij", apelido="Reserva 2")
    roteador.adicionar_chave("gsk_chave_reserva_3_klmnopqrst", apelido="Reserva 3")

    caminho_ogg = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "byok_teste.ogg"
    )

    ordem_chamadas: list[str] = []
    comportamento = {
        "gsk_chave_teste_isolada_1234567890abcdef": (429, {"error": "rate limit"}),
        "gsk_chave_reserva_2_abcdefghij": (500, {"error": "server error"}),
        "gsk_chave_reserva_3_klmnopqrst": (200, {"text": "Transcrito pela chave reserva 3!"}),
    }

    class RespostaHttpSimulada:
        def __init__(self, status_code: int, payload: dict[str, Any]):
            self.status_code = status_code
            self._payload = payload
            self.headers: dict[str, str] = {}
            self.text = str(payload)

        def json(self) -> dict[str, Any]:
            return self._payload

    class ClienteAsyncSimulado:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, headers=None, **_kw):
            auth = (headers or {}).get("Authorization", "")
            chave = auth.replace("Bearer ", "").strip()
            ordem_chamadas.append(chave)
            status, payload = comportamento[chave]
            return RespostaHttpSimulada(status, payload)

    import providers.groq as mod_groq

    monkeypatch.setattr(mod_groq.httpx, "AsyncClient", ClienteAsyncSimulado)

    provedor_groq = ProvedorGroqSTT(roteador_chaves=roteador)
    res_ok = asyncio.run(provedor_groq.transcrever(caminho_ogg, idioma="pt"))
    assert res_ok["ok"] is True
    assert res_ok["text"] == "Transcrito pela chave reserva 3!"
    assert res_ok["chave_apelido"] == "Reserva 3"
    assert len(ordem_chamadas) == 3

    # Agora a Chave 3 também bate cota 429 -> TODAS as chaves Groq ficam de molho -> cai no Whisper Local!
    comportamento["gsk_chave_reserva_3_klmnopqrst"] = (429, {"error": "rate limit"})
    chamadas_local = {"n": 0}

    class WhisperEmergenciaSimulado:
        nome = "whisper_local"

        def esta_disponivel(self) -> bool:
            return True

        async def transcrever(self, *_a, **_kw) -> dict[str, Any]:
            chamadas_local["n"] += 1
            return {
                "ok": True,
                "text": "Transcrição de emergência local",
                "provider": "whisper_local:small-q5_1",
                "took_ms": 150,
                "error": None,
            }

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(
        gestor,
        "_provedores",
        {
            "groq": provedor_groq,
            "whisper_local": WhisperEmergenciaSimulado(),
        },
    )
    res_emerg = asyncio.run(gestor.transcrever(caminho_ogg, idioma="pt"))
    assert res_emerg["ok"] is True
    assert res_emerg["provider"] == "whisper_local:small-q5_1"
    assert chamadas_local["n"] == 1
    assert roteador.possui_chave_disponivel() is False


def test_reescritor_rotaciona_chave_groq_quando_primeira_da_429(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Confirma que ReescritorTexto também faz failover entre chaves Groq no 429."""
    import rewriter
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    roteador = RoteadorChavesGroq()
    roteador.adicionar_chave("gsk_llm_backup_2_1234567890zzzz", apelido="LLM Backup")

    chaves_tentadas: list[str] = []

    class RespSim:
        def __init__(self, code: int, conteudo: str = ""):
            self.status_code = code
            self.text = conteudo
            self._conteudo = conteudo

        def json(self):
            return {"choices": [{"message": {"content": self._conteudo}}]}

    class ClienteSim:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, headers=None, **_kw):
            chave = (headers or {}).get("Authorization", "").replace("Bearer ", "").strip()
            chaves_tentadas.append(chave)
            if "isolada" in chave:
                return RespSim(429, "rate limit")
            return RespSim(200, "Texto pontuado pela segunda chave.")

    monkeypatch.setattr(rewriter.httpx, "AsyncClient", ClienteSim)

    inst = rewriter.ReescritorTexto(roteador_chaves=roteador)
    res = asyncio.run(
        inst.reescrever("texto pontuado pela segunda chave", tom="verbatim", correcao_gramatical=True)
    )
    assert res["ok"] is True
    assert res["fallback_used"] is False
    assert res["text"] == "Texto pontuado pela segunda chave."
    assert len(chaves_tentadas) == 2


def test_burst_concorrente_429_nao_salta_degraus_e_resumo_modo_unica(
    ambiente_isolado: dict[str, Path],
):
    """Garante proteção contra rajada 429 paralela e contagem correta de chaves disponíveis em modo 'unica'."""
    import config
    from roteador_chaves_groq import RoteadorChavesGroq

    _ = ambiente_isolado
    config.atualizar_configuracoes(
        {
            "groq_routing_mode": "roteamento_byok",
            "groq_immediate_cooldown_on_429": True,
            "groq_cooldown_steps_minutes": [10, 30, 120, 1200],
        }
    )

    relogio = RelogioControlavel()
    roteador = RoteadorChavesGroq(relogio=relogio)
    roteador.adicionar_chave("gsk_reserva_modo_unico_1234567890", apelido="Reserva Modo Único")
    candidatas = roteador.obter_chaves_candidatas()
    id_prim = candidatas[0].id_chave

    # Rajada de 4 respostas 429 simultâneas no mesmo segundo -> deve permanecer no Nível 1 (10 min)!
    for _ in range(4):
        res = roteador.registrar_erro(id_prim, "HTTP 429 burst", codigo_http=429, cota_esgotada=True)
        assert res["nivel_molho"] == 1
        assert res["molho_minutos"] == 10

    # Em modo 'unica', mesmo com a chave reserva livre, chaves_disponiveis precisa refletir 0
    config.atualizar_configuracoes({"groq_routing_mode": "unica"})
    resumo_unico = roteador.obter_resumo()
    assert resumo_unico["chaves_disponiveis"] == 0
    assert resumo_unico["chaves_em_molho"] == 1


def test_adicionar_chave_pela_api_nao_limpa_molho_de_outras_chaves(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Cadastrar uma nova chave em POST /chaves-groq não deve apagar o molho das chaves já penalizadas."""
    import active_app
    import daemon
    import main
    import protocolo_inicializacao as mod_proto
    import providers.whisper_local as mod_whisper
    import recorder
    from fastapi.testclient import TestClient
    from roteador_chaves_groq import roteador_chaves_groq

    _ = ambiente_isolado

    class EscutadorOk:
        def __init__(self):
            self.is_alive = lambda: True
            self.stop = lambda: None

    monkeypatch.setattr(daemon.servico_voz, "iniciar_escuta", lambda *_a, **_kw: True)
    monkeypatch.setattr(daemon.servico_voz, "parar_escuta", lambda *_a, **_kw: None)
    monkeypatch.setattr(daemon.servico_voz, "_escutador", EscutadorOk(), raising=False)
    monkeypatch.setattr(recorder.gravador, "recarregar_dispositivos", lambda: True)
    monkeypatch.setattr(recorder.gravador, "sondar_microfone", lambda: {"ok": True, "detalhe": "OK"})
    monkeypatch.setattr(
        recorder.gravador,
        "executar_gravacao_teste_curta",
        lambda duracao_segundos=1.2: {"ok": True, "quadros_capturados": 8, "duracao_ms": 900, "detalhe": "OK"},
    )
    monkeypatch.setattr(mod_whisper.ProvedorWhisperLocal, "esta_disponivel", lambda _self: True)
    monkeypatch.setattr(mod_proto, "verificar_binario_operacional", lambda: (True, "OK"), raising=False)
    for mod in (recorder, main, mod_proto):
        monkeypatch.setattr(mod, "obter_status_microfone_macos", lambda: "Authorized", raising=False)
    for mod in (active_app, main, mod_proto):
        monkeypatch.setattr(mod, "acessibilidade_ativa", lambda *_a, **_kw: True, raising=False)
        monkeypatch.setattr(mod, "monitoramento_entrada_ativo", lambda *_a, **_kw: True, raising=False)
    monkeypatch.setattr(main, "_inicializado", False, raising=False)

    with TestClient(main.app) as cliente:
        id_principal = roteador_chaves_groq.obter_chaves_candidatas()[0].id_chave
        roteador_chaves_groq.registrar_erro(
            id_principal, "HTTP 429 cota", codigo_http=429, cota_esgotada=True
        )

        # Cadastra nova chave reserva
        resp = cliente.post(
            "/chaves-groq",
            json={"api_key": "gsk_reserva_preserva_molho_1234567890", "label": "Nova Reserva"},
        )
        assert resp.status_code == 200

        # Chave principal continua em molho, enquanto a nova fica pronta
        chaves = {c["id_chave"]: c for c in roteador_chaves_groq.listar_chaves_mascaradas()}
        assert chaves[id_principal]["em_molho"] is True
        assert roteador_chaves_groq.possui_chave_disponivel() is True
