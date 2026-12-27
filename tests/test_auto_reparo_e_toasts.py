"""Testes de auto-reparo da bateria de 7 etapas, auto-reinício anti-loop, toasts e caçador v2."""

from pathlib import Path

import ApplicationServices as AS
import pytest
from AppKit import (
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSGraphicsContext,
    NSMakeRect,
)


def _renderizar_offscreen(visao, largura: int, altura: int) -> NSBitmapImageRep:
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


def test_overlay_ondas_brancas_puras_gemini_sem_borda_e_toast_nativo():
    """Valida que o overlay renderiza barras brancas puras (#FFFFFF) em 440x220, bordas transparentes e toast."""
    import floating_overlay

    visao = floating_overlay.VisaoOverlayBrilhoDifuso.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, 440.0, 220.0)
    )
    visao.definir_estilo("sanfona_fft")
    visao.definir_modo_visual("listening")
    bandas_altas = [0.9] * 13
    for _ in range(5):
        assert visao.atualizar_animacao(0.9, bandas_altas) is True

    bitmap = _renderizar_offscreen(visao, 440, 220)
    cor_centro = bitmap.colorAtX_y_(220, 110)
    assert cor_centro is not None
    assert float(cor_centro.alphaComponent()) > 0.7
    # Deve ser branco puro (R, G e B elevados e equilibrados, sem vermelho dominante)
    assert float(cor_centro.redComponent()) > 0.85
    assert float(cor_centro.greenComponent()) > 0.85
    assert float(cor_centro.blueComponent()) > 0.85

    # Bordas rigorosamente transparentes (efeito PNG sem caixa)
    for px, py in ((0, 110), (439, 110), (220, 0), (220, 219)):
        assert float(bitmap.colorAtX_y_(px, py).alphaComponent()) == 0.0

    # Toast nativo em pilha/escadinha no canto superior direito
    import time

    visao_toast = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, floating_overlay.LARGURA_TOAST, floating_overlay.ALTURA_PILHA_TOASTS)
    )
    visao_toast.exibir(
        "Gravando áudio",
        "Destino: Chrome",
        tipo="gravando",
        duracao_segundos=2.8,
        chave_grupo="gravando",
    )
    visao_toast._itens[0]["instante_criacao"] = time.monotonic() - 0.5
    visao_toast._itens[0]["deslocamento_x"] = 0.0
    assert visao_toast.atualizar_animacao() is True
    bmp_toast = _renderizar_offscreen(
        visao_toast, int(floating_overlay.LARGURA_TOAST), int(floating_overlay.ALTURA_PILHA_TOASTS)
    )
    # Cartão mais recente fica no topo da pilha (y=28 na origem superior do bitmap)
    assert float(bmp_toast.colorAtX_y_(140, 28).alphaComponent()) > 0.6
    # Bolha posicionada à esquerda da pilha de toasts para evitar sobreposição
    quadro_toast = floating_overlay._obter_quadro_toast()
    quadro_bolha = floating_overlay._obter_quadro_bolha_recuperacao()
    assert float(quadro_bolha.origin.x + quadro_bolha.size.width) < float(quadro_toast.origin.x)


def test_cinco_estilos_overlay_sem_corte_nas_bordas():
    """Garante que os 5 estilos de ondas desenham no centro e mantêm bordas 100% transparentes."""
    import config
    import floating_overlay

    bandas_ativas = [0.85, 0.80, 0.72, 0.68, 0.62, 0.58, 0.55, 0.52, 0.48, 0.45, 0.42, 0.38, 0.35]
    for estilo in config.ESTILOS_OVERLAY_VALIDOS:
        visao = floating_overlay.VisaoOverlayBrilhoDifuso.alloc().initWithFrame_(
            NSMakeRect(0.0, 0.0, 440.0, 220.0)
        )
        visao.definir_estilo(estilo)
        visao.definir_modo_visual("listening")
        for _ in range(10):
            assert visao.atualizar_animacao(0.88, bandas_ativas) is True
        bmp = _renderizar_offscreen(visao, 440, 220)
        # Área central visível (cobre estilos com curvas/barras/cápsula)
        centro_visivel = any(
            float(bmp.colorAtX_y_(px, py).alphaComponent()) > 0.25
            for px in range(210, 231)
            for py in range(100, 121)
        )
        assert centro_visivel is True, f"Estilo '{estilo}' não renderizou pixels visíveis no centro"
        for bx, by in ((0, 110), (439, 110), (220, 0), (220, 219)):
            assert float(bmp.colorAtX_y_(bx, by).alphaComponent()) == 0.0, f"Corte na borda em '{estilo}'"


