"""Suíte dedicada de segurança: CORS, sigilo de chaves, chmod 0600, Path Traversal, XSS e SQLi."""

import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def cliente_seguranca(
    monkeypatch: pytest.MonkeyPatch, ambiente_isolado: dict[str, Path]
):
    """Inicializa TestClient isolado pronto para ensaios defensivos de segurança."""
    _ = ambiente_isolado
    import active_app
    import daemon
    import main
    import protocolo_inicializacao as mod_proto
    import providers.whisper_local as mod_whisper
    import recorder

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
        yield cliente


def test_bloqueio_cors_origens_externas_e_cabecalhos_seguranca(cliente_seguranca: TestClient):
    """Sites externos nunca podem ler /status, /history ou alterar /chaves-groq via navegador."""
    for origem_maliciosa in (
        "https://site-malicioso.example",
        "http://atacante.local:9999",
        "null",
    ):
        r_status = cliente_seguranca.get("/status", headers={"Origin": origem_maliciosa})
        assert r_status.status_code == 403

        r_hist = cliente_seguranca.get("/history", headers={"Origin": origem_maliciosa})
        assert r_hist.status_code == 403

        r_chaves = cliente_seguranca.post(
            "/chaves-groq",
            headers={"Origin": origem_maliciosa},
            json={"api_key": "gsk_externo_bloqueado_123456"},
        )
        assert r_chaves.status_code == 403

    # Origem loopback local é permitida e recebe cabeçalhos defensivos
    r_local = cliente_seguranca.get("/status", headers={"Origin": "http://127.0.0.1:8100"})
    assert r_local.status_code == 200
    assert r_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:8100"
    assert r_local.headers.get("x-content-type-options") == "nosniff"
    assert r_local.headers.get("x-frame-options") == "DENY"
    assert r_local.headers.get("referrer-policy") == "no-referrer"


def test_zero_vazamento_chaves_em_rotas_e_arquivos_e_auto_reparo_chmod_0600(
    cliente_seguranca: TestClient,
    ambiente_isolado: dict[str, Path],
):
    """Confirma que segredos nunca vazam em respostas/settings e que o boot repara permissões relaxadas."""
    import protocolo_inicializacao as mod_proto
    from roteador_chaves_groq import roteador_chaves_groq

    segredo_real = "gsk_SEGREDO_CONFIDENCIAL_NAO_VAZAR_987654321"
    r_add = cliente_seguranca.post(
        "/chaves-groq",
        json={"api_key": segredo_real, "label": "Conta Secreta"},
    )
    assert r_add.status_code == 200

    # Nenhuma rota pode conter o segredo em texto plano
    for rota in ("/status", "/chaves-groq", "/diagnostico", "/health", "/history"):
        resp = cliente_seguranca.get(rota)
        assert resp.status_code == 200
        assert segredo_real not in resp.text

    # settings.json e estado_chaves_groq.json jamais podem armazenar a chave real
    for arq in (
        ambiente_isolado["arquivo_configuracoes"],
        roteador_chaves_groq._caminho_estado(),
    ):
        if arq.exists():
            assert segredo_real not in arq.read_text(encoding="utf-8")

    # Simula permissão permissiva (0644) no cofre -> etapa 10 detecta e auto-reparo corrige para 0600!
    cofre = roteador_chaves_groq._caminho_cofre()
    os.chmod(cofre, 0o644)
    etapa_antes = mod_proto.protocolo_inicializacao._verificar_seguranca_local_e_segredos()
    assert etapa_antes["ok"] is False
    assert etapa_antes["permissao_cofre_ok"] is False

    relatorio_reparado = mod_proto.protocolo_inicializacao.executar_autoteste_com_auto_reparo(
        recarregar_audio=False, executar_teste_gravacao=False
    )
    assert relatorio_reparado["etapas"]["seguranca_local_e_segredos"]["ok"] is True
    assert (stat.S_IMODE(cofre.stat().st_mode) & 0o077) == 0


