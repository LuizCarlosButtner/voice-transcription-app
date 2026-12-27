"""Testes da cascata STT (3 tentativas por nível + cooldown 429) e deduplicação de overlap ±1s."""

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest


def test_mesclar_trechos_sobrepostos_remove_repeticao_e_preserva_pontuacao():
    """Valida deduplicação na fronteira de ±1s com acentos, pontuação e pequena variação."""
    from transcriber import mesclar_trechos_sobrepostos

    texto_a = "A gente precisa dividir a gravação em blocos de trinta segundos,"
    texto_b = "em blocos de 30 segundos, com sobreposição para não perder nenhuma frase."
    mesclado = mesclar_trechos_sobrepostos(texto_a, texto_b)
    assert "blocos de trinta segundos" in mesclado
    assert mesclado.count("blocos de") == 1
    assert "nenhuma frase." in mesclado

    # Sem sobreposição: concatena normalmente com espaço
    sem_overlap = mesclar_trechos_sobrepostos("Primeira frase completa.", "Segunda frase nova.")
    assert sem_overlap == "Primeira frase completa. Segunda frase nova."

    # 100% sobreposto com 1 palavra longa idêntica
    fronteira_unica = mesclar_trechos_sobrepostos(
        "Configuração realizada perfeitamente.",
        "perfeitamente agora podemos continuar.",
    )
    assert fronteira_unica.count("perfeitamente") == 1
    assert "agora podemos continuar." in fronteira_unica