def test_pilha_escadinha_toasts_empilha_atualiza_e_respeita_unico_classico():
    """Valida empilhamento de 3 chaves, atualização in-place por chave e modo único clássico."""
    import floating_overlay

    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, floating_overlay.LARGURA_TOAST, floating_overlay.ALTURA_PILHA_TOASTS)
    )
    visao.definir_estilo("escadinha_gaveta")
    visao.exibir("Gravando áudio", "Destino: Chrome", tipo="gravando", chave_grupo="gravando")
    visao.exibir("Transcrevendo...", "Fatia 1/3", tipo="transcrevendo", persistente=True, chave_grupo="transcrevendo")
    visao.exibir("Texto inserido", "Ok", tipo="sucesso", chave_grupo="concluido_1")
    assert visao.quantidade_ativos() == 3

    # Mesma chave_grupo atualiza no lugar sem duplicar nem derrubar os demais
    visao.exibir("Transcrevendo...", "Fatia 2/3", tipo="transcrevendo", persistente=True, chave_grupo="transcrevendo")
    assert visao.quantidade_ativos() == 3
    item_trans = next(it for it in visao._itens if it["chave_grupo"] == "transcrevendo")
    assert item_trans["subtitulo"] == "Fatia 2/3"

    # Fechar uma chave específica inicia saída apenas dela
    visao.iniciar_saida("transcrevendo")
    assert visao.quantidade_ativos() == 2

    # Modo único clássico mantém apenas 1 toast visível
    visao.ocultar_imediato()
    visao.definir_estilo("unico_classico")
    visao.exibir("Primeiro", "", tipo="info", chave_grupo="a")
    visao.exibir("Segundo", "", tipo="info", chave_grupo="b")
    assert visao.quantidade_ativos() == 1


def test_bateria_auto_reparo_reexecuta_apos_falha_reparavel(monkeypatch: pytest.MonkeyPatch):
    """Se a 1ª bateria falhar no áudio, executa auto-reparo e roda a mesma bateria novamente."""
    import protocolo_inicializacao as mod_proto
    import recorder

    chamadas = {"sondagem": 0, "recriacao_escutador": 0}

    def autoteste_sequencial(servico_voz_ref=None, recarregar_audio=True, executar_teste_gravacao=True):
        _ = (servico_voz_ref, recarregar_audio, executar_teste_gravacao)
        chamadas["sondagem"] += 1
        ok_agora = chamadas["sondagem"] >= 2
        return {
            "ok": ok_agora,
            "etapas": {
                "armazenamento_banco": {"ok": True},
                "chaves_provedores": {"ok": True},
                "permissoes_macos": {"ok": True},
                "subsistema_audio": {"ok": ok_agora},
                "escutador_atalho": {"ok": True},
                "gravacao_real_teste": {"ok": ok_agora},
                "contingencia_stt_local": {"ok": True},
            },
        }

    class ServicoSim:
        def forcar_recriacao_escutador(self) -> bool:
            chamadas["recriacao_escutador"] += 1
            return True

    instancia = mod_proto.ProtocoloInicializacao()
    monkeypatch.setattr(instancia, "executar_autoteste", autoteste_sequencial)
    monkeypatch.setattr(recorder.gravador, "recarregar_dispositivos", lambda: True)
    monkeypatch.setattr(recorder.gravador, "_esta_gravando", False, raising=False)

    relatorio = instancia.executar_autoteste_com_auto_reparo(servico_voz_ref=ServicoSim())
    assert relatorio["ok"] is True
    assert relatorio["tentativas_bateria"] == 2
    assert relatorio["reparo_aplicado"] is True
    assert chamadas["sondagem"] == 2
    assert chamadas["recriacao_escutador"] == 1


