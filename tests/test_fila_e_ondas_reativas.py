"""Testes das ondas FFT reais (efeito sanfona 440px) e da fila FIFO concorrente."""

import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np
import pytest
from AppKit import (
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSGraphicsContext,
    NSMakeRect,
)
from pynput import keyboard


def _renderizar_overlay(visao, largura: int = 440, altura: int = 220) -> NSBitmapImageRep:
    bitmap = (
        NSBitmapImageRep.alloc()
        .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, largura, altura, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
        )
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(ctx)
        visao.drawRect_(NSMakeRect(0.0, 0.0, float(largura), float(altura)))
        ctx.flushGraphics()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    return bitmap


def test_gravador_fft_real_zera_no_silencio_e_popula_bandas_na_fala():
    """Garante que silêncio mantém nivel_atual/bandas zeradas e fala real popula as 13 bandas FFT."""
    import recorder

    grav = recorder.GravadorAudio()
    grav._esta_gravando = True

    silencio = np.zeros((512, 1), dtype=np.int16)
    for _ in range(10):
        grav._retorno_audio(silencio, 512, None, None)

    assert grav.nivel_atual == 0.0
    assert all(b == 0.0 for b in grav.obter_bandas_voz())

    # Sinal vocal sintético (composto por 300 Hz + 900 Hz + 2100 Hz)
    eixo_t = np.arange(1024, dtype=np.float64) / 16000.0
    onda = (
        np.sin(2.0 * np.pi * 300.0 * eixo_t) * 6000.0
        + np.sin(2.0 * np.pi * 900.0 * eixo_t) * 5000.0
        + np.sin(2.0 * np.pi * 2100.0 * eixo_t) * 3500.0
    )
    bloco_fala = np.clip(onda, -32768, 32767).astype(np.int16).reshape(-1, 1)

    for _ in range(5):
        grav._retorno_audio(bloco_fala, 1024, None, None)

    bandas = grav.obter_bandas_voz()
    assert len(bandas) == recorder.NUMERO_BANDAS_VOZ
    assert grav.nivel_atual > 0.3
    assert any(b > 0.15 for b in bandas)

    # Retorna ao silêncio: deve recolher novamente
    for _ in range(25):
        grav._retorno_audio(silencio, 512, None, None)
    assert grav.nivel_atual < 0.05
    assert max(grav.obter_bandas_voz()) < 0.05


def test_overlay_efeito_sanfona_recolhe_no_silencio_e_expande_com_voz():
    """No silêncio, laterais ficam transparentes (só o centro); falando alto, abre até os lados."""
    import floating_overlay

    visao = floating_overlay.VisaoOverlayBrilhoDifuso.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, 440.0, 220.0)
    )
    visao.definir_estilo("sanfona_fft")
    visao.definir_modo_visual("listening")

    # 1. Silêncio absoluto: barras laterais (x=90 e x=350) devem estar invisíveis
    visao.atualizar_animacao(0.0, [0.0] * 13)
    bmp_silencio = _renderizar_overlay(visao, 440, 220)
    assert float(bmp_silencio.colorAtX_y_(220, 110).alphaComponent()) > 0.25
    assert float(bmp_silencio.colorAtX_y_(90, 110).alphaComponent()) == 0.0
    assert float(bmp_silencio.colorAtX_y_(350, 110).alphaComponent()) == 0.0

    # 2. Fala forte nas 13 bandas: efeito sanfona abre e acende pixels laterais em x≈90..350
    for _ in range(18):
        visao.atualizar_animacao(0.95, [0.92] * 13)
    bmp_fala = _renderizar_overlay(visao, 440, 220)

    # Varre faixa lateral esquerda (x=70..120) e direita (x=320..370)
    tem_branco_esquerda = any(
        float(bmp_fala.colorAtX_y_(px, 110).alphaComponent()) > 0.4 for px in range(70, 125)
    )
    tem_branco_direita = any(
        float(bmp_fala.colorAtX_y_(px, 110).alphaComponent()) > 0.4 for px in range(315, 370)
    )
    assert tem_branco_esquerda is True
    assert tem_branco_direita is True
    # Bordas extremas continuam 100% transparentes
    assert float(bmp_fala.colorAtX_y_(0, 110).alphaComponent()) == 0.0
    assert float(bmp_fala.colorAtX_y_(439, 110).alphaComponent()) == 0.0


