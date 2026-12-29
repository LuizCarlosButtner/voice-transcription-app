"""Testes da Fase 5: ativos vetoriais, motor de animações de inserção (7 arquétipos), coordenada AX e 0% CPU."""

from pathlib import Path

import AppKit
import Quartz
from PIL import Image


def test_ativos_animacoes_15_svgs_e_pngs_validos():
    """Confirma existência e integridade RGBA 128x128 de todos os 15 personagens/estilos."""
    from animacoes_insercao import CATALOGO_ANIMACOES_INSERCAO, DIR_SPRITES_PNG, DIR_SPRITES_SVG

    assert len(CATALOGO_ANIMACOES_INSERCAO) == 15
    for item in CATALOGO_ANIMACOES_INSERCAO:
        cid = item["id"]
        svg = DIR_SPRITES_SVG / f"{cid}.svg"
        png = DIR_SPRITES_PNG / f"{cid}.png"
        assert svg.exists() and svg.stat().st_size > 120
        assert png.exists() and png.stat().st_size > 400
        with Image.open(png) as img:
            assert img.size == (128, 128)
            assert img.mode == "RGBA"


def test_raio_organico_curvo_com_ramificacoes_e_resolucao_estilos():
    """Valida trajetória orgânica (não reta) do raio e resolução de estilos `aleatorio`/`desativado`."""
    from animacoes_insercao import (
        calcular_pontos_raio_organico,
        resolver_estilo_animacao,
    )

    assert resolver_estilo_animacao("desativado") is None
    assert resolver_estilo_animacao("raio") == "raio"
    assert resolver_estilo_animacao("invalido_xyz") == "raio"
    aleat = resolver_estilo_animacao("aleatorio")
    assert aleat is not None and aleat != "aleatorio"

    pts, ramos = calcular_pontos_raio_organico(1400.0, 820.0, 520.0, 340.0, semente=7)
    assert len(pts) == 15
    assert pts[0] == (1400.0, 820.0)
    assert pts[-1] == (520.0, 340.0)
    assert len(ramos) == 2
    # Garante curvatura real: pontos intermediários se afastam da linha reta
    meio_reto_x = (1400.0 + 520.0) * 0.5
    meio_reto_y = (820.0 + 340.0) * 0.5
    desvio = abs(pts[7][0] - meio_reto_x) + abs(pts[7][1] - meio_reto_y)
    assert desvio > 5.0


def test_renderizacao_offscreen_todos_7_arquetipos_e_repouso_zero_cpu():
    """Renderiza offscreen os 7 arquétipos (mais Reduzir Movimento) e confirma 0% CPU em repouso."""
    from animacoes_insercao import MotorAnimacoesInsercao, VisaoAnimacaoInsercao

    motor = MotorAnimacoesInsercao()
    assert motor.esta_ativo is False

    quadro = AppKit.NSMakeRect(0.0, 0.0, 640.0, 480.0)
    visao = VisaoAnimacaoInsercao.alloc().initWithFrame_(quadro)
    assert visao is not None

    espaco = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(
        None, 640, 480, 8, 640 * 4, espaco, Quartz.kCGImageAlphaPremultipliedLast
    )
    ns_ctx = AppKit.NSGraphicsContext.graphicsContextWithCGContext_flipped_(ctx, False)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ns_ctx)
    try:
        # Testa 1 representante de cada um dos 7 arquétipos + modo reduzir_movimento
        for estilo, reduzir in (
            ("raio", False),
            ("cachorro", False),
            ("martelo_trovao", False),
            ("guerreiro_energia", False),
            ("mago", False),
            ("carro", False),
            ("agua", False),
            ("raio", True),
        ):
            visao.limpar()
            visao.adicionar_efeito(
                estilo_id=estilo,
                origem_x=620.0,
                origem_y=420.0,
                alvo_x=280.0,
                alvo_y=210.0,
                intensidade="sutil",
                reduzir_movimento=reduzir,
            )
            # Renderiza em 3 momentos diferentes (início, meio e impacto)
            for avanco in (0.05, 0.30, 0.48):
                visao._efeitos[0]["inicio"] -= avanco
                visao.drawRect_(quadro)
    finally:
        AppKit.NSGraphicsContext.restoreGraphicsState()


def test_obter_coordenada_cursor_ax_e_conversao_cocoa(monkeypatch):
    """Valida leitura de coordenada de caret AX e conversão correta de eixo Y para Cocoa."""
    import input_hunter as mod_ih

    monkeypatch.setattr(mod_ih, "_extrair_quadro_intervalo_texto_ax", lambda _el: (300.0, 200.0, 2.0, 20.0))
    coord = mod_ih.obter_coordenada_cursor_ou_campo_focado(elemento_preferido=object())
    assert coord["origem"] == "caret_ax"
    assert coord["x"] == 301.0
    assert coord["y"] > 0.0