def test_protecao_host_nao_loopback_path_traversal_xss_sqli_e_payload_gigante(
    cliente_seguranca: TestClient,
    ambiente_isolado: dict[str, Path],
):
    """Testa bloqueios de host exposto (0.0.0.0), Path Traversal, sanitização XSS, SQLi e DoS base64."""
    import history

    # 1. Bloqueia tentativa de expor o servidor em 0.0.0.0
    r_host = cliente_seguranca.post("/settings", json={"host": "0.0.0.0"})
    assert r_host.status_code == 400

    # 2. Path Traversal em rotas parametrizadas
    for caminho_malicioso in (
        "/audio/..%2F..%2Fetc%2Fpasswd",
        "/history/..%2Fsettings.json",
        "/chaves-groq/..%2Fcofre",
    ):
        resp_pt = cliente_seguranca.get(caminho_malicioso)
        assert resp_pt.status_code in (400, 404, 405)

    # Registro apontando fora de DIRETORIO_AUDIOS deve ser bloqueado (403)
    arquivo_externo = ambiente_isolado["diretorio_home"] / "segredo_externo.txt"
    arquivo_externo.write_text("nao ler", encoding="utf-8")
    history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(arquivo_externo),
        id_registro="reg-escape-01",
    )
    r_escape = cliente_seguranca.get("/audio/reg-escape-01")
    assert r_escape.status_code == 403

    # 3. Sanitização de XSS no apelido da chave Groq
    r_xss = cliente_seguranca.post(
        "/chaves-groq",
        json={
            "api_key": "gsk_teste_xss_apelido_1234567890",
            "label": "<script>alert(1)</script>Minha Conta",
        },
    )
    assert r_xss.status_code == 200
    apelido_salvo = r_xss.json()["chave"]["apelido"]
    assert "<" not in apelido_salvo and ">" not in apelido_salvo
    assert "Minha Conta" in apelido_salvo

    # 4. SQL injection na busca do histórico não vaza nem quebra query
    r_sqli = cliente_seguranca.get("/history", params={"query": "' OR 1=1; DROP TABLE transcriptions; --"})
    assert r_sqli.status_code == 200
    assert isinstance(r_sqli.json()["entries"], list)
    # Tabela continua íntegra
    assert cliente_seguranca.get("/history").status_code == 200

    # 5. Limite de tamanho de payload base64 em /transcribe (rejeita > 45 MB com HTTP 413)
    import main

    tamanho_original = main._TAMANHO_MAXIMO_BASE64_BYTES
    try:
        main._TAMANHO_MAXIMO_BASE64_BYTES = 100
        r_grande = cliente_seguranca.post(
            "/transcribe",
            json={"dataBase64": "A" * 200, "mimeType": "audio/wav"},
        )
        assert r_grande.status_code == 413
    finally:
        main._TAMANHO_MAXIMO_BASE64_BYTES = tamanho_original


def test_protecao_dns_rebinding_cross_port_redacao_segredos_e_validacao_rigida(
    cliente_seguranca: TestClient,
):
    """Cobre DNS Rebinding (Host), Sec-Fetch-Site, cross-port Origin, redação de Bearer/gsk_ e porta inválida."""
    from roteador_chaves_groq import RoteadorChavesGroq, redigir_segredos

    # 1. Bloqueio de DNS Rebinding via cabeçalho Host externo
    r_dns = cliente_seguranca.get("/status", headers={"Host": "atacante.example:8100"})
    assert r_dns.status_code == 403

    # 2. Bloqueio de requisição cross-site via Sec-Fetch-Site
    r_csrf = cliente_seguranca.post(
        "/chaves-groq/liberar-molho",
        headers={"Sec-Fetch-Site": "cross-site"},
        json={},
    )
    assert r_csrf.status_code == 403

    # 3. Bloqueio de origem loopback em outra porta local (ex.: dev server :3000)
    r_porta_outra = cliente_seguranca.get("/status", headers={"Origin": "http://127.0.0.1:3000"})
    assert r_porta_outra.status_code == 403

    # 4. Bloqueio de Content-Length acima do limite HTTP
    r_corpo_gigante = cliente_seguranca.post(
        "/settings",
        headers={"Content-Length": str(60 * 1024 * 1024)},
        json={},
    )
    assert r_corpo_gigante.status_code == 413

    # 5. Rejeição de porta fora da faixa segura (1024..65535)
    assert cliente_seguranca.post("/settings", json={"port": 80}).status_code in (400, 422)
    assert cliente_seguranca.post("/settings", json={"port": 99999}).status_code in (400, 422)

    # 6. Rejeição de chave API contendo caractere de controle (ex.: \x07 ou \r\n)
    r_ctrl = cliente_seguranca.post(
        "/chaves-groq",
        json={"api_key": "gsk_invalida\x07header_inject_123456"},
    )
    assert r_ctrl.status_code == 400

    # 7. Redação rigorosa de tokens Bearer e chaves gsk_ em mensagens de erro e estado persistido
    texto_vazado = "Erro httpx: Authorization: Bearer gsk_SUPERSECRETA_1234567890abcdef falhou"
    redigido = redigir_segredos(texto_vazado)
    assert "gsk_SUPERSECRETA_1234567890abcdef" not in redigido
    assert "Bearer ••••" in redigido

    texto_chave_solta = "Falha na chave gsk_OUTRASECRETA_abcdef1234567890 ao conectar"
    redigido_solto = redigir_segredos(texto_chave_solta)
    assert "gsk_OUTRASECRETA_abcdef1234567890" not in redigido_solto
    assert "gsk_••••" in redigido_solto

    roteador = RoteadorChavesGroq()
    id_ch = roteador.obter_chaves_candidatas()[0].id_chave
    roteador.registrar_erro(id_ch, texto_vazado, codigo_http=500)
    conteudo_estado = roteador._caminho_estado().read_text(encoding="utf-8")
    assert "gsk_SUPERSECRETA_1234567890abcdef" not in conteudo_estado
