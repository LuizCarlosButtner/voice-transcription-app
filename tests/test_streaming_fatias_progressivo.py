"""Testes de transcrição e inserção progressiva (streaming por fatias em tempo real)."""

import asyncio
from pathlib import Path
from typing import Any

import pytest


def test_extrair_delta_sobreposto_retorna_acumulado_e_apenas_trecho_inedito():
    """Garante deduplicação exata na fronteira ±1s devolvendo apenas o delta novo para colar."""
    from transcriber import extrair_delta_sobreposto

    acumulado_1, delta_1 = extrair_delta_sobreposto("", "Estou gravando o primeiro bloco de texto")
    assert acumulado_1 == "Estou gravando o primeiro bloco de texto"
    assert delta_1 == "Estou gravando o primeiro bloco de texto"

    acumulado_2, delta_2 = extrair_delta_sobreposto(
        acumulado_1,
        "primeiro bloco de texto e agora já estou na segunda parte.",
    )
    assert delta_2 == "e agora já estou na segunda parte."
    assert acumulado_2 == "Estou gravando o primeiro bloco de texto e agora já estou na segunda parte."

    # 100% repetido na fronteira -> delta vazio
    acumulado_3, delta_3 = extrair_delta_sobreposto(acumulado_2, "na segunda parte.")
    assert delta_3 == ""
    assert acumulado_3 == acumulado_2


