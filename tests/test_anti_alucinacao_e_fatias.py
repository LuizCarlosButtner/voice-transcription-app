"""Testes da Fase 2: anti-alucinação em 3 camadas, slider de fatias (30s–5min) e VAD v2."""

import asyncio
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest


def test_detector_fala_real_rejeita_silencio_ventilador_e_cliques_teclado():
    """Camada 1: rejeita silêncio, zumbido grave, ventilador estacionário e cliques de teclado, aceitando fala."""
    from recorder import possui_fala_real

    taxa = 16000
    t = np.linspace(0.0, 2.0, taxa * 2, endpoint=False)

    # 1. Silêncio absoluto
    silencio = np.zeros(taxa * 2, dtype=np.int16)
    ok_sil, info_sil = possui_fala_real(silencio, taxa)
    assert ok_sil is False
    assert info_sil["ms_ativos"] == 0

    # 2. Zumbido grave de mesa/ar-condicionado (60Hz + 120Hz forte, pico ~2400 como nos áudios reais)
    zumbido_grave = (1400.0 * np.sin(2 * math.pi * 60.0 * t) + 900.0 * np.sin(2 * math.pi * 120.0 * t)).astype(
        np.int16
    )
    ok_zumb, _ = possui_fala_real(zumbido_grave, taxa)
    assert ok_zumb is False

    # 3. Ventilador estacionário em banda larga moderada (RMS vocal ~95)
    gerador = np.random.default_rng(42)
    ventilador = np.clip(gerador.normal(0.0, 85.0, taxa * 2), -32768, 32767).astype(np.int16)
    ok_vent, _ = possui_fala_real(ventilador, taxa)
    assert ok_vent is False

    # 4. Quatro cliques curtos de teclado (20ms cada) em silêncio -> picos altos, mas sem fala sustentada
    cliques = np.zeros(taxa * 2, dtype=np.int16)
    for pos_s in (0.3, 0.7, 1.1, 1.6):
        ini = int(pos_s * taxa)
        fim = ini + int(0.018 * taxa)  # 18ms (< 40ms)
        cliques[ini:fim] = 16000
    ok_cliq, _ = possui_fala_real(cliques, taxa)
    assert ok_cliq is False

    # 5. Fala humana simulada (formantes 450Hz + 1200Hz modulados em sílabas sobre zumbido grave)
    fala = zumbido_grave.astype(np.float32).copy()
    for ini_s, fim_s in ((0.2, 0.55), (0.75, 1.2), (1.35, 1.7)):
        i0, i1 = int(ini_s * taxa), int(fim_s * taxa)
        ts = np.linspace(0.0, fim_s - ini_s, i1 - i0, endpoint=False)
        fala[i0:i1] += 2200.0 * np.sin(2 * math.pi * 550.0 * ts) + 1200.0 * np.sin(
            2 * math.pi * 1450.0 * ts
        )
    ok_fala, info_fala = possui_fala_real(np.clip(fala, -32768, 32767).astype(np.int16), taxa)
    assert ok_fala is True
    assert info_fala["ms_ativos"] >= 300