def test_cascata_stt_cota_429_desce_para_local_e_ativa_cooldown(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Simula HTTP 429 na Groq -> 3 tentativas falhas no Apple Speech -> sucesso no Whisper local."""
    import config
    import recorder
    import transcriber

    _ = ambiente_isolado
    config.atualizar_configuracoes({"tentativas_por_provedor": 3})

    caminho_fatia_0 = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "fatia_0.ogg"
    )
    caminho_fatia_1 = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "fatia_1.ogg"
    )

    chamadas: dict[str, int] = {"groq": 0, "apple_speech": 0, "whisper_local": 0}

    class ProvedorGroqCota:
        nome = "groq"

        async def transcrever(self, *_a, **_kw) -> dict[str, Any]:
            chamadas["groq"] += 1
            return {
                "ok": False,
                "text": "",
                "provider": "groq",
                "took_ms": 50,
                "cota_esgotada": True,
                "cooldown_segundos": 180.0,
                "error": "HTTP 429 cota esgotada",
            }

    class ProvedorAppleInstavel:
        nome = "apple_speech"

        def esta_disponivel(self, idioma: str = "pt") -> bool:
            _ = idioma
            return True

        async def transcrever(self, *_a, **_kw) -> dict[str, Any]:
            chamadas["apple_speech"] += 1
            return {
                "ok": False,
                "text": "",
                "provider": "apple_speech",
                "took_ms": 30,
                "error": "Falha transitória simulada",
            }

    class ProvedorWhisperOk:
        nome = "whisper_local"

        def esta_disponivel(self) -> bool:
            return True

        async def transcrever(self, caminho_audio: Path, **_kw) -> dict[str, Any]:
            chamadas["whisper_local"] += 1
            if "fatia_0" in str(caminho_audio):
                return {
                    "ok": True,
                    "text": "Olá mundo gravado localmente sem perder nada",
                    "provider": "whisper_local:small-q5_1",
                    "took_ms": 200,
                    "error": None,
                }
            return {
                "ok": True,
                "text": "sem perder nada e com continuidade total.",
                "provider": "whisper_local:small-q5_1",
                "took_ms": 180,
                "error": None,
            }

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(
        gestor,
        "_provedores",
        {
            "groq": ProvedorGroqCota(),
            "apple_speech": ProvedorAppleInstavel(),
            "whisper_local": ProvedorWhisperOk(),
        },
    )

    progressos: list[tuple[int, int, str]] = []
    resultado = asyncio.run(
        gestor.transcrever_fatias(
            [caminho_fatia_0, caminho_fatia_1],
            idioma="pt",
            ao_progredir=lambda p, t, prov: progressos.append((p, t, prov)),
        )
    )

    assert resultado["ok"] is True
    assert resultado["provider"] == "whisper_local:small-q5_1"
    assert resultado["text"] == "Olá mundo gravado localmente sem perder nada e com continuidade total."
    # Groq falhou com cota_esgotada na fatia 0 e entrou em cooldown -> pulada na fatia 1!
    assert chamadas["groq"] == 1
    # Apple Speech tentou 3 vezes por fatia (2 * 3 = 6) antes de descer para whisper_local
    assert chamadas["apple_speech"] == 6
    assert chamadas["whisper_local"] == 2
    assert gestor.provedor_em_cooldown("groq") is True
    assert len(progressos) >= 2


def test_dropoff_no_meio_de_quatro_fatias_groq_para_whisper_local(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Em 4 fatias de 30s, Groq transcreve 1 e 2, dá 429 na 3, e Whisper local conclui 3 e 4."""
    import config
    import recorder
    import transcriber

    config.atualizar_configuracoes({"tentativas_por_provedor": 2})

    fatias = [
        recorder.salvar_arquivo_audio(
            onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / f"bloco_{idx}.ogg"
        )
        for idx in range(4)
    ]

    registro_execucoes: list[tuple[str, str]] = []

    class ProvedorGroqCaiNaTerceira:
        nome = "groq"

        async def transcrever(self, caminho_audio: Path, **_kw) -> dict[str, Any]:
            nome_fatia = Path(caminho_audio).stem
            registro_execucoes.append(("groq", nome_fatia))
            if nome_fatia == "bloco_0":
                return {"ok": True, "text": "Primeiro bloco gravado pelo Groq", "provider": "groq", "took_ms": 20, "error": None}
            if nome_fatia == "bloco_1":
                return {"ok": True, "text": "segundo bloco também pelo Groq", "provider": "groq", "took_ms": 20, "error": None}
            return {
                "ok": False,
                "text": "",
                "provider": "groq",
                "took_ms": 15,
                "cota_esgotada": True,
                "cooldown_segundos": 120.0,
                "error": "HTTP 429 cota esgotada",
            }

    class ProvedorWhisperAssumeResto:
        nome = "whisper_local"

        def esta_disponivel(self) -> bool:
            return True

        async def transcrever(self, caminho_audio: Path, **_kw) -> dict[str, Any]:
            nome_fatia = Path(caminho_audio).stem
            registro_execucoes.append(("whisper_local", nome_fatia))
            if nome_fatia == "bloco_2":
                return {"ok": True, "text": "terceiro bloco assumido localmente", "provider": "whisper_local:small-q5_1", "took_ms": 120, "error": None}
            return {"ok": True, "text": "e quarto bloco fechado sem perda.", "provider": "whisper_local:small-q5_1", "took_ms": 110, "error": None}

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(
        gestor,
        "_provedores",
        {
            "groq": ProvedorGroqCaiNaTerceira(),
            "whisper_local": ProvedorWhisperAssumeResto(),
        },
    )

    resultado = asyncio.run(gestor.transcrever_fatias(fatias, idioma="pt"))
    assert resultado["ok"] is True
    assert "Primeiro bloco gravado pelo Groq" in resultado["text"]
    assert "segundo bloco também pelo Groq" in resultado["text"]
    assert "terceiro bloco assumido localmente" in resultado["text"]
    assert "e quarto bloco fechado sem perda." in resultado["text"]
    # Groq executou bloco_0, bloco_1 e falhou com 429 em bloco_2 -> pulada em bloco_3
    assert registro_execucoes == [
        ("groq", "bloco_0"),
        ("groq", "bloco_1"),
        ("groq", "bloco_2"),
        ("whisper_local", "bloco_2"),
        ("whisper_local", "bloco_3"),
    ]
    assert gestor.provedor_em_cooldown("groq") is True


def test_preservacao_texto_parcial_quando_segunda_fatia_falha(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Garante que se a fatia 2 falhar em todos os motores, o texto da fatia 1 é preservado."""
    import transcriber
    import recorder

    f0 = recorder.salvar_arquivo_audio(onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "p0.ogg")
    f1 = recorder.salvar_arquivo_audio(onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "p1.ogg")

    class ProvedorParcial:
        nome = "groq"

        async def transcrever(self, caminho_audio: Path, **_kw) -> dict[str, Any]:
            if "p0" in str(caminho_audio):
                return {"ok": True, "text": "Primeira parte salva.", "provider": "groq", "took_ms": 20, "error": None}
            return {"ok": False, "text": "", "provider": "groq", "took_ms": 20, "indisponivel": True, "error": "Erro total"}

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(gestor, "_provedores", {"groq": ProvedorParcial()})
    res = asyncio.run(gestor.transcrever_fatias([f0, f1], idioma="pt"))
    assert res["ok"] is False
    assert res["text_parcial"] == "Primeira parte salva."
    assert res["text"] == "Primeira parte salva."


def test_provedor_whisper_local_descobre_modelos_e_executa_cli(
    tmp_path: Path,
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Verifica se whisper-cli e os modelos GGML locais (incluindo small-q5_1) estão operacionais."""
    import os
    import pwd
    from providers import whisper_local
    from providers.whisper_local import (
        ProvedorWhisperLocal,
        listar_modelos_locais_disponiveis,
        localizar_binario_whisper,
        verificar_binario_operacional,
    )
    import recorder

    lar_real = Path(pwd.getpwuid(os.getuid()).pw_dir)
    monkeypatch.setattr(
        whisper_local,
        "_diretorios_busca_modelos",
        lambda: [
            lar_real / ".voice-transcription" / "models",
            lar_real / ".dsh" / "models" / "whisper",
            lar_real / "Library" / "Application Support" / "superwhisper",
            lar_real / "video-mcp" / "models",
        ],
    )
    monkeypatch.setattr(
        whisper_local,
        "localizar_binario_whisper",
        lambda: lar_real / ".local" / "bin" / "whisper-cli"
        if (lar_real / ".local" / "bin" / "whisper-cli").exists()
        else None,
    )

    binario = localizar_binario_whisper()
    if binario is None:
        binario = lar_real / ".local" / "bin" / "whisper-cli"
    if not binario.exists():
        pytest.skip("whisper-cli não instalado nesta máquina")

    ok_bin, detalhe_bin = verificar_binario_operacional()
    assert ok_bin is True, detalhe_bin

    modelos = listar_modelos_locais_disponiveis()
    assert len(modelos) >= 1
    assert any("ggml-" in nome for nome, _c in modelos)
    assert any("small-q5_1" in nome for nome, _c in modelos)

    # Smoke test real leve com modelo mais rápido (tiny) em 0.5s de áudio sintético
    modelo_tiny = [par for par in modelos if "tiny" in par[0]]
    if modelo_tiny:
        audio_curto = np.tile(onda_senoidal_fala, 2)
        caminho_ogg = recorder.salvar_arquivo_audio(
            audio_curto, tmp_path / "smoke_whisper.ogg"
        )
        provedor = ProvedorWhisperLocal(binario_whisper=binario, modelos_forcados=modelo_tiny)
        resultado = asyncio.run(provedor.transcrever(caminho_ogg, idioma="pt"))
        assert resultado["ok"] is True, resultado
        assert resultado["provider"].startswith("whisper_local:")