def test_streaming_fatias_insere_progressivamente_em_ordem_fifo_e_consolida(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Simula gravação de 3 fatias: cada parte é transcrita, deduplicada e colada no input enquanto fala."""
    import config
    import daemon
    import history
    import recorder
    import rewriter
    import transcriber

    config.atualizar_configuracoes(
        {
            "progressive_transcription_enabled": True,
            "progressive_insertion_enabled": True,
            "progressive_rewrite_enabled": False,
            "chunk_toasts_mode": "individual",
            "native_toasts_enabled": True,
            "phrase_continuity_mode": "corte_seco",
        }
    )

    pasta = ambiente_isolado["diretorio_audios"]
    fatia_0 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "sess_stream_chunk_0.ogg")
    fatia_1 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "sess_stream_chunk_1.ogg")
    fatia_2 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "sess_stream_chunk_2.ogg")
    audio_final = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "sess_stream.ogg")

    id_sessao = history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(audio_final),
        id_registro="sess_stream",
        aplicativo_ativo="Editor",
        modo="alternar",
    )

    textos_por_fatia = {
        "sess_stream_chunk_0": "Primeiro trecho falado com calma",
        "sess_stream_chunk_1": "falado com calma e seguindo para o segundo trecho",
        "sess_stream_chunk_2": "para o segundo trecho fechando a gravação.",
    }
    chamadas_stt: list[str] = []
    trechos_inseridos: list[str] = []
    toasts_emitidos: list[tuple[str, str, str]] = []

    async def transcrever_fatia_sim(caminho_fatia: Path, **_kw) -> dict[str, Any]:
        stem = Path(caminho_fatia).stem
        chamadas_stt.append(stem)
        return {
            "ok": True,
            "text": textos_por_fatia[stem],
            "provider": "groq",
            "took_ms": 40,
            "error": None,
        }

    async def reescrever_pass(texto_bruto: str, **_kw) -> dict[str, Any]:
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

    monkeypatch.setattr(transcriber.transcritor, "transcrever_fatia_unica", transcrever_fatia_sim)
    monkeypatch.setattr(rewriter.reescritor, "reescrever", reescrever_pass)

    servico = daemon.ServicoVoz()
    monkeypatch.setattr(
        servico,
        "_inserir_trecho_no_campo",
        lambda texto, _cfg, **_kw: (trechos_inseridos.append(texto) or True, True),
    )
    servico.ao_exibir_toast = lambda tit, sub, tipo, *_a, **_kw: toasts_emitidos.append(
        (tit, sub, tipo)
    )

    conclusoes: list[tuple[str, bool]] = []
    servico.ao_concluir_transcricao = lambda txt, ok: conclusoes.append((txt, ok))

    sessao = daemon.SessaoStreamingFatias(
        id_sessao=id_sessao,
        servico_ref=servico,
        info_app={"name": "Editor"},
        idioma="pt",
        tom="verbatim",
        correcao_gramatical=False,
        deve_traduzir=False,
        inserir_progressivo=True,
        reescrever_por_fatia=False,
    )
    servico._sessoes_streaming[id_sessao] = sessao

    # Durante a gravação, fatias 0 e 1 chegam via callback do gravador
    servico._ao_salvar_fatia_em_disco(id_sessao, [fatia_0])
    servico._ao_salvar_fatia_em_disco(id_sessao, [fatia_0, fatia_1])

    # Ao parar, a fatia residual final (2) é enfileirada sem duplicar 0 e 1
    sessao.enfileirar_fatia(fatia_0)  # duplicada -> ignorada!
    sessao.enfileirar_fatia(fatia_2)
    sessao.finalizar_enfileiramento()

    asyncio.run(
        servico._processar_fluxo_completo(
            id_registro=id_sessao,
            caminho_audio=audio_final,
            duracao_ms=72000,
            arquivos_fatias=[str(fatia_0), str(fatia_1), str(fatia_2)],
            info_app_origem={"name": "Editor"},
        )
    )

    # Cada fatia transcrita exatamente 1 vez na ordem FIFO
    assert chamadas_stt == [
        "sess_stream_chunk_0",
        "sess_stream_chunk_1",
        "sess_stream_chunk_2",
    ]
    # Apenas os deltas inéditos foram inseridos no campo de texto (zero repetição!)
    assert trechos_inseridos == [
        "Primeiro trecho falado com calma",
        "e seguindo para o segundo trecho",
        "fechando a gravação.",
    ]
    # Registro consolidado no SQLite como sent com o texto completo
    reg = history.gerenciador_historico.obter_registro(id_sessao)
    assert reg is not None
    assert reg["status"] == "sent"
    assert reg["text_final"] == "Primeiro trecho falado com calma e seguindo para o segundo trecho fechando a gravação."
    # Toasts individuais emitidos para Parte 1, Parte 2 e Parte 3
    titulos = [t[0] for t in toasts_emitidos]
    assert any("parte 1" in t.lower() for t in titulos)
    assert any("parte 2" in t.lower() for t in titulos)
    assert any("parte 3" in t.lower() for t in titulos)
    # Recuperação pós-fala recebe o texto completo
    assert len(conclusoes) == 1
    assert conclusoes[0][1] is True
    assert "fechando a gravação." in conclusoes[0][0]


def test_streaming_com_insercao_no_final_e_cancelamento_esc(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida modo `insercao_progressiva_ativa=False` (cola tudo no final) e cancelamento limpo."""
    import config
    import daemon
    import history
    import recorder
    import rewriter
    import transcriber

    config.atualizar_configuracoes(
        {
            "progressive_transcription_enabled": True,
            "progressive_insertion_enabled": False,
            "progressive_rewrite_enabled": False,
        }
    )

    pasta = ambiente_isolado["diretorio_audios"]
    f0 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "s2_chunk_0.ogg")
    f1 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "s2_chunk_1.ogg")
    audio_s2 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "s2.ogg")

    history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(audio_s2), id_registro="s2", aplicativo_ativo="Notas"
    )

    async def stt_sim(caminho_fatia: Path, **_kw) -> dict[str, Any]:
        txt = "Bloco um pronto" if "chunk_0" in str(caminho_fatia) else "Bloco dois pronto."
        return {"ok": True, "text": txt, "provider": "groq", "took_ms": 20, "error": None}

    async def rw_sim(texto_bruto: str, **_kw) -> dict[str, Any]:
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

    monkeypatch.setattr(transcriber.transcritor, "transcrever_fatia_unica", stt_sim)
    monkeypatch.setattr(rewriter.reescritor, "reescrever", rw_sim)

    insercoes: list[str] = []
    servico = daemon.ServicoVoz()
    monkeypatch.setattr(
        servico,
        "_inserir_trecho_no_campo",
        lambda texto, _cfg, **_kw: (insercoes.append(texto) or True, True),
    )

    sessao = daemon.SessaoStreamingFatias(
        id_sessao="s2",
        servico_ref=servico,
        info_app={"name": "Notas"},
        idioma="pt",
        tom="verbatim",
        correcao_gramatical=False,
        deve_traduzir=False,
        inserir_progressivo=False,
        reescrever_por_fatia=False,
    )
    servico._sessoes_streaming["s2"] = sessao
    sessao.enfileirar_fatia(f0)
    sessao.enfileirar_fatia(f1)
    sessao.finalizar_enfileiramento()

    asyncio.run(
        servico._processar_fluxo_completo(
            id_registro="s2",
            caminho_audio=audio_s2,
            duracao_ms=61000,
            arquivos_fatias=[str(f0), str(f1)],
        )
    )
    # Só houve 1 inserção consolidada no final com o texto inteiro
    assert insercoes == ["Bloco um pronto Bloco dois pronto."]

    # Teste rápido de cancelamento: não permite enfileirar novas fatias após cancelar
    sessao_canc = daemon.SessaoStreamingFatias(
        id_sessao="s3",
        servico_ref=servico,
        info_app={},
        idioma="pt",
        tom="verbatim",
        correcao_gramatical=False,
        deve_traduzir=False,
        inserir_progressivo=True,
        reescrever_por_fatia=False,
    )
    sessao_canc.cancelar()
    assert sessao_canc.enfileirar_fatia(f0) is False


