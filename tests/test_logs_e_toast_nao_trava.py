"""Testes do sistema central de logs seguros, parser shell sem spam dotenv e prevenção de toast preso."""

import asyncio
import stat
import time
from pathlib import Path
from typing import Any

import pytest
from AppKit import NSMakeRect
from fastapi.testclient import TestClient


def test_logs_rotativos_chmod_0600_redacao_segredos_e_filtros_api(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Garante escrita em aplicativo.log (0600), zero vazamento de chaves, filtros e limpeza via API."""
    import active_app
    import daemon
    import main
    import protocolo_inicializacao as mod_proto
    import providers.whisper_local as mod_whisper
    import recorder
    import registrador_logs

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

    segredo = "gsk_SEGREDO_LOG_NAO_VAZAR_1234567890"
    registrador_logs.configurar_logging_aplicacao()
    registrador_logs.registrar_evento(
        "groq_stt",
        "teste_info",
        f"Chamada com Bearer {segredo}",
        nivel="INFO",
        chave="Conta Principal",
    )
    registrador_logs.registrar_evento(
        "daemon",
        "teste_erro",
        f"Falha simulada com {segredo}",
        nivel="ERROR",
        id_registro="abc-123",
    )

    caminho_log = registrador_logs.obter_caminho_arquivo_log()
    assert caminho_log.exists()
    assert (stat.S_IMODE(caminho_log.stat().st_mode) & 0o077) == 0
    conteudo_bruto = caminho_log.read_text(encoding="utf-8")
    assert segredo not in conteudo_bruto

    with TestClient(main.app) as cliente:
        r_todos = cliente.get("/logs?limit=100")
        assert r_todos.status_code == 200
        assert segredo not in r_todos.text

        r_erro = cliente.get("/logs?level=ERROR&module=daemon&query=abc-123")
        assert r_erro.status_code == 200
        linhas_erro = r_erro.json()["linhas"]
        assert len(linhas_erro) == 1
        assert linhas_erro[0]["nivel"] == "ERROR"
        assert "abc-123" in linhas_erro[0]["mensagem"]

        r_limpar = cliente.post("/logs/limpar")
        assert r_limpar.status_code == 200
        assert r_limpar.json()["ok"] is True
        r_pos = cliente.get("/logs?limit=50")
        assert r_pos.status_code == 200
        assert not any("abc-123" in it["mensagem"] for it in r_pos.json()["linhas"])


def test_excecao_no_fluxo_curto_limpa_toast_e_retorna_para_idle(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Regressão: se ocorrer erro inesperado, o toast persistente transcrevendo_{id} é fechado no finally."""
    import daemon
    import history
    import recorder
    import transcriber

    pasta = ambiente_isolado["diretorio_audios"]
    caminho_audio = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "erro_curto.ogg")
    id_reg = history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(caminho_audio), id_registro="reg_erro_curto"
    )

    async def stt_explode(*_a, **_kw):
        raise RuntimeError("Falha abrupta simulada")

    monkeypatch.setattr(transcriber.transcritor, "transcrever", stt_explode)

    toasts_ocultados: list[str] = []
    servico = daemon.ServicoVoz()
    servico.ao_ocultar_toast = lambda chave: toasts_ocultados.append(str(chave or ""))
    servico.ao_ocultar_toasts_por_tipo = lambda tipo: toasts_ocultados.append(f"TIPO:{tipo}")
    servico._itens_em_processamento = 1

    asyncio.run(
        servico._processar_fluxo_completo(
            id_registro=id_reg,
            caminho_audio=caminho_audio,
            duracao_ms=1200,
        )
    )
    assert f"transcrevendo_{id_reg}" in toasts_ocultados
    assert servico._estado_atual == "error"


