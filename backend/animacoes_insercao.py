"""
Motor nativo de animações de inserção no cursor do macOS (AppKit + CoreGraphics / Quartz).

Dispara exatamente no momento da colagem do texto (mesmo com o toast ainda visível),
em um painel transparente de tela cheia (`ignoresMouseEvents=True`, não rouba foco,
0,0% CPU em repouso, respeita 'Reduzir movimento' do macOS).

Arquétipos implementados:
- `raio` (padrão): pré-trovoada no canto direito + raio orgânico curvo com ramificações até o cursor
- `portal_redemoinho`: portal giratório no input sugando em espiral (cachorro, gato, vaca, alien, papagaio, cobra)
- `arremesso`: parábola + giro + impacto (pedra, marreta, martelo_trovao, bloquinho)
- `feixe_energia`: guerreiro de energia disparando feixe luminoso estilo Kamehameha
- `magia`: mago em arco lançando trilha de faíscas mágicas até o cursor
- `colisao`: carrinho acelerando da direita e batendo no input com leve tremida
- `agua`: gota em arco com respingo radial no cursor
"""

from __future__ import annotations

import math
import random
import threading
import time
from pathlib import Path
from typing import Any, Optional

import AppKit
import objc
import Quartz
from AppKit import (
    NSBackingStoreBuffered,
    NSColor,
    NSGraphicsContext,
    NSImage,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSView,
)
from PyObjCTools import AppHelper

from config import obter_configuracoes
from floating_overlay import preferencia_reduzir_movimento_ativa

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
DIR_SPRITES_PNG = RAIZ_PROJETO / "assets" / "animacoes" / "png"
DIR_SPRITES_SVG = RAIZ_PROJETO / "assets" / "animacoes" / "svg"

INTERVALO_ANIMACAO_60FPS = 1.0 / 60.0

CATALOGO_ANIMACOES_INSERCAO: list[dict[str, str]] = [
    {"id": "raio", "nome": "Raio Elétrico", "arquetipo": "raio", "descricao": "Pré-trovoada no canto direito e raio curvo até o cursor"},
    {"id": "cachorro", "nome": "Cachorro", "arquetipo": "portal_redemoinho", "descricao": "Sugado em espiral pelo portal no input"},
    {"id": "gato", "nome": "Gato", "arquetipo": "portal_redemoinho", "descricao": "Sugado em espiral pelo portal no input"},
    {"id": "vaca", "nome": "Vaca", "arquetipo": "portal_redemoinho", "descricao": "Sugado em espiral pelo portal no input"},
    {"id": "alien", "nome": "Alien", "arquetipo": "portal_redemoinho", "descricao": "Abdução reversa em espiral no input"},
    {"id": "papagaio", "nome": "Papagaio", "arquetipo": "portal_redemoinho", "descricao": "Voo em redemoinho para dentro do portal"},
    {"id": "cobra", "nome": "Cobra", "arquetipo": "portal_redemoinho", "descricao": "Espiral fluida mergulhando no portal"},
    {"id": "pedra", "nome": "Pedra", "arquetipo": "arremesso", "descricao": "Arremesso parabólico com poeira no impacto"},
    {"id": "marreta", "nome": "Marreta", "arquetipo": "arremesso", "descricao": "Arremesso giratório com impacto no cursor"},
    {"id": "martelo_trovao", "nome": "Martelo do Trovão", "arquetipo": "arremesso", "descricao": "Martelo nórdico com runas e faíscas elétricas"},
    {"id": "bloquinho", "nome": "Bloquinho de Montar", "arquetipo": "arremesso", "descricao": "Peça 2×4 girando até encaixar no cursor"},
    {"id": "guerreiro_energia", "nome": "Guerreiro de Energia", "arquetipo": "feixe_energia", "descricao": "Carga rápida e feixe de energia até o input"},
    {"id": "mago", "nome": "Mago", "arquetipo": "magia", "descricao": "Arco místico com rastro de faíscas douradas"},
    {"id": "carro", "nome": "Carro", "arquetipo": "colisao", "descricao": "Carrinho entrando pela direita e batendo no input"},
    {"id": "agua", "nome": "Água", "arquetipo": "agua", "descricao": "Gota cristalina com respingo radial no cursor"},
]

_MAPA_ARQUETIPOS = {item["id"]: item["arquetipo"] for item in CATALOGO_ANIMACOES_INSERCAO}
_IDS_PERSONAGENS_REAIS = [item["id"] for item in CATALOGO_ANIMACOES_INSERCAO]


