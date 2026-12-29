"""Testes dos toasts repaginados (prédio 5+, barra semáforo 0-30-70-100%, gaveta sem explosão, clique)."""

import time
from pathlib import Path

import pytest
from AppKit import (
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSGraphicsContext,
    NSMakePoint,
    NSMakeRect,
)
from fastapi.testclient import TestClient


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


def test_cores_semaforo_e_renderizacao_cinco_toasts_em_predio_sem_explosao():
    """Valida faixas Verde (0-30%), Amarelo (30-70%), Vermelho (70-100%), pilha de 5 cards e saída na gaveta."""
    import floating_overlay

    # 1. Valida função pura de cor semáforo
    r_v, g_v, b_v = floating_overlay.calcular_cor_progresso_toast(0.15, "semaforo")
    assert g_v > r_v and g_v > b_v  # Verde dominante

    r_a, g_a, b_a = floating_overlay.calcular_cor_progresso_toast(0.50, "semaforo")
    assert r_a > 0.85 and g_a > 0.50 and b_a < 0.20  # Amarelo/âmbar

    r_r, g_r, b_r = floating_overlay.calcular_cor_progresso_toast(0.85, "semaforo")
    assert r_r > 0.85 and g_r < 0.35 and b_r < 0.35  # Vermelho

    # 2. Empilha 5 toasts simultâneos (5 partes = 5 notificações no prédio)
    altura_5 = int(floating_overlay.ALTURA_PILHA_TOASTS)
    largura = int(floating_overlay.LARGURA_TOAST)
    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(largura), float(altura_5))
    )
    visao.definir_estilo("escadinha_gaveta")
    visao.definir_preferencias_progresso(tema_cor="semaforo", barra_ativa=True, max_visiveis=5)

    for idx, prog in enumerate((0.15, 0.50, 0.85, 0.20, 0.60), start=1):
        visao.exibir(
            f"Parte {idx}/5",
            "Transcrevendo áudio...",
            tipo="transcrevendo",
            persistente=True,
            chave_grupo=f"parte_{idx}",
            progresso=prog,
        )

    assert visao.quantidade_ativos() == 5

    # Posiciona todos completamente dentro da tela para inspecionar pixels do preenchimento
    for pos, item in enumerate(visao._itens):
        item["instante_criacao"] = time.monotonic() - 1.0
        item["deslocamento_x"] = 0.0
        item["deslocamento_y"] = pos * (floating_overlay.ALTURA_TOAST + floating_overlay.ESPACAMENTO_TOAST)

    # Renderiza offscreen e verifica cor real no card vermelho (parte_3 está no índice 2, progresso 85%)
    bmp = _renderizar_offscreen(visao, largura, altura_5)
    # No bitmap com origem superior: card índice 2 (0-based do topo) começa em y ≈ 4 + 2*(62+8) = 144, base em ~200
    cor_barra_base_card3 = bmp.colorAtX_y_(60, 198)
    assert cor_barra_base_card3 is not None
    assert float(cor_barra_base_card3.redComponent()) > float(cor_barra_base_card3.greenComponent()) * 1.4

    # 3. Saída: recuo sutil para esquerda (0-60ms) seguido de disparo para a gaveta pela direita (>60ms)
    visao.iniciar_saida("parte_5")
    item_saindo = next(it for it in visao._itens if it["chave_grupo"] == "parte_5")
    assert item_saindo["saindo"] is True
    assert "estourando" not in item_saindo
    item_saindo["instante_saida"] = time.monotonic() - 0.03  # 30ms: meio do recuo à esquerda
    visao.atualizar_animacao()
    assert item_saindo["deslocamento_x"] < 0.0
    item_saindo["instante_saida"] = time.monotonic() - 0.14  # 140ms: voando para a gaveta à direita
    visao.atualizar_animacao()
    assert item_saindo["deslocamento_x"] > 20.0