def test_ordem_toast_e_limpeza_por_tipo_na_fila_fifo(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Garante que o toast é emitido antes do worker finalizar e que a fila recolhe toasts residuais."""
    import daemon
    import history
    import recorder
    import rewriter
    import transcriber

    pasta = ambiente_isolado["diretorio_audios"]
    audio_path = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "fifo_ok.ogg")
    id_reg = history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(audio_path), id_registro="reg_fifo_ok"
    )

    async def stt_rapido(*_a, **_kw) -> dict[str, Any]:
        return {"ok": True, "text": "Olá teste rápido", "provider": "groq", "took_ms": 10, "error": None}

    async def rw_rapido(texto_bruto: str, **_kw) -> dict[str, Any]:
        return {
            "ok": True,
            "text": texto_bruto,
            "tone": "verbatim",
            "grammar_fixed": False,
            "translated": False,
            "took_ms": 0,
            "fallback_used": False,
            "warning": None,
        }

    monkeypatch.setattr(transcriber.transcritor, "transcrever", stt_rapido)
    monkeypatch.setattr(rewriter.reescritor, "reescrever", rw_rapido)
    monkeypatch.setattr(
        recorder.gravador,
        "parar",
        lambda **_kw: {"ok": True, "path": str(audio_path), "duration_ms": 1800, "chunks_paths": [], "is_silent": False},
    )

    eventos_toast: list[str] = []
    servico = daemon.ServicoVoz()
    servico.ao_exibir_toast = lambda tit, _sub, _tipo, _dur=2.8, _pers=False, chave_grupo=None, **_kw: eventos_toast.append(
        f"EXIBIR:{chave_grupo or tit}"
    )
    servico.ao_ocultar_toast = lambda chave: eventos_toast.append(f"OCULTAR:{chave}")
    servico.ao_ocultar_toasts_por_tipo = lambda tipo: eventos_toast.append(f"OCULTAR_TIPO:{tipo}")
    monkeypatch.setattr(daemon, "encontrar_editavel_focado", lambda: (True, "Editor", None))
    monkeypatch.setattr(daemon.inseridor, "inserir_texto", lambda *_a, **_kw: True)

    servico._id_registro_atual = id_reg
    servico._caminho_audio_atual = audio_path
    servico._esta_gravando = True
    servico._executar_parada()
    servico._fila_transcricoes.join()

    idx_exibir = eventos_toast.index(f"EXIBIR:transcrevendo_{id_reg}")
    idx_ocultar = eventos_toast.index(f"OCULTAR:transcrevendo_{id_reg}")
    assert idx_exibir < idx_ocultar
    assert "OCULTAR_TIPO:transcrevendo" in eventos_toast
    assert servico._estado_atual == "idle"


def test_watchdog_toast_persistente_recolhe_apos_timeout_seguranca():
    """Nenhum toast persistente de transcrição pode ficar preso eternamente após timeout de segurança."""
    import floating_overlay

    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(floating_overlay.LARGURA_TOAST), float(floating_overlay.ALTURA_PILHA_TOASTS))
    )
    visao.exibir(
        "Transcrevendo áudio...",
        "Pode apertar Option para gravar outro",
        tipo="transcrevendo",
        persistente=True,
        chave_grupo="transcrevendo_zumbi",
        progresso_estimado_segundos=5.0,
    )
    visao._itens[0]["instante_criacao"] = (
        time.monotonic() - floating_overlay.TIMEOUT_SEGURANCA_TOAST_PERSISTENTE_SEGUNDOS - 5.0
    )
    visao.atualizar_animacao()
    assert visao._itens[0]["saindo"] is True
    assert visao._itens[0]["persistente"] is False

    # Também valida limpeza em lote por tipo
    visao.exibir("Outro", "Sub", tipo="transcrevendo", persistente=True, chave_grupo="t2")
    assert visao.iniciar_saida_por_tipo("transcrevendo") == 1


def test_parser_shell_config_extrai_export_sem_warning(tmp_path: Path, caplog):
    """Arquivos .zshrc com sintaxe shell avançada são lidos sem warnings do python-dotenv."""
    import config

    zshrc = tmp_path / ".zshrc"
    zshrc.write_text(
        'eval "$(/usr/local/bin/brew shellenv)"\n'
        "autoload -Uz compinit && compinit\n"
        'export GROQ_API_KEY="gsk_parser_shell_1234567890" # comentario\n'
        "export GROQ_API_KEY_2='gsk_parser_shell_2_abcdef1234'\n",
        encoding="utf-8",
    )
    with caplog.at_level("WARNING"):
        vars_lidas = config._ler_variaveis_arquivo_seguro(zshrc)

    assert vars_lidas.get("GROQ_API_KEY") == "gsk_parser_shell_1234567890"
    assert vars_lidas.get("GROQ_API_KEY_2") == "gsk_parser_shell_2_abcdef1234"
    assert not any("python-dotenv" in reg.message.lower() for reg in caplog.records)


def test_corte_inteligente_pausa_vad_e_fatiamento_60s_em_blocos_30s(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida detecção de vale de pausa (VAD) entre palavras e fatiamento 60s -> blocos de ~30s com overlap 1s."""
    import numpy as np
    import sounddevice as sd
    import config
    import recorder

    _ = ambiente_isolado
    taxa = 16000
    t_fala_a = np.linspace(0.0, 27.0, int(taxa * 27.0), endpoint=False)
    fala_a = (np.sin(2.0 * np.pi * 300.0 * t_fala_a) * 8000.0).astype(np.int16)
    pausa = np.zeros(int(taxa * 0.8), dtype=np.int16)  # 27.0s -> 27.8s
    t_fala_b = np.linspace(0.0, 2.2, int(taxa * 2.2), endpoint=False)
    fala_b = (np.sin(2.0 * np.pi * 300.0 * t_fala_b) * 8000.0).astype(np.int16)
    audio_30s = np.concatenate([fala_a, pausa, fala_b])

    # Busca nos últimos 6 segundos (24.0s -> 30.0s): pausa real está entre 3.0s e 3.8s desse recorte
    recorte_6s = audio_30s[int(taxa * 24.0) :]
    ponto = recorder.encontrar_ponto_corte_pausa(recorte_6s, taxa_amostragem=taxa)
    assert ponto is not None
    instante_corte_s = 24.0 + (ponto / float(taxa))
    assert 27.0 <= instante_corte_s <= 27.8

    # Em onda senoidal contínua uniforme (sem pausa), retorna None (mantém corte + overlap)
    assert recorder.encontrar_ponto_corte_pausa(fala_a[: int(taxa * 6.0)], taxa_amostragem=taxa) is None

    # Testa fatiamento com padrão inicio=60s, duracao=30s, overlap=1.0s
    config.atualizar_configuracoes(
        {
            "chunk_backup_enabled": True,
            "chunk_start_seconds": 60,
            "chunk_seconds": 30,
            "chunk_overlap_seconds": 1.0,
            "smart_pause_split_enabled": True,
            "smart_pause_search_window_seconds": 6.0,
        }
    )

    class FluxoMock:
        def __init__(self, **_kw):
            self.start = lambda: None
            self.stop = lambda: None
            self.close = lambda: None

    monkeypatch.setattr(recorder, "obter_status_microfone_macos", lambda: "Authorized")
    monkeypatch.setattr(recorder, "selecionar_dispositivo_entrada", lambda recarregar=False: 0)
    monkeypatch.setattr(sd, "InputStream", FluxoMock)

    grav = recorder.GravadorAudio()
    ok, _ = grav.iniciar(id_sessao="sessao_60s_vad")
    assert ok is True

    # Alimenta 62 segundos: primeiro bloco tem pausa em 27.4s, segundo continua até ~57-60s
    segundo_bloco = np.concatenate([audio_30s, np.zeros(int(taxa * 2.0), dtype=np.int16)])
    audio_62s = np.concatenate([audio_30s, segundo_bloco]).reshape(-1, 1)
    grav._retorno_audio(audio_62s, len(audio_62s), None, None)
    grav._verificar_gravacao_fatia()
    grav._fila_escrita_fatias.join()
    res_fim = grav.parar(limpar_fatias=False)
    assert res_fim["ok"] is True

    # Deve ter cortado em fatias de ~27-30s (e NÃO uma fatia gigante de 60s!)
    caminhos_fatias = [Path(p) for p in res_fim["chunks_paths"]]
    assert len(caminhos_fatias) >= 2
    import soundfile as sf

    dur_f0 = float(sf.info(str(caminhos_fatias[0])).duration)
    dur_f1 = float(sf.info(str(caminhos_fatias[1])).duration)
    assert 26.5 <= dur_f0 <= 28.5
    assert 26.5 <= dur_f1 <= 32.0