def test_extrair_delta_sobreposto_ancora_final_e_pontuacao_isolada():
    """Garante que sobreposição só corta âncora na última palavra e não gera pontuação isolada."""
    from transcriber import extrair_delta_sobreposto

    # Não deve engolir "praia" ao encontrar "eu vou na" no meio sem coincidir com a última palavra ("casa")
    acumulado, delta = extrair_delta_sobreposto("eu vou na casa", "eu vou na praia hoje")
    assert delta == "eu vou na praia hoje"
    assert acumulado == "eu vou na casa eu vou na praia hoje"

    # Quando toda a frase se repete mas sobra apenas pontuação solta, retorna delta vazio
    acumulado_p, delta_p = extrair_delta_sobreposto("ola mundo bonito", "mundo bonito.")
    assert delta_p == ""
    assert acumulado_p == "ola mundo bonito"


def test_streaming_preserva_ordem_exata_quando_foco_cai_e_retorna(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Se a fatia 0 perde foco momentaneamente, ela fica na fila e entra ANTES da fatia 1 ao recuperar foco."""
    import config
    import daemon
    import history
    import recorder
    import rewriter
    import transcriber

    config.atualizar_configuracoes(
        {
            "progressive_transcription_enabled": True,
            "progressive_insertion_enabled": True,
            "progressive_rewrite_enabled": False,
            "phrase_continuity_mode": "corte_seco",
        }
    )

    pasta = ambiente_isolado["diretorio_audios"]
    f0 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "foco_chunk_0.ogg")
    f1 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "foco_chunk_1.ogg")
    f2 = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "foco_chunk_2.ogg")
    audio_foco = recorder.salvar_arquivo_audio(onda_senoidal_fala, pasta / "foco.ogg")

    history.gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(audio_foco), id_registro="foco", aplicativo_ativo="Editor"
    )

    textos = {
        "foco_chunk_0": "Bloco zero",
        "foco_chunk_1": "Bloco um",
        "foco_chunk_2": "Bloco dois",
    }

    async def stt_foco(caminho_fatia: Path, **_kw) -> dict[str, Any]:
        return {
            "ok": True,
            "text": textos[Path(caminho_fatia).stem],
            "provider": "groq",
            "took_ms": 15,
            "error": None,
        }

    async def rw_foco(texto_bruto: str, **_kw) -> dict[str, Any]:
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

    monkeypatch.setattr(transcriber.transcritor, "transcrever_fatia_unica", stt_foco)
    monkeypatch.setattr(rewriter.reescritor, "reescrever", rw_foco)

    tentativa = {"n": 0}
    inseridos: list[str] = []

    def inserir_com_queda_foco(texto: str, _cfg, **_kw):
        tentativa["n"] += 1
        if tentativa["n"] == 1:
            # 1ª fatia encontra campo sem foco -> devolve False para ficar pendente
            return (False, False)
        inseridos.append(texto)
        return (True, True)

    servico = daemon.ServicoVoz()
    monkeypatch.setattr(servico, "_inserir_trecho_no_campo", inserir_com_queda_foco)

    sessao = daemon.SessaoStreamingFatias(
        id_sessao="foco",
        servico_ref=servico,
        info_app={"name": "Editor"},
        idioma="pt",
        tom="verbatim",
        correcao_gramatical=False,
        deve_traduzir=False,
        inserir_progressivo=True,
        reescrever_por_fatia=False,
    )
    servico._sessoes_streaming["foco"] = sessao
    sessao.enfileirar_fatia(f0)
    sessao.enfileirar_fatia(f1)
    sessao.enfileirar_fatia(f2)
    sessao.finalizar_enfileiramento()

    asyncio.run(
        servico._processar_fluxo_completo(
            id_registro="foco",
            caminho_audio=audio_foco,
            duracao_ms=70000,
            arquivos_fatias=[str(f0), str(f1), str(f2)],
        )
    )

    # Na 2ª chamada, Bloco zero foi drenado ANTES de Bloco um, mantendo ordem estrita!
    assert inseridos == ["Bloco zero Bloco um", "Bloco dois"]
    reg = history.gerenciador_historico.obter_registro("foco")
    assert reg is not None
    assert reg["status"] == "sent"
    assert reg["text_final"] == "Bloco zero Bloco um Bloco dois"