def test_fila_fifo_concorrente_permite_gravar_enquanto_transcreve(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Permite gravar falas #2 e #3 imediatamente enquanto #1 ainda transcreve, inserindo em FIFO."""
    import active_app
    import config
    import daemon
    import inserter
    import recorder
    import rewriter
    import transcriber

    config.atualizar_configuracoes({"modo_acionamento": "alternar"})

    contador_gravacoes = {"n": 0}

    class GravadorFilaSim:
        def __init__(self):
            self.esta_gravando = False
            self.nivel_atual = 0.2
            self.ao_parar_automatico = None
            self.ao_salvar_fatia = None
            self._id = ""

        def obter_bandas_voz(self):
            return [0.2] * 13

        def iniciar(self, id_sessao=None):
            contador_gravacoes["n"] += 1
            self.esta_gravando = True
            self._id = f"fala_{contador_gravacoes['n']}"
            return True, "ok"

        def parar(self, caminho_destino=None, limpar_fatias=False):
            _ = limpar_fatias
            self.esta_gravando = False
            arq = ambiente_isolado["diretorio_audios"] / f"{self._id}.ogg"
            arq.write_bytes(b"OggS_fila")
            return {
                "ok": True,
                "path": str(arq),
                "duration_ms": 900,
                "is_silent": False,
                "chunks_paths": [],
            }

    grav_sim = GravadorFilaSim()
    monkeypatch.setattr(daemon, "gravador", grav_sim)
    monkeypatch.setattr(recorder, "gravador", grav_sim)

    liberar_primeira = threading.Event()
    primeira_iniciou = threading.Event()
    ordem_inserida: list[str] = []

    async def transcrever_lento(caminho_audio: Path, idioma: Optional[str] = None, **_kw):
        _ = idioma
        nome = Path(caminho_audio).stem
        if nome == "fala_1":
            primeira_iniciou.set()
            # Mantém a 1ª transcrição ocupada até que #2 e #3 sejam gravadas
            while not liberar_primeira.is_set():
                time.sleep(0.01)
        return {"ok": True, "text": nome, "provider": "groq", "took_ms": 15, "error": None}

    async def reescrever_eco(texto_bruto: str, **_kw):
        return {
            "ok": True,
            "text": texto_bruto,
            "tone": "verbatim",
            "grammar_fixed": False,
            "translated": False,
            "took_ms": 1,
        }

    monkeypatch.setattr(transcriber.transcritor, "transcrever", transcrever_lento)
    monkeypatch.setattr(rewriter.reescritor, "reescrever", reescrever_eco)
    monkeypatch.setattr(inserter.inseridor, "inserir_texto", lambda txt, metodo=None: ordem_inserida.append(txt) or True)
    monkeypatch.setattr(active_app, "obter_aplicativo_ativo", lambda: {"name": "Editor", "bundle_id": "", "pid": 1})
    monkeypatch.setattr(daemon, "obter_aplicativo_ativo", lambda: {"name": "Editor", "bundle_id": "", "pid": 1}, raising=False)
    monkeypatch.setattr(active_app, "possui_campo_texto_focado", lambda: (True, "Editor", "AXTextArea"))
    monkeypatch.setattr(daemon, "possui_campo_texto_focado", lambda: (True, "Editor", "AXTextArea"), raising=False)
    monkeypatch.setattr(active_app, "encontrar_editavel_focado", lambda: (True, "Editor", object()))
    monkeypatch.setattr(daemon, "encontrar_editavel_focado", lambda: (True, "Editor", object()), raising=False)

    servico = daemon.ServicoVoz()

    # Grava e envia fala_1 (vai ficar bloqueada transcrevendo)
    servico.ao_pressionar(keyboard.Key.alt)
    servico.ao_soltar(keyboard.Key.alt)
    servico.ao_pressionar(keyboard.Key.alt)
    servico.ao_soltar(keyboard.Key.alt)
    assert primeira_iniciou.wait(timeout=2.0) is True
    assert servico.esta_processando is True
    assert servico.tamanho_fila == 1

    # ENQUANTO fala_1 transcreve, usuário inicia e envia fala_2 e fala_3!
    for _ in range(2):
        servico.ao_pressionar(keyboard.Key.alt)
        servico.ao_soltar(keyboard.Key.alt)
        assert servico.esta_gravando is True
        servico.ao_pressionar(keyboard.Key.alt)
        servico.ao_soltar(keyboard.Key.alt)
        assert servico.esta_gravando is False

    assert servico.tamanho_fila == 3
    liberar_primeira.set()

    limite = time.monotonic() + 4.0
    while servico.esta_processando and time.monotonic() < limite:
        time.sleep(0.02)

    assert servico.esta_processando is False
    assert servico.tamanho_fila == 0
    assert ordem_inserida == ["fala_1", "fala_2", "fala_3"]