def test_teto_anti_loop_auto_reinicio(ambiente_isolado: dict[str, Path]):
    """Garante no máximo 3 auto-reinícios dentro da janela de 5 minutos."""
    import daemon

    _ = ambiente_isolado
    servico = daemon.ServicoVoz()
    assert servico._pode_auto_reiniciar() is True
    assert servico._pode_auto_reiniciar() is True
    assert servico._pode_auto_reiniciar() is True
    assert servico._pode_auto_reiniciar() is False


def test_cacador_input_v2_prosemirror_e_penalizacao_sidebar(monkeypatch: pytest.MonkeyPatch):
    """Garante detecção de ProseMirror (contenteditable) e preferência sobre campo de busca lateral."""
    import active_app
    from input_hunter import calcular_pontuacao_relevancia

    quadro_janela = (0.0, 0.0, 1440.0, 900.0)
    pontos_busca_lateral = calcular_pontuacao_relevancia(
        papel="AXSearchField",
        quadro=(20.0, 140.0, 220.0, 32.0),
        quadro_janela=quadro_janela,
        dentro_area_web=True,
        descricao="Pesquisar conversas",
    )
    pontos_compositor_inferior = calcular_pontuacao_relevancia(
        papel="AXTextArea",
        quadro=(380.0, 760.0, 760.0, 80.0),
        quadro_janela=quadro_janela,
        dentro_area_web=True,
        descricao="Pergunte ao Gemini",
    )
    assert pontos_compositor_inferior > pontos_busca_lateral + 200.0

    # Simula div ProseMirror via AXDOMClassList
    class ElementoProseMirror:
        def __init__(self):
            self.atributos = {
                str(AS.kAXRoleAttribute): "AXGroup",
                "AXEnabled": True,
                "AXDOMClassList": ["ProseMirror", "chat-input"],
            }

    def copiar_sim(el, attr, _p=None):
        chave = str(attr)
        if chave in el.atributos:
            return 0, el.atributos[chave]
        return -25205, None

    monkeypatch.setattr(active_app.AS, "AXUIElementCopyAttributeValue", copiar_sim)
    assert active_app.eh_elemento_editavel(ElementoProseMirror()) is True


def test_reiniciar_servico_usa_launchctl_kickstart_e_fallback_open_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Garante reinício real via `launchctl kickstart -k` (launchd) e fallback `open -n` desacoplado."""
    import autostart

    chamadas_popen: list[tuple[list[str], dict]] = []

    def popen_simulado(comando, **kwargs):
        chamadas_popen.append((list(comando), dict(kwargs)))
        return object()

    monkeypatch.setattr(autostart.subprocess, "Popen", popen_simulado)

    # Caminho 1: sob LaunchAgent -> usa launchctl kickstart -k com start_new_session=True
    monkeypatch.setattr(autostart, "servico_launchd_carregado", lambda: True)
    modo_1 = autostart.disparar_reinicio_servico(8100)
    assert modo_1 == "launchd"
    cmd_1, kw_1 = chamadas_popen[-1]
    assert cmd_1[0:3] == ["launchctl", "kickstart", "-k"]
    assert autostart.ROTULO_AGENTE in cmd_1[3]
    assert kw_1.get("start_new_session") is True

    # Caminho 2: fora do launchd com pacote .app -> usa `open -n` em sessão desacoplada
    pacote_fake = tmp_path / "VoiceTranscription.app"
    pacote_fake.mkdir()
    monkeypatch.setattr(autostart, "servico_launchd_carregado", lambda: False)
    monkeypatch.setattr(autostart, "obter_pacote_app", lambda: pacote_fake)
    modo_2 = autostart.disparar_reinicio_servico(8100)
    assert modo_2 == "open_app"
    cmd_2, kw_2 = chamadas_popen[-1]
    assert cmd_2[0:2] == ["sh", "-c"]
    assert "open -n" in cmd_2[2]
    assert str(pacote_fake) in cmd_2[2]
    assert kw_2.get("start_new_session") is True