def test_groq_verbose_json_filtra_no_speech_prob_e_faz_fallback_json(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Camada 2: `verbose_json` descarta segmentos com `no_speech_prob` alta e cai em `json` se receber 400."""
    import providers.groq as mod_groq
    import recorder
    from providers.groq import ProvedorGroqSTT

    caminho_ogg = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, ambiente_isolado["diretorio_audios"] / "verbose_teste.ogg"
    )

    formatos_enviados: list[str] = []

    class RespSim:
        def __init__(self, code: int, payload: dict[str, Any]):
            self.status_code = code
            self._payload = payload
            self.headers: dict[str, str] = {}
            self.text = str(payload)

        def json(self):
            return self._payload

    class ClienteVerbose:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, _url, data=None, **_kw):
            fmt = (data or {}).get("response_format", "")
            formatos_enviados.append(fmt)
            return RespSim(
                200,
                {
                    "text": "E aí Olá pessoal",
                    "segments": [
                        {"text": "E aí", "no_speech_prob": 0.89, "avg_logprob": -1.2, "compression_ratio": 1.0},
                        {"text": "Olá pessoal", "no_speech_prob": 0.04, "avg_logprob": -0.22, "compression_ratio": 1.1},
                    ],
                },
            )

    monkeypatch.setattr(mod_groq.httpx, "AsyncClient", ClienteVerbose)
    prov = ProvedorGroqSTT(chave_api="gsk_teste_verbose_1234567890abcd")
    res = asyncio.run(prov.transcrever(caminho_ogg, idioma="pt"))
    assert res["ok"] is True
    assert formatos_enviados == ["verbose_json"]
    assert res["text"] == "Olá pessoal"
    assert res["segmentos_descartados"] == 1

    # Fallback transparente de verbose_json -> json quando API retorna 400
    formatos_enviados.clear()

    class ClienteFallbackJson(ClienteVerbose):
        async def post(self, _url, data=None, **_kw):
            fmt = (data or {}).get("response_format", "")
            formatos_enviados.append(fmt)
            if fmt == "verbose_json":
                return RespSim(400, {"error": "unsupported response_format"})
            return RespSim(200, {"text": "Transcrito em json simples"})

    monkeypatch.setattr(mod_groq.httpx, "AsyncClient", ClienteFallbackJson)
    res_fb = asyncio.run(prov.transcrever(caminho_ogg, idioma="pt", max_tentativas=2))
    assert res_fb["ok"] is True
    assert formatos_enviados == ["verbose_json", "json"]
    assert res_fb["text"] == "Transcrito em json simples"


def test_filtro_pos_stt_descarta_alucinacoes_e_preserva_fala_legitima():
    """Camada 3: descarta música/som/YouTube e 'E aí' em silêncio, preservando fala legítima."""
    from transcriber import filtrar_alucinacao_whisper

    for texto_fantasma in (
        "[MÚSICA DE FUNDO]",
        "[Som de futebol]",
        "♪ ♪",
        "Obrigado por assistir!",
        "Inscreva-se no canal.",
        "Legendas pela comunidade Amara.org",
    ):
        limpo, descartado = filtrar_alucinacao_whisper(texto_fantasma)
        assert limpo == ""
        assert descartado is True

    # "E aí" em silêncio (no_speech_prob alta ou áudio curto com baixa energia vocal) -> descartado
    limpo_sil, desc_sil = filtrar_alucinacao_whisper("E aí", no_speech_prob=0.62, duracao_ms=900)
    assert limpo_sil == "" and desc_sil is True

    limpo_fraco, desc_fraco = filtrar_alucinacao_whisper("E aí", duracao_ms=1100, rms_vocal_max=110.0)
    assert limpo_fraco == "" and desc_fraco is True

    # "E aí" dito claramente com energia vocal real e no_speech_prob baixa -> preservado!
    limpo_real, desc_real = filtrar_alucinacao_whisper("E aí", no_speech_prob=0.05, duracao_ms=900, rms_vocal_max=480.0)
    assert limpo_real == "E aí" and desc_real is False

    # Frase real com marcador de som no meio -> remove apenas o marcador e mantém a frase
    limpo_misto, desc_misto = filtrar_alucinacao_whisper("[MÚSICA] Vamos começar a reunião agora.")
    assert limpo_misto == "Vamos começar a reunião agora." and desc_misto is False


def test_slider_fatias_configuravel_30s_a_5min_desligar_e_religar_em_1min(
    ambiente_isolado: dict[str, Path],
):
    """Valida padrão 60s, arrastar para 0 desliga fatiamento, religar volta para 60s e sincroniza início."""
    import config

    _ = ambiente_isolado
    inicial = config.obter_configuracoes()
    assert inicial.backup_fatias_ativo is True
    assert inicial.duracao_fatia_segundos == 60
    assert inicial.inicio_fatias_segundos == 60

    # Ajusta para 3 minutos (180s) -> sincroniza início para 180s
    atualizado_3m = config.atualizar_configuracoes({"chunk_seconds": 180})
    assert atualizado_3m.backup_fatias_ativo is True
    assert atualizado_3m.duracao_fatia_segundos == 180
    assert atualizado_3m.inicio_fatias_segundos == 180

    # Arrasta abaixo de 30s (envia 0) -> desliga o fatiamento automaticamente
    desligado = config.atualizar_configuracoes({"chunk_seconds": 0})
    assert desligado.backup_fatias_ativo is False
    assert desligado.duracao_fatia_segundos == 60

    # Religa o switch -> inicia automaticamente no padrão de 1 minuto (60s)
    religado = config.atualizar_configuracoes({"chunk_backup_enabled": True})
    assert religado.backup_fatias_ativo is True
    assert religado.duracao_fatia_segundos == 60
    assert religado.inicio_fatias_segundos == 60


def test_vad_v2_detecta_pausa_mesmo_com_zumbido_grave_de_ambiente():
    """VAD v2 ignora zumbido grave (<200Hz) e corta exatamente na pausa natural entre palavras."""
    from recorder import encontrar_ponto_corte_pausa

    taxa = 16000
    t = np.linspace(0.0, 6.0, taxa * 6, endpoint=False)
    # Zumbido grave constante de 100Hz + 150Hz que antes cegava o VAD v1
    sinal = 1200.0 * np.sin(2 * math.pi * 100.0 * t) + 600.0 * np.sin(2 * math.pi * 150.0 * t)
    # Fala de 0.0s..3.2s e 4.0s..6.0s, deixando pausa real entre 3.2s e 4.0s
    for ini_s, fim_s in ((0.0, 3.2), (4.0, 6.0)):
        i0, i1 = int(ini_s * taxa), int(fim_s * taxa)
        ts = np.linspace(0.0, fim_s - ini_s, i1 - i0, endpoint=False)
        sinal[i0:i1] += 2600.0 * np.sin(2 * math.pi * 680.0 * ts)

    ponto = encontrar_ponto_corte_pausa(np.clip(sinal, -32768, 32767).astype(np.int16), taxa)
    assert ponto is not None
    ponto_s = ponto / float(taxa)
    assert 3.15 <= ponto_s <= 4.05, f"Corte fora da pausa esperada (3.2–4.0s): {ponto_s:.2f}s"