def listar_catalogo_animacoes() -> list[dict[str, str]]:
    """Retorna catálogo público para a galeria de prévia no Painel Web."""
    resultado: list[dict[str, str]] = []
    for item in CATALOGO_ANIMACOES_INSERCAO:
        copia = dict(item)
        copia["svg_url"] = f"/assets/animacoes/svg/{item['id']}.svg"
        copia["png_disponivel"] = (DIR_SPRITES_PNG / f"{item['id']}.png").exists()
        resultado.append(copia)
    return resultado


def resolver_estilo_animacao(estilo: Optional[str]) -> Optional[str]:
    """Resolve `aleatorio` para um personagem concreto ou retorna `None` se `desativado`."""
    limpo = str(estilo or "raio").strip().lower()
    if limpo == "desativado":
        return None
    if limpo == "aleatorio":
        return random.choice(_IDS_PERSONAGENS_REAIS)
    if limpo in _MAPA_ARQUETIPOS:
        return limpo
    return "raio"


def calcular_pontos_raio_organico(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    semente: int = 1,
    passos: int = 14,
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """
    Gera um trajeto de raio orgânico curvo (não reto) entre `(x0, y0)` (canto direito)
    e `(x1, y1)` (cursor do input), com curva principal suave + 2 micro-ramificações.
    """
    rng = random.Random(int(semente))
    dx = x1 - x0
    dy = y1 - y0
    distancia = max(1.0, math.hypot(dx, dy))
    nx = -dy / distancia
    ny = dx / distancia

    # Arco suave principal para nunca parecer uma linha reta artificial
    curvatura = min(90.0, distancia * 0.14) * (1.0 if (semente % 2 == 0) else -1.0)
    pontos: list[tuple[float, float]] = []
    for i in range(passos + 1):
        t = i / float(passos)
        bx = x0 + dx * t
        by = y0 + dy * t
        # Envelope senoidal que zera exatamente na origem e no cursor
        env = math.sin(t * math.pi)
        onda = math.sin(t * math.pi * 2.5 + semente) * (curvatura * 0.45)
        jitter = rng.uniform(-16.0, 16.0) * env if (0 < i < passos) else 0.0
        desloc = (curvatura * env) + (onda * env) + jitter
        pontos.append((bx + nx * desloc, by + ny * desloc))

    ramificacoes: list[list[tuple[float, float]]] = []
    for idx_ram in (passos // 3, (passos * 2) // 3):
        px, py = pontos[idx_ram]
        ang_base = math.atan2(dy, dx) + rng.choice((-0.55, 0.55))
        comp = min(56.0, distancia * 0.12)
        p_meio = (
            px + math.cos(ang_base + rng.uniform(-0.2, 0.2)) * (comp * 0.55),
            py + math.sin(ang_base + rng.uniform(-0.2, 0.2)) * (comp * 0.55),
        )
        p_fim = (
            px + math.cos(ang_base) * comp,
            py + math.sin(ang_base) * comp,
        )
        ramificacoes.append([(px, py), p_meio, p_fim])

    return pontos, ramificacoes


def _executar_na_thread_principal(operacao) -> None:
    if AppKit.NSThread.isMainThread():
        operacao()
    else:
        AppHelper.callAfter(operacao)


class VisaoAnimacaoInsercao(NSView):
    """View transparente de tela cheia que renderiza os 7 arquétipos em CoreGraphics a 60fps."""

    def initWithFrame_(self, quadro):
        self = objc.super(VisaoAnimacaoInsercao, self).initWithFrame_(quadro)
        if self is None:
            return None
        self._efeitos: list[dict[str, Any]] = []
        self._cache_imagens: dict[str, Any] = {}
        return self

    def isOpaque(self):
        return False

    @objc.python_method
    def _carregar_sprite(self, estilo_id: str) -> Any:
        if estilo_id in self._cache_imagens:
            return self._cache_imagens[estilo_id]
        caminho = DIR_SPRITES_PNG / f"{estilo_id}.png"
        if not caminho.exists():
            self._cache_imagens[estilo_id] = None
            return None
        try:
            img = NSImage.alloc().initWithContentsOfFile_(str(caminho))
            self._cache_imagens[estilo_id] = img
            return img
        except Exception:
            self._cache_imagens[estilo_id] = None
            return None

    @objc.python_method
    def adicionar_efeito(
        self,
        estilo_id: str,
        origem_x: float,
        origem_y: float,
        alvo_x: float,
        alvo_y: float,
        intensidade: str = "sutil",
        reduzir_movimento: bool = False,
    ) -> None:
        arquetipo = _MAPA_ARQUETIPOS.get(estilo_id, "raio")
        escala_int = 0.78 if intensidade == "sutil" else 1.0
        duracao_por_arquetipo = {
            "raio": 0.54,
            "portal_redemoinho": 0.64,
            "arremesso": 0.56,
            "feixe_energia": 0.64,
            "magia": 0.60,
            "colisao": 0.54,
            "agua": 0.56,
        }
        duracao = 0.22 if reduzir_movimento else duracao_por_arquetipo.get(arquetipo, 0.55)
        semente = random.randint(1, 99999)
        pontos_raio, ramos_raio = calcular_pontos_raio_organico(
            origem_x, origem_y, alvo_x, alvo_y, semente=semente
        )
        self._efeitos.append(
            {
                "estilo": estilo_id,
                "arquetipo": arquetipo,
                "inicio": time.monotonic(),
                "duracao": duracao,
                "origem_x": float(origem_x),
                "origem_y": float(origem_y),
                "alvo_x": float(alvo_x),
                "alvo_y": float(alvo_y),
                "escala_int": escala_int,
                "reduzir_movimento": bool(reduzir_movimento),
                "semente": semente,
                "pontos_raio": pontos_raio,
                "ramos_raio": ramos_raio,
            }
        )
        # Mantém no máximo 3 efeitos simultâneos para não poluir a tela
        if len(self._efeitos) > 3:
            self._efeitos = self._efeitos[-3:]
        self.setNeedsDisplay_(True)

    @objc.python_method
    def atualizar_quadro(self) -> bool:
        if not self._efeitos:
            return False
        agora = time.monotonic()
        self._efeitos = [
            ef for ef in self._efeitos if (agora - ef["inicio"]) < ef["duracao"]
        ]
        self.setNeedsDisplay_(True)
        return len(self._efeitos) > 0

    @objc.python_method
    def limpar(self) -> None:
        self._efeitos.clear()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _desenhar_sprite(
        self,
        contexto_cg,
        estilo_id: str,
        cx: float,
        cy: float,
        tamanho: float,
        rotacao_rad: float = 0.0,
        opacidade: float = 1.0,
    ) -> None:
        img = self._carregar_sprite(estilo_id)
        if img is None or opacidade <= 0.02 or tamanho <= 2.0:
            return
        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextTranslateCTM(contexto_cg, cx, cy)
        if rotacao_rad != 0.0:
            Quartz.CGContextRotateCTM(contexto_cg, rotacao_rad)
        meio = tamanho * 0.5
        ret = NSMakeRect(-meio, -meio, tamanho, tamanho)
        try:
            img.drawInRect_fromRect_operation_fraction_(
                ret,
                NSMakeRect(0.0, 0.0, 0.0, 0.0),
                AppKit.NSCompositingOperationSourceOver,
                max(0.0, min(1.0, float(opacidade))),
            )
        except Exception:
            pass
        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_efeito_raio(self, cg, ef: dict[str, Any], p: float) -> None:
        op_base = ef["escala_int"]
        ox, oy = ef["origem_x"], ef["origem_y"]
        ax, ay = ef["alvo_x"], ef["alvo_y"]

        # 1. Pré-trovoada vertical sutil na borda direita (0.0 -> 0.30)
        if p < 0.38:
            u_pre = math.sin(min(1.0, p / 0.32) * math.pi)
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetLineCap(cg, Quartz.kCGLineCapRound)
            Quartz.CGContextSetRGBStrokeColor(cg, 56.0 / 255.0, 189.0 / 255.0, 248.0 / 255.0, 0.55 * u_pre * op_base)
            Quartz.CGContextSetLineWidth(cg, 12.0 * op_base)
            Quartz.CGContextMoveToPoint(cg, ox, oy - 38.0)
            Quartz.CGContextAddLineToPoint(cg, ox - 4.0, oy)
            Quartz.CGContextAddLineToPoint(cg, ox + 2.0, oy + 38.0)
            Quartz.CGContextStrokePath(cg)

            Quartz.CGContextSetRGBStrokeColor(cg, 1.0, 1.0, 1.0, 0.85 * u_pre * op_base)
            Quartz.CGContextSetLineWidth(cg, 2.2 * op_base)
            Quartz.CGContextMoveToPoint(cg, ox, oy - 32.0)
            Quartz.CGContextAddLineToPoint(cg, ox - 6.0, oy - 8.0)
            Quartz.CGContextAddLineToPoint(cg, ox + 3.0, oy + 12.0)
            Quartz.CGContextAddLineToPoint(cg, ox - 2.0, oy + 32.0)
            Quartz.CGContextStrokePath(cg)
            Quartz.CGContextRestoreGState(cg)

        # 2. Descida orgânica do raio até o cursor (0.16 -> 0.82)
        if p >= 0.14:
            u_desc = min(1.0, (p - 0.14) / 0.42)
            fade_raio = 1.0 if p < 0.62 else max(0.0, 1.0 - (p - 0.62) / 0.38)
            pontos = ef["pontos_raio"]
            total_seg = max(2, int(round(len(pontos) * u_desc)))
            sub_pts = pontos[:total_seg]
            if len(sub_pts) >= 2 and fade_raio > 0.02:
                Quartz.CGContextSaveGState(cg)
                Quartz.CGContextSetLineCap(cg, Quartz.kCGLineCapRound)
                Quartz.CGContextSetLineJoin(cg, Quartz.kCGLineJoinRound)
                for largura, (r, g, b, alpha) in (
                    (11.0 * op_base, (14.0 / 255.0, 165.0 / 255.0, 233.0 / 255.0, 0.28)),
                    (4.2 * op_base, (125.0 / 255.0, 211.0 / 255.0, 252.0 / 255.0, 0.78)),
                    (1.7 * op_base, (1.0, 1.0, 1.0, 0.96)),
                ):
                    Quartz.CGContextSetLineWidth(cg, largura)
                    Quartz.CGContextSetRGBStrokeColor(cg, r, g, b, alpha * fade_raio * op_base)
                    Quartz.CGContextMoveToPoint(cg, sub_pts[0][0], sub_pts[0][1])
                    for px, py in sub_pts[1:]:
                        Quartz.CGContextAddLineToPoint(cg, px, py)
                    Quartz.CGContextStrokePath(cg)

                # Micro-ramificações laterais orgânicas
                if u_desc >= 0.55:
                    for ramo in ef["ramos_raio"]:
                        Quartz.CGContextSetLineWidth(cg, 1.6 * op_base)
                        Quartz.CGContextSetRGBStrokeColor(cg, 186.0 / 255.0, 230.0 / 255.0, 1.0, 0.65 * fade_raio * op_base)
                        Quartz.CGContextMoveToPoint(cg, ramo[0][0], ramo[0][1])
                        for rx, ry in ramo[1:]:
                            Quartz.CGContextAddLineToPoint(cg, rx, ry)
                        Quartz.CGContextStrokePath(cg)
                Quartz.CGContextRestoreGState(cg)

        # 3. Micro-impacto sutil no cursor (0.50 -> 1.0)
        if p >= 0.48:
            u_imp = min(1.0, (p - 0.48) / 0.52)
            alpha_imp = (1.0 - u_imp) * 0.85 * op_base
            raio_anel = 5.0 + 26.0 * (1.0 - ((1.0 - u_imp) ** 2))
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetLineWidth(cg, 2.2 * (1.0 - u_imp * 0.6))
            Quartz.CGContextSetRGBStrokeColor(cg, 125.0 / 255.0, 211.0 / 255.0, 252.0 / 255.0, alpha_imp)
            Quartz.CGContextAddArc(cg, ax, ay, raio_anel, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(cg)
            for k in range(6):
                ang = (k * math.pi / 3.0) + (ef["semente"] * 0.1)
                dist = 6.0 + 24.0 * u_imp
                Quartz.CGContextSetRGBFillColor(cg, 224.0 / 255.0, 242.0 / 255.0, 1.0, alpha_imp)
                Quartz.CGContextAddArc(
                    cg, ax + math.cos(ang) * dist, ay + math.sin(ang) * dist, 2.1, 0.0, 2.0 * math.pi, 0
                )
                Quartz.CGContextFillPath(cg)
            Quartz.CGContextRestoreGState(cg)

    @objc.python_method
    def _desenhar_efeito_portal(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        # Portal giratório no input (abre 0..0.22, gira 0.22..0.82, fecha 0.82..1.0)
        abertura = min(1.0, p / 0.22) if p < 0.78 else max(0.0, (1.0 - p) / 0.22)
        raio_portal = (28.0 * op_base) * abertura
        if raio_portal > 1.5:
            Quartz.CGContextSaveGState(cg)
            for camada, (r, g, b, mult, alpha) in enumerate((
                (99.0 / 255.0, 102.0 / 255.0, 241.0 / 255.0, 1.0, 0.35),
                (56.0 / 255.0, 189.0 / 255.0, 248.0 / 255.0, 0.72, 0.65),
                (168.0 / 255.0, 85.0 / 255.0, 247.0 / 255.0, 0.44, 0.80),
            )):
                Quartz.CGContextSetLineWidth(cg, 2.6 - camada * 0.5)
                Quartz.CGContextSetRGBStrokeColor(cg, r, g, b, alpha * abertura * op_base)
                ang_ini = p * (8.0 + camada * 3.0)
                Quartz.CGContextAddArc(cg, ax, ay, raio_portal * mult, ang_ini, ang_ini + math.pi * 1.65, 0)
                Quartz.CGContextStrokePath(cg)
            Quartz.CGContextRestoreGState(cg)

        # Personagem sugado em espiral logarítmica para o centro do portal
        u = min(1.0, p / 0.88)
        ease_in_out = u * u * (3.0 - 2.0 * u)
        raio_espiral = (150.0 * op_base) * (1.0 - ease_in_out)
        angulo_espiral = (0.2) + ease_in_out * (math.pi * 2.6)
        px = ax + math.cos(angulo_espiral) * raio_espiral
        py = ay + math.sin(angulo_espiral) * (raio_espiral * 0.62)
        tam = (54.0 * op_base) * max(0.10, 1.0 - ease_in_out * 0.88)
        op_sprite = min(1.0, p / 0.12) * (1.0 if p < 0.78 else max(0.0, (0.92 - p) / 0.14))
        self._desenhar_sprite(cg, ef["estilo"], px, py, tam, rotacao_rad=angulo_espiral * 1.4, opacidade=op_sprite)

    @objc.python_method
    def _desenhar_efeito_arremesso(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        sx = min(ax + 240.0, ef["origem_x"])
        sy = ay + 95.0

        u = min(1.0, p / 0.68)
        px = sx + (ax - sx) * u
        arco = math.sin(u * math.pi) * (88.0 * op_base)
        py = sy + (ay - sy) * u + arco
        giro = u * math.pi * 3.2
        op_s = 1.0 if p < 0.72 else max(0.0, (1.0 - p) / 0.28)
        tam = 48.0 * op_base
        self._desenhar_sprite(cg, ef["estilo"], px, py, tam, rotacao_rad=giro, opacidade=op_s)

        # Impacto com poeira/faíscas (ciano se martelo_trovao, cinza/dourado nos outros)
        if p >= 0.64:
            u_imp = min(1.0, (p - 0.64) / 0.36)
            cor = (56.0 / 255.0, 189.0 / 255.0, 248.0 / 255.0) if ef["estilo"] == "martelo_trovao" else (226.0 / 255.0, 232.0 / 255.0, 240.0 / 255.0)
            alpha = (1.0 - u_imp) * 0.85 * op_base
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetLineWidth(cg, 2.0)
            Quartz.CGContextSetRGBStrokeColor(cg, cor[0], cor[1], cor[2], alpha)
            Quartz.CGContextAddArc(cg, ax, ay, 8.0 + 28.0 * u_imp, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(cg)
            for k in range(7):
                ang = k * (2.0 * math.pi / 7.0) + 0.3
                d = 10.0 + 26.0 * u_imp
                Quartz.CGContextSetRGBFillColor(cg, cor[0], cor[1], cor[2], alpha)
                Quartz.CGContextAddArc(cg, ax + math.cos(ang) * d, ay + math.sin(ang) * d, 2.8 * (1.0 - u_imp * 0.5), 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextFillPath(cg)
            Quartz.CGContextRestoreGState(cg)

    @objc.python_method
    def _desenhar_efeito_feixe_energia(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        gx = min(ax + 150.0, ef["origem_x"] - 24.0)
        gy = ay + 22.0
        op_guerreiro = min(1.0, p / 0.14) if p < 0.78 else max(0.0, (1.0 - p) / 0.22)

        # Carga de ki (0.0 -> 0.30)
        if p < 0.40:
            u_carga = min(1.0, p / 0.28)
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetRGBFillColor(cg, 56.0 / 255.0, 189.0 / 255.0, 248.0 / 255.0, 0.55 * u_carga * op_base)
            Quartz.CGContextAddArc(cg, gx - 16.0, gy - 4.0, 16.0 * u_carga, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(cg)
            Quartz.CGContextRestoreGState(cg)

        # Feixe de energia (0.24 -> 0.88)
        if p >= 0.22:
            u_feixe = min(1.0, (p - 0.22) / 0.25)
            fade_f = 1.0 if p < 0.72 else max(0.0, (1.0 - p) / 0.28)
            fx = (gx - 18.0) + (ax - (gx - 18.0)) * u_feixe
            fy = (gy - 4.0) + (ay - (gy - 4.0)) * u_feixe
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetLineCap(cg, Quartz.kCGLineCapRound)
            for larg, (r, g, b, a) in (
                (18.0 * op_base, (14.0 / 255.0, 165.0 / 255.0, 233.0 / 255.0, 0.34)),
                (8.5 * op_base, (125.0 / 255.0, 211.0 / 255.0, 252.0 / 255.0, 0.82)),
                (3.6 * op_base, (1.0, 1.0, 1.0, 0.96)),
            ):
                Quartz.CGContextSetLineWidth(cg, larg)
                Quartz.CGContextSetRGBStrokeColor(cg, r, g, b, a * fade_f * op_base)
                Quartz.CGContextMoveToPoint(cg, gx - 18.0, gy - 4.0)
                Quartz.CGContextAddLineToPoint(cg, fx, fy)
                Quartz.CGContextStrokePath(cg)
            # Esfera de impacto no cursor
            if u_feixe >= 0.95:
                Quartz.CGContextSetRGBFillColor(cg, 186.0 / 255.0, 230.0 / 255.0, 1.0, 0.72 * fade_f * op_base)
                Quartz.CGContextAddArc(cg, ax, ay, 14.0 * op_base, 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextFillPath(cg)
            Quartz.CGContextRestoreGState(cg)

        self._desenhar_sprite(cg, ef["estilo"], gx, gy, 58.0 * op_base, rotacao_rad=0.0, opacidade=op_guerreiro)

    @objc.python_method
    def _desenhar_efeito_magia(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        mx = min(ax + 150.0, ef["origem_x"] - 24.0)
        my = ay + 48.0
        op_mago = min(1.0, p / 0.16) if p < 0.78 else max(0.0, (1.0 - p) / 0.22)
        self._desenhar_sprite(cg, ef["estilo"], mx, my, 54.0 * op_base, opacidade=op_mago)

        # Trilha curva de faíscas douradas e violetas até o cursor
        u = min(1.0, p / 0.78)
        fade = 1.0 if p < 0.72 else max(0.0, (1.0 - p) / 0.28)
        Quartz.CGContextSaveGState(cg)
        for i in range(10):
            ti = max(0.0, u - i * 0.05)
            if ti <= 0.0:
                continue
            x = (mx - 10.0) + (ax - (mx - 10.0)) * ti
            y = (my + 12.0) + (ay - (my + 12.0)) * ti + math.sin(ti * math.pi) * 44.0
            a = (1.0 - i * 0.09) * fade * op_base
            if i % 2 == 0:
                Quartz.CGContextSetRGBFillColor(cg, 250.0 / 255.0, 204.0 / 255.0, 21.0 / 255.0, a)
            else:
                Quartz.CGContextSetRGBFillColor(cg, 168.0 / 255.0, 85.0 / 255.0, 247.0 / 255.0, a)
            Quartz.CGContextAddArc(cg, x, y, max(1.6, 4.4 - i * 0.3), 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(cg)
        Quartz.CGContextRestoreGState(cg)

    @objc.python_method
    def _desenhar_efeito_colisao(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        sx = min(ax + 260.0, ef["origem_x"])
        if p < 0.62:
            u = p / 0.62
            px = sx + (ax + 16.0 - sx) * (u * u)
            py = ay
            rot = 0.0
        else:
            # Pequeno recuo elástico pós-batida
            u_rec = (p - 0.62) / 0.38
            px = (ax + 16.0) + math.sin(u_rec * math.pi) * 14.0
            py = ay + math.sin(u_rec * math.pi * 2.0) * 3.0
            rot = -0.14 * math.sin(u_rec * math.pi)

        op_s = 1.0 if p < 0.76 else max(0.0, (1.0 - p) / 0.24)
        self._desenhar_sprite(cg, ef["estilo"], px, py, 56.0 * op_base, rotacao_rad=rot, opacidade=op_s)

        if p >= 0.58:
            u_imp = min(1.0, (p - 0.58) / 0.42)
            alpha = (1.0 - u_imp) * 0.75 * op_base
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetRGBStrokeColor(cg, 251.0 / 255.0, 146.0 / 255.0, 60.0 / 255.0, alpha)
            Quartz.CGContextSetLineWidth(cg, 2.2)
            Quartz.CGContextAddArc(cg, ax, ay, 8.0 + 22.0 * u_imp, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(cg)
            Quartz.CGContextRestoreGState(cg)

    @objc.python_method
    def _desenhar_efeito_agua(self, cg, ef: dict[str, Any], p: float) -> None:
        ax, ay = ef["alvo_x"], ef["alvo_y"]
        op_base = ef["escala_int"]
        sx = min(ax + 160.0, ef["origem_x"])
        sy = ay + 120.0
        if p < 0.55:
            u = p / 0.55
            px = sx + (ax - sx) * u
            py = sy + (ay - sy) * (u * u)
            self._desenhar_sprite(cg, ef["estilo"], px, py, 40.0 * op_base, opacidade=0.95)
        else:
            u_res = (p - 0.55) / 0.45
            alpha = (1.0 - u_res) * 0.85 * op_base
            Quartz.CGContextSaveGState(cg)
            Quartz.CGContextSetRGBStrokeColor(cg, 56.0 / 255.0, 189.0 / 255.0, 248.0 / 255.0, alpha)
            Quartz.CGContextSetLineWidth(cg, 2.0)
            Quartz.CGContextAddArc(cg, ax, ay, 6.0 + 30.0 * u_res, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(cg)
            for k in range(7):
                ang = (math.pi * 0.15) + k * (math.pi * 0.70 / 6.0)
                dist = 8.0 + 28.0 * u_res
                gx = ax + math.cos(ang) * dist
                gy = ay + math.sin(ang) * dist - (18.0 * u_res * u_res)
                Quartz.CGContextSetRGBFillColor(cg, 125.0 / 255.0, 211.0 / 255.0, 252.0 / 255.0, alpha)
                Quartz.CGContextAddArc(cg, gx, gy, 3.0 * (1.0 - u_res * 0.5), 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextFillPath(cg)
            Quartz.CGContextRestoreGState(cg)

    def drawRect_(self, _retangulo_sujo):
        contexto_atual = NSGraphicsContext.currentContext()
        if contexto_atual is None:
            return
        cg = contexto_atual.CGContext()
        limites = self.bounds()
        Quartz.CGContextClearRect(cg, limites)
        if not self._efeitos:
            return

        agora = time.monotonic()
        Quartz.CGContextSetAllowsAntialiasing(cg, True)

        for ef in self._efeitos:
            p = max(0.0, min(1.0, (agora - ef["inicio"]) / max(0.05, ef["duracao"])))
            if ef["reduzir_movimento"]:
                # Respeita Reduzir Movimento do macOS: apenas pulso luminoso gentil no cursor
                alpha = math.sin(p * math.pi) * 0.65 * ef["escala_int"]
                Quartz.CGContextSaveGState(cg)
                Quartz.CGContextSetRGBStrokeColor(cg, 125.0 / 255.0, 211.0 / 255.0, 252.0 / 255.0, alpha)
                Quartz.CGContextSetLineWidth(cg, 2.0)
                Quartz.CGContextAddArc(cg, ef["alvo_x"], ef["alvo_y"], 14.0, 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextStrokePath(cg)
                Quartz.CGContextRestoreGState(cg)
                continue

            arq = ef["arquetipo"]
            if arq == "raio":
                self._desenhar_efeito_raio(cg, ef, p)
            elif arq == "portal_redemoinho":
                self._desenhar_efeito_portal(cg, ef, p)
            elif arq == "arremesso":
                self._desenhar_efeito_arremesso(cg, ef, p)
            elif arq == "feixe_energia":
                self._desenhar_efeito_feixe_energia(cg, ef, p)
            elif arq == "magia":
                self._desenhar_efeito_magia(cg, ef, p)
            elif arq == "colisao":
                self._desenhar_efeito_colisao(cg, ef, p)
            elif arq == "agua":
                self._desenhar_efeito_agua(cg, ef, p)


class MotorAnimacoesInsercao:
    """Controlador thread-safe do painel de animações de inserção (0% CPU em repouso)."""

    def __init__(self) -> None:
        self._trava = threading.Lock()
        self._painel: Optional[NSPanel] = None
        self._visao: Optional[VisaoAnimacaoInsercao] = None
        self._visivel = False
        self._evento_parar = threading.Event()
        self._evento_ativo = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def esta_ativo(self) -> bool:
        return self._evento_ativo.is_set()

    def _garantir_thread(self) -> None:
        with self._trava:
            if self._thread is not None and self._thread.is_alive():
                return
            self._evento_parar.clear()
            self._thread = threading.Thread(
                target=self._laco_60fps, name="AnimacoesInsercaoThread", daemon=True
            )
            self._thread.start()

    def _garantir_painel_na_thread_principal(self) -> None:
        if self._painel is not None and self._visao is not None:
            return
        tela = NSScreen.mainScreen()
        quadro = tela.frame() if tela is not None else NSMakeRect(0.0, 0.0, 1440.0, 900.0)
        mascara = (
            AppKit.NSWindowStyleMaskBorderless
            | AppKit.NSWindowStyleMaskNonactivatingPanel
        )
        painel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            quadro, mascara, NSBackingStoreBuffered, False
        )
        if hasattr(painel, "setFloatingPanel_"):
            painel.setFloatingPanel_(True)
        painel.setLevel_(int(getattr(AppKit, "NSScreenSaverWindowLevel", 1000)))
        painel.setOpaque_(False)
        painel.setBackgroundColor_(NSColor.clearColor())
        painel.setIgnoresMouseEvents_(True)
        painel.setHasShadow_(False)
        painel.setHidesOnDeactivate_(False)
        comportamento = (
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
        )
        painel.setCollectionBehavior_(comportamento)
        visao = VisaoAnimacaoInsercao.alloc().initWithFrame_(
            NSMakeRect(0.0, 0.0, quadro.size.width, quadro.size.height)
        )
        painel.setContentView_(visao)
        self._painel = painel
        self._visao = visao

    def _laco_60fps(self) -> None:
        while not self._evento_parar.is_set():
            self._evento_ativo.wait()
            if self._evento_parar.is_set():
                break

            def _passo() -> None:
                if self._visao is None or self._painel is None:
                    self._evento_ativo.clear()
                    return
                continua = self._visao.atualizar_quadro()
                if not continua:
                    if self._visivel:
                        self._painel.orderOut_(None)
                        self._visivel = False
                    self._evento_ativo.clear()

            _executar_na_thread_principal(_passo)
            time.sleep(INTERVALO_ANIMACAO_60FPS)

    def disparar_na_colagem(
        self,
        alvo_x: float,
        alvo_y: float,
        estilo_forcado: Optional[str] = None,
        intensidade_forcada: Optional[str] = None,
    ) -> Optional[str]:
        """
        Dispara a animação configurada (ou forçada) do canto direito (posição do toast)
        até `(alvo_x, alvo_y)` no cursor de texto. Retorna o id do estilo disparado ou `None`.
        """
        cfg = obter_configuracoes()
        estilo_cfg = (
            estilo_forcado
            if estilo_forcado is not None
            else getattr(cfg, "animacao_insercao_estilo", "raio")
        )
        estilo_resolvido = resolver_estilo_animacao(estilo_cfg)
        if not estilo_resolvido:
            return None

        intensidade = (
            intensidade_forcada
            if intensidade_forcada is not None
            else str(getattr(cfg, "animacao_insercao_intensidade", "sutil") or "sutil")
        )
        self._garantir_thread()

        def _selecionar_tela_para_ponto(px: float, py: float):
            try:
                telas = list(NSScreen.screens() or [])
                for t in telas:
                    q = t.frame()
                    if (
                        float(q.origin.x) <= px <= float(q.origin.x + q.size.width)
                        and float(q.origin.y) <= py <= float(q.origin.y + q.size.height)
                    ):
                        return t
            except Exception:
                pass
            return NSScreen.mainScreen()

        def _iniciar_na_thread_principal() -> None:
            self._garantir_painel_na_thread_principal()
            if self._painel is None or self._visao is None:
                return
            reduzir_mov = preferencia_reduzir_movimento_ativa()
            tela = _selecionar_tela_para_ponto(float(alvo_x), float(alvo_y))
            quadro = tela.frame() if tela is not None else NSMakeRect(0.0, 0.0, 1440.0, 900.0)
            self._painel.setFrame_display_(quadro, False)
            self._visao.setFrame_(NSMakeRect(0.0, 0.0, quadro.size.width, quadro.size.height))
            # Converte alvo global da tela selecionada (inclusive monitores secundários) para local
            loc_alvo_x = float(alvo_x) - float(quadro.origin.x)
            loc_alvo_y = float(alvo_y) - float(quadro.origin.y)
            # Origem no canto superior direito da tela ativa (onde o toast mora)
            origem_x = float(quadro.size.width) - 18.0
            origem_y = float(quadro.size.height) - 96.0
            self._visao.adicionar_efeito(
                estilo_id=estilo_resolvido,
                origem_x=origem_x,
                origem_y=origem_y,
                alvo_x=max(24.0, min(float(quadro.size.width) - 24.0, loc_alvo_x)),
                alvo_y=max(24.0, min(float(quadro.size.height) - 24.0, loc_alvo_y)),
                intensidade=intensidade,
                reduzir_movimento=reduzir_mov,
            )
            self._painel.orderFrontRegardless()
            self._visivel = True
            self._evento_ativo.set()

        _executar_na_thread_principal(_iniciar_na_thread_principal)
        return estilo_resolvido

    def parar(self) -> None:
        self._evento_parar.set()
        self._evento_ativo.set()

        def _limpar() -> None:
            if self._visao is not None:
                self._visao.limpar()
            if self._painel is not None and self._visivel:
                self._painel.orderOut_(None)
                self._visivel = False

        _executar_na_thread_principal(_limpar)


motor_animacoes_insercao = MotorAnimacoesInsercao()