def test_toast_recuperacao_clicavel_e_alternancia_toast_vs_bolha(
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida clique direto no toast de recuperação e os 4 formatos (toast, bolha, ambos, desativada)."""
    import config
    import floating_overlay
    import status_icon

    # 1. Clique direto na VisaoToastNotificacao dispara callback e recolhe para gaveta
    altura = int(floating_overlay.ALTURA_PILHA_TOASTS)
    largura = int(floating_overlay.LARGURA_TOAST)
    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(largura), float(altura))
    )
    clicado = {"ok": False}

    def ao_clicar_sim() -> None:
        clicado["ok"] = True

    visao.exibir(
        "Clique para copiar (Cmd+V)",
        "Texto pronto",
        tipo="recuperacao",
        duracao_segundos=40.0,
        chave_grupo="rec_teste",
        progresso_automatico_tempo=True,
        ao_clicar=ao_clicar_sim,
    )
    assert visao.possui_item_clicavel() is True
    visao._itens[0]["deslocamento_x"] = 0.0
    visao._itens[0]["deslocamento_y"] = 0.0

    # Simula clique no centro do card do topo (em coordenadas AppKit com origem na base)
    y_centro_topo = float(altura) - floating_overlay.ALTURA_TOAST * 0.5 - 4.0

    class EventoCliqueSim:
        def locationInWindow(self):
            return NSMakePoint(120.0, y_centro_topo)

    monkeypatch.setattr(visao, "convertPoint_fromView_", lambda pt, _v: pt)
    visao.mouseDown_(EventoCliqueSim())
    time.sleep(0.08)
    assert clicado["ok"] is True
    assert visao._itens[0]["saindo"] is True
    assert visao.possui_item_clicavel() is False

    # 2. Alternância configurável na bandeja (toast vs bolha vs ambos vs desativada)
    chamadas = {"toast": 0, "bolha": 0}
    monkeypatch.setattr(floating_overlay.overlay_flutuante, "iniciar", lambda: None)
    monkeypatch.setattr(floating_overlay.overlay_flutuante, "ocultar", lambda: None)
    monkeypatch.setattr(floating_overlay.overlay_flutuante, "parar", lambda: None)
    monkeypatch.setattr(
        floating_overlay.overlay_flutuante,
        "exibir_toast",
        lambda *_a, **_kw: chamadas.__setitem__("toast", chamadas["toast"] + 1),
    )
    monkeypatch.setattr(
        floating_overlay.overlay_flutuante,
        "exibir_bolha_recuperacao",
        lambda *_a, **_kw: chamadas.__setitem__("bolha", chamadas["bolha"] + 1),
    )

    monkeypatch.setattr(
        status_icon,
        "_despachar_para_thread_principal",
        lambda fn, *a, **kw: fn(*a, **kw),
    )

    bandeja = status_icon.criar_app_bandeja(servico_ref=None)
    try:
        # Formato 'toast' (padrão) -> somente toast, sem bolha
        config.atualizar_configuracoes({"recovery_notification_format": "toast"})
        bandeja.ao_concluir_transcricao_servico("Olá mundo", True)
        assert chamadas == {"toast": 1, "bolha": 0}

        # Formato 'bolha' -> somente bolha
        config.atualizar_configuracoes({"recovery_notification_format": "bolha"})
        bandeja.ao_concluir_transcricao_servico("Olá mundo", True)
        assert chamadas == {"toast": 1, "bolha": 1}

        # Formato 'ambos' -> exibe toast e bolha
        config.atualizar_configuracoes({"recovery_notification_format": "ambos"})
        bandeja.ao_concluir_transcricao_servico("Olá mundo", True)
        assert chamadas == {"toast": 2, "bolha": 2}

        # Formato 'desativada' -> nenhum
        config.atualizar_configuracoes({"recovery_notification_format": "desativada"})
        bandeja.ao_concluir_transcricao_servico("Olá mundo", True)
        assert chamadas == {"toast": 2, "bolha": 2}

        # Confirma novos submenus rápidos na barra de menus
        assert hasattr(bandeja, "menu_roteamento_groq")
        assert hasattr(bandeja, "menu_streaming_fatias")
        assert set(bandeja._itens_modo_roteamento_groq.keys()) == {"roteamento_byok", "unica"}
        assert set(bandeja._itens_formato_recuperacao.keys()) == {"toast", "bolha", "ambos", "desativada"}

        # Confirma sincronização automática 3-vias: alteração via atualizar_configuracoes atualiza checkmarks da bandeja
        config.atualizar_configuracoes(
            {
                "groq_routing_mode": "unica",
                "progressive_transcription_enabled": False,
                "progressive_insertion_enabled": False,
                "recovery_notification_format": "bolha",
                "toast_progress_color_theme": "neutro",
            }
        )
        assert bandeja._itens_modo_roteamento_groq["unica"].state == 1
        assert bandeja._itens_modo_roteamento_groq["roteamento_byok"].state == 0
        assert bandeja.item_streaming_transcricao.state == 0
        assert bandeja.item_streaming_insercao.state == 0
        assert bandeja._itens_formato_recuperacao["bolha"].state == 1
        assert bandeja._itens_tema_progresso_toast["neutro"].state == 1
    finally:
        bandeja._evento_parar_animacao.set()
        if bandeja._thread_animacao is not None:
            bandeja._thread_animacao.join(timeout=1.0)


def test_rotas_api_chaves_groq_e_dez_etapas_boot(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida CRUD completo de /chaves-groq, novas preferências e as 10 etapas do protocolo de boot."""
    import main
    import protocolo_inicializacao as mod_proto
    import recorder
    import active_app
    import daemon
    import providers.whisper_local as mod_whisper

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
        lambda duracao_segundos=1.2: {"ok": True, "quadros_capturados": 8, "duracao_ms": 1000, "detalhe": "OK"},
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
        # 1. Diagnóstico retorna todas as 11 etapas OK
        resp_diag = cliente.get("/diagnostico")
        assert resp_diag.status_code == 200
        etapas = resp_diag.json()["etapas"]
        assert len(etapas) == 11
        assert "roteador_byok_e_molho" in etapas
        assert "pipeline_streaming_e_toasts" in etapas
        assert "seguranca_local_e_segredos" in etapas
        assert "verificador_continuidade_e_laya" in etapas
        assert all(v["ok"] is True for v in etapas.values()), etapas

        # 2. Adicionar chave Groq via POST /chaves-groq
        resp_add = cliente.post(
            "/chaves-groq",
            json={
                "api_key": "gsk_nova_chave_painel_9876543210abcd",
                "label": "Groq Reserva Painel",
                "enabled": True,
                "test_first": False,
            },
        )
        assert resp_add.status_code == 200
        dados_add = resp_add.json()
        assert dados_add["ok"] is True
        id_nova = dados_add["chave"]["id_chave"]
        assert "••••" in dados_add["chave"]["chave_mascarada"]
        assert "gsk_nova_chave_painel_9876543210abcd" not in resp_add.text

        # 3. Pausar e reativar via PATCH
        resp_patch = cliente.patch(f"/chaves-groq/{id_nova}", json={"enabled": False})
        assert resp_patch.status_code == 200
        assert resp_patch.json()["chave"]["ativa"] is False

        # 4. Importar em lote
        resp_lote = cliente.post(
            "/chaves-groq/importar-lote",
            json={"lines": "Extra A=gsk_extra_a_111122223333\nExtra B=gsk_extra_b_444455556666"},
        )
        assert resp_lote.status_code == 200
        assert resp_lote.json()["adicionadas"] == 2

        # 5. Liberar molho
        resp_lib = cliente.post("/chaves-groq/liberar-molho", json={})
        assert resp_lib.status_code == 200
        assert resp_lib.json()["ok"] is True

        # 6. Remover chave do painel via DELETE
        resp_del = cliente.delete(f"/chaves-groq/{id_nova}")
        assert resp_del.status_code == 200
        assert resp_del.json()["ok"] is True


def test_hover_botao_x_canto_esquerdo_e_clique_fecha_qualquer_toast(
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida hover exibindo botão × no canto superior esquerdo, clique fechando toast comum e × sem disparar ação."""
    import floating_overlay

    altura = int(floating_overlay.ALTURA_PILHA_TOASTS)
    largura = int(floating_overlay.LARGURA_TOAST)
    visao = floating_overlay.VisaoToastNotificacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(largura), float(altura))
    )
    monkeypatch.setattr(visao, "convertPoint_fromView_", lambda pt, _v: pt)

    class EventoPonto:
        def __init__(self, x: float, y: float):
            self._pt = NSMakePoint(x, y)

        def locationInWindow(self):
            return self._pt

    # 1. Toast comum (não-clicável) fecha ao clicar em qualquer ponto do card
    visao.exibir(
        "Transcrevendo áudio...",
        "Pode apertar Option para gravar outro",
        tipo="transcrevendo",
        persistente=True,
        chave_grupo="comum_1",
    )
    visao._itens[0]["deslocamento_x"] = 0.0
    visao._itens[0]["deslocamento_y"] = 0.0
    y_topo = float(altura) - 4.0 - floating_overlay.ALTURA_TOAST * 0.5
    visao.mouseMoved_(EventoPonto(120.0, y_topo))
    assert visao._id_hover == visao._itens[0]["id"]
    # Renderização offscreen com hover ativo não deve lançar erro
    _renderizar_offscreen(visao, largura, altura)

    visao.mouseDown_(EventoPonto(120.0, y_topo))
    assert visao._itens[0]["saindo"] is True
    assert visao._itens[0]["persistente"] is False

    # 2. Toast de recuperação: clicar no botão × (canto superior esquerdo) fecha SEM chamar ao_clicar
    disparou = {"acao": False}
    visao.exibir(
        "Clique para copiar (Cmd+V)",
        "Texto pronto de 60s",
        tipo="recuperacao",
        duracao_segundos=60.0,
        chave_grupo="rec_x",
        ao_clicar=lambda: disparou.__setitem__("acao", True),
    )
    item_rec = visao._itens[0]
    item_rec["deslocamento_x"] = 0.0
    item_rec["deslocamento_y"] = 0.0
    # Geometria do botão × no canto superior esquerdo do card no topo (considerando margem de recuo à esquerda)
    altura_util = floating_overlay.ALTURA_TOAST - 4.0
    cartao_x = floating_overlay.MARGEM_RECUO_ESQUERDA_TOAST + 4.0
    cartao_y = float(altura) - floating_overlay.ALTURA_TOAST - 4.0
    x_btn = cartao_x + 5.0 + 9.0
    y_btn = cartao_y + altura_util - 18.0 - 5.0 + 9.0

    visao.mouseMoved_(EventoPonto(x_btn, y_btn))
    assert visao._hover_botao_fechar is True
    visao.mouseDown_(EventoPonto(x_btn, y_btn))
    time.sleep(0.05)
    assert item_rec["saindo"] is True
    assert disparou["acao"] is False
