"""
Indicador visual flutuante nativo do macOS (AppKit + CoreGraphics / Quartz).

Renderiza um brilho vermelho difuso, orgânico e nebuloso na região inferior
central da tela (~5.5% acima da base) em um painel transparente de 220x220 px
que ignora completamente cliques de mouse e nunca corta o halo nas bordas.
"""

import math
import threading
import time
from typing import Optional

import objc
import AppKit
import Quartz
from AppKit import (
    NSBackingStoreBuffered,
    NSColor,
    NSEvent,
    NSGraphicsContext,
    NSMakeRect,
    NSObject,
    NSPanel,
    NSScreen,
    NSView,
    NSWorkspace,
)
try:
    from AppKit import (
        NSTrackingActiveAlways,
        NSTrackingArea,
        NSTrackingInVisibleRect,
        NSTrackingMouseEnteredAndExited,
        NSTrackingMouseMoved,
    )
except Exception:
    NSTrackingArea = None
    NSTrackingActiveAlways = 0x80
    NSTrackingInVisibleRect = 0x200
    NSTrackingMouseEnteredAndExited = 0x01
    NSTrackingMouseMoved = 0x02
from PyObjCTools import AppHelper

from config import obter_configuracoes
from recorder import gravador
from registrador_logs import registrar_evento

LARGURA_PADRAO_OVERLAY = 440.0
ALTURA_PADRAO_OVERLAY = 220.0
NUMERO_BANDAS_VOZ = 13
TAMANHO_PONTO_TOPO = 22.0
TAMANHO_BOLHA_RECUPERACAO = 52.0
DURACAO_PADRAO_BOLHA_SEGUNDOS = 60.0
DURACAO_ESTOURAR_BOLHA_SEGUNDOS = 0.28
LARGURA_TOAST = 348.0
MARGEM_RECUO_ESQUERDA_TOAST = 20.0
LARGURA_PAINEL_TOAST = LARGURA_TOAST + MARGEM_RECUO_ESQUERDA_TOAST
ALTURA_TOAST = 62.0
ALTURA_TOAST_COMPACTO = 46.0
ESPACAMENTO_TOAST = 8.0
MAX_TOASTS_VISIVEIS = 5
MAX_TOASTS_CAPACIDADE_MAXIMA = 8
ALTURA_PILHA_TOASTS = (MAX_TOASTS_VISIVEIS * (ALTURA_TOAST + ESPACAMENTO_TOAST)) + 10.0
DURACAO_PADRAO_TOAST_SEGUNDOS = 2.8
DURACAO_SAIDA_TOAST_SEGUNDOS = 0.26
DURACAO_RECUO_SAIDA_TOAST_SEGUNDOS = 0.06
AMPLITUDE_RECUO_ESQUERDA_PX = 14.0
TIMEOUT_SEGURANCA_TOAST_PERSISTENTE_SEGUNDOS = 95.0
PROPORCAO_ALTURA_BASE_TELA = 0.055
DURACAO_DISSOLUCAO_SEGUNDOS = 0.35
INTERVALO_QUADRO_SEGUNDOS = 1.0 / 30.0
INTERVALO_QUADRO_TRANSICAO_SEGUNDOS = 1.0 / 60.0


def preferencia_reduzir_movimento_ativa() -> bool:
    """Consulta a preferência nativa de Acessibilidade 'Reduzir movimento' do macOS."""
    try:
        ws = NSWorkspace.sharedWorkspace()
        if ws is not None and hasattr(ws, "accessibilityDisplayShouldReduceMotion"):
            return bool(ws.accessibilityDisplayShouldReduceMotion())
    except Exception:
        pass
    return False


def calcular_deslocamento_saida_toast(
    tempo_decorrido_s: float,
    x_inicial: float = 0.0,
    distancia_saida: float = LARGURA_TOAST + 42.0,
    duracao_total: float = DURACAO_SAIDA_TOAST_SEGUNDOS,
    reduzir_movimento: bool = False,
) -> tuple[float, float]:
    """
    Calcula `(deslocamento_x, opacidade)` da curva de saída por tempo real (~260ms a 60fps):
    - 0–60ms: recuo rápido de antecipação (-14px para a esquerda) com opacidade plena;
    - 60–260ms: disparo acelerado para a direita entrando na gaveta com fade suave.
    Se `reduzir_movimento=True`, mantém a posição e faz apenas dissolução suave de opacidade.
    """
    t = max(0.0, float(tempo_decorrido_s))
    dur = max(0.08, float(duracao_total))
    if t >= dur:
        return (x_inicial if reduzir_movimento else float(distancia_saida), 0.0)

    if reduzir_movimento:
        opacidade_red = max(0.0, 1.0 - (t / dur))
        return (float(x_inicial), opacidade_red)

    t_recuo = min(DURACAO_RECUO_SAIDA_TOAST_SEGUNDOS, dur * 0.28)
    x_pico_recuo = float(x_inicial) - AMPLITUDE_RECUO_ESQUERDA_PX

    if t <= t_recuo:
        u = t / max(0.001, t_recuo)
        # Curva ease-out nítida no recuo à esquerda
        curva_recuo = math.sin(u * (math.pi * 0.5))
        return (float(x_inicial) - (AMPLITUDE_RECUO_ESQUERDA_PX * curva_recuo), 1.0)

    u_saida = (t - t_recuo) / max(0.001, dur - t_recuo)
    # Disparo acelerado suave (potência 2.2) voltando para dentro da gaveta pela direita
    fator_disparo = u_saida ** 2.2
    x_atual = x_pico_recuo + ((float(distancia_saida) - x_pico_recuo) * fator_disparo)
    opacidade = 1.0 if u_saida < 0.35 else max(0.0, 1.0 - ((u_saida - 0.35) / 0.65))
    return (x_atual, opacidade)


def calcular_cor_progresso_toast(
    progresso: float, tema: str = "semaforo"
) -> tuple[float, float, float]:
    """
    Calcula a cor RGB normalizada (0.0..1.0) da barra de progresso no background dos toasts:
    - Tema 'semaforo': Verde (0%..30%) -> Amarelo (30%..70%) -> Vermelho (70%..100%)
    - Tema 'neutro': Prata/branco translúcido elegante.
    """
    p = _limitar_intervalo(float(progresso or 0.0), 0.0, 1.0)
    if str(tema or "semaforo").strip().lower() == "neutro":
        return (226.0 / 255.0, 232.0 / 255.0, 240.0 / 255.0)

    verde = (16.0 / 255.0, 185.0 / 255.0, 129.0 / 255.0)
    amarelo = (245.0 / 255.0, 158.0 / 255.0, 11.0 / 255.0)
    vermelho = (239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0)

    if p < 0.27:
        return verde
    if p <= 0.33:
        t = (p - 0.27) / 0.06
        return (
            verde[0] + (amarelo[0] - verde[0]) * t,
            verde[1] + (amarelo[1] - verde[1]) * t,
            verde[2] + (amarelo[2] - verde[2]) * t,
        )
    if p < 0.67:
        return amarelo
    if p <= 0.73:
        t = (p - 0.67) / 0.06
        return (
            amarelo[0] + (vermelho[0] - amarelo[0]) * t,
            amarelo[1] + (vermelho[1] - amarelo[1]) * t,
            amarelo[2] + (vermelho[2] - amarelo[2]) * t,
        )
    return vermelho


def _executar_na_thread_principal(acao) -> None:
    """Garante execução segura de operações de interface Cocoa na thread principal."""
    if AppKit.NSThread.isMainThread():
        acao()
    else:
        AppHelper.callAfter(acao)


def _limitar_intervalo(valor: float, minimo: float = 0.0, maximo: float = 1.0) -> float:
    """Restringe um valor numérico ao intervalo fechado [minimo, maximo]."""
    if valor < minimo:
        return minimo
    if valor > maximo:
        return maximo
    return valor


def _normalizar_nivel_voz(nivel_bruto: float) -> float:
    """
    Converte a amplitude linear do microfone em uma curva perceptiva orgânica [0.0, 1.0],
    destacando modulações sutis de fala sem saturar precocemente.
    """
    nivel_positivo = max(0.0, float(nivel_bruto or 0.0))
    ganho_ajustado = min(1.0, nivel_positivo * 3.4)
    return _limitar_intervalo(ganho_ajustado ** 0.72, 0.0, 1.0)


def _obter_nivel_janela_maximo() -> int:
    """Retorna o maior nível de janela do macOS para manter os painéis sempre à frente."""
    nivel = int(AppKit.NSScreenSaverWindowLevel)
    try:
        nivel_max = int(Quartz.CGWindowLevelForKey(Quartz.kCGMaximumWindowLevelKey))
        nivel = max(nivel, nivel_max)
    except Exception:
        pass
    try:
        nivel_escudo = int(Quartz.CGShieldingWindowLevel())
        nivel = max(nivel, nivel_escudo)
    except Exception:
        pass
    return nivel


def _obter_tela_ativa():
    """Retorna a NSScreen que contém o ponteiro do mouse ou a tela principal como contingência."""
    telas = NSScreen.screens() or []
    try:
        posicao_mouse = NSEvent.mouseLocation()
        for tela in telas:
            quadro = tela.frame()
            dentro_x = quadro.origin.x <= posicao_mouse.x <= (quadro.origin.x + quadro.size.width)
            dentro_y = quadro.origin.y <= posicao_mouse.y <= (quadro.origin.y + quadro.size.height)
            if dentro_x and dentro_y:
                return tela
    except Exception:
        pass
    tela_principal = NSScreen.mainScreen()
    if tela_principal is not None:
        return tela_principal
    return telas[0] if telas else None


def _obter_quadro_alvo(
    largura: float = LARGURA_PADRAO_OVERLAY,
    altura: float = ALTURA_PADRAO_OVERLAY,
):
    """
    Calcula o retângulo de 220x220 px centralizado horizontalmente na tela ativa,
    posicionado a aproximadamente 5.5% da altura a partir da base da tela.
    """
    tela_ativa = _obter_tela_ativa()
    if tela_ativa is None:
        return NSMakeRect(500.0, 60.0, largura, altura)

    quadro_tela = tela_ativa.frame()
    posicao_x = quadro_tela.origin.x + (quadro_tela.size.width - largura) / 2.0
    posicao_y = quadro_tela.origin.y + (quadro_tela.size.height * PROPORCAO_ALTURA_BASE_TELA)
    return NSMakeRect(posicao_x, posicao_y, largura, altura)


def _obter_quadro_ponto_topo(tamanho: float = TAMANHO_PONTO_TOPO):
    """Calcula a posição discreta no canto superior direito visível (útil com barra oculta)."""
    tela_ativa = _obter_tela_ativa()
    if tela_ativa is None:
        return NSMakeRect(1200.0, 800.0, tamanho, tamanho)

    quadro_tela = tela_ativa.frame()
    posicao_x = quadro_tela.origin.x + quadro_tela.size.width - tamanho - 16.0
    posicao_y = quadro_tela.origin.y + quadro_tela.size.height - tamanho - 10.0
    return NSMakeRect(posicao_x, posicao_y, tamanho, tamanho)


def _obter_quadro_toast(
    largura: float = LARGURA_TOAST,
    altura: float = ALTURA_PILHA_TOASTS,
):
    """Calcula a área da pilha/escadinha de toasts no canto superior direito da tela ativa."""
    tela_ativa = _obter_tela_ativa()
    if tela_ativa is None:
        return NSMakeRect(940.0, 560.0, largura, altura)

    quadro_tela = tela_ativa.frame()
    posicao_x = quadro_tela.origin.x + quadro_tela.size.width - largura - 14.0
    posicao_y = quadro_tela.origin.y + quadro_tela.size.height - altura - 32.0
    return NSMakeRect(posicao_x, posicao_y, largura, altura)


def _obter_quadro_bolha_recuperacao(tamanho: float = TAMANHO_BOLHA_RECUPERACAO):
    """Posiciona a bolha de 40s à esquerda do topo da pilha de toasts, evitando sobreposição."""
    tela_ativa = _obter_tela_ativa()
    if tela_ativa is None:
        return NSMakeRect(860.0, 700.0, tamanho, tamanho)

    quadro_tela = tela_ativa.frame()
    posicao_x = quadro_tela.origin.x + quadro_tela.size.width - LARGURA_TOAST - tamanho - 22.0
    posicao_y = quadro_tela.origin.y + quadro_tela.size.height - tamanho - 36.0
    return NSMakeRect(posicao_x, posicao_y, tamanho, tamanho)


class VisaoOverlayBrilhoDifuso(NSView):
    """
    Visão CoreGraphics que desenha camadas radiais difusas sem bordas rígidas:
    - 'listening': halo carmesim/rubi amplo + 2 ondas de névoa acústica + núcleo rubi-coral.
    - 'processing': halo âmbar/rubi suave + arco fino minimalista girando com suavidade.
    - 'esvaindo': dissolução exponencial de 0.35s com contração suave até alpha 0.0.
    """

    def initWithFrame_(self, quadro):
        self = objc.super(VisaoOverlayBrilhoDifuso, self).initWithFrame_(quadro)
        if self is None:
            return None

        self._espaco_cor = Quartz.CGColorSpaceCreateDeviceRGB()
        self._modo_visual = "idle"
        self._modo_anterior_ativo = "listening"
        self._estilo_forcado: Optional[str] = None
        self._nivel_suavizado = 0.0
        self._nivel_congelado = 0.0
        self._bandas_suavizadas: list[float] = [0.0] * NUMERO_BANDAS_VOZ
        self._bandas_congeladas: list[float] = [0.0] * NUMERO_BANDAS_VOZ
        self._abertura_sanfona: float = 0.0
        self._instante_referencia = time.monotonic()
        self._instante_inicio_esvaimento = 0.0
        return self

    def definir_estilo(self, estilo: Optional[str]) -> None:
        """Define um estilo explícito para prévia ou teste (None volta a ler das configurações)."""
        self._estilo_forcado = str(estilo).strip().lower() if estilo else None
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _obter_estilo_ativo(self) -> str:
        if self._estilo_forcado:
            return self._estilo_forcado
        try:
            return str(getattr(obter_configuracoes(), "estilo_overlay", "ondas_fluida") or "ondas_fluida")
        except Exception:
            return "ondas_fluida"

    @objc.python_method
    def _calcular_faixas_suavizadas(self, bandas: list[float], nivel_voz: float) -> tuple[float, float, float]:
        if not bandas:
            return (nivel_voz, nivel_voz * 0.7, nivel_voz * 0.5)
        grave = max(bandas[0:4]) if len(bandas) >= 4 else bandas[0]
        medio = max(bandas[4:9]) if len(bandas) >= 9 else grave
        agudo = max(bandas[9:13]) if len(bandas) >= 13 else medio
        return (
            _limitar_intervalo(max(grave, nivel_voz * 0.42), 0.0, 1.0),
            _limitar_intervalo(max(medio, nivel_voz * 0.30), 0.0, 1.0),
            _limitar_intervalo(max(agudo, nivel_voz * 0.22), 0.0, 1.0),
        )

    def isOpaque(self):
        return False

    def definir_modo_visual(self, novo_modo: str) -> None:
        """Atualiza o modo visual gerenciando a transição suave para dissolução."""
        agora = time.monotonic()
        if novo_modo in ("listening", "processing"):
            self._modo_visual = novo_modo
            self._modo_anterior_ativo = novo_modo
            self.setNeedsDisplay_(True)
            return

        if novo_modo == "idle":
            if self._modo_visual in ("listening", "processing"):
                self._modo_visual = "esvaindo"
                self._instante_inicio_esvaimento = agora
                self._nivel_congelado = self._nivel_suavizado
                self._bandas_congeladas = list(self._bandas_suavizadas)
                self.setNeedsDisplay_(True)
            elif self._modo_visual != "esvaindo":
                self._modo_visual = "idle"
                self._nivel_suavizado = 0.0
                self._bandas_suavizadas = [0.0] * NUMERO_BANDAS_VOZ
                self._abertura_sanfona = 0.0
                self.setNeedsDisplay_(True)

    def forcar_ocultacao_imediata(self) -> None:
        """Zera imediatamente o estado visual sem aguardar a dissolução."""
        self._modo_visual = "idle"
        self._nivel_suavizado = 0.0
        self._nivel_congelado = 0.0
        self._bandas_suavizadas = [0.0] * NUMERO_BANDAS_VOZ
        self._bandas_congeladas = [0.0] * NUMERO_BANDAS_VOZ
        self._abertura_sanfona = 0.0
        self.setNeedsDisplay_(True)

    def atualizar_animacao(
        self,
        nivel_bruto: float,
        bandas_brutas: Optional[list[float]] = None,
    ) -> bool:
        """
        Avança o envelope acústico real, as 13 bandas FFT e a abertura sanfona lateral.
        Retorna True enquanto houver conteúdo luminoso ativo na tela.
        """
        agora = time.monotonic()

        if self._modo_visual == "idle":
            self._nivel_suavizado = 0.0
            self._abertura_sanfona = 0.0
            return False

        if self._modo_visual == "esvaindo":
            decorrido = agora - self._instante_inicio_esvaimento
            if decorrido >= DURACAO_DISSOLUCAO_SEGUNDOS:
                self._modo_visual = "idle"
                self._nivel_suavizado = 0.0
                self._bandas_suavizadas = [0.0] * NUMERO_BANDAS_VOZ
                self._abertura_sanfona = 0.0
                self.setNeedsDisplay_(True)
                return False
            self.setNeedsDisplay_(True)
            return True

        alvo_nivel = _normalizar_nivel_voz(nivel_bruto) if self._modo_visual == "listening" else 0.0
        fator_interpolacao = 0.50 if alvo_nivel > self._nivel_suavizado else 0.18
        self._nivel_suavizado += (alvo_nivel - self._nivel_suavizado) * fator_interpolacao
        self._nivel_suavizado = 0.0 if self._nivel_suavizado < 0.003 else _limitar_intervalo(self._nivel_suavizado, 0.0, 1.0)

        # Efeito sanfona: abre rapidamente quando a voz sobe e retrai com suavidade no silêncio
        alvo_abertura = min(1.0, self._nivel_suavizado * 1.35) if self._modo_visual == "listening" else 0.0
        fator_sanfona = 0.36 if alvo_abertura > self._abertura_sanfona else 0.11
        self._abertura_sanfona += (alvo_abertura - self._abertura_sanfona) * fator_sanfona
        self._abertura_sanfona = 0.0 if self._abertura_sanfona < 0.004 else _limitar_intervalo(self._abertura_sanfona, 0.0, 1.0)

        # Atualiza as 13 bandas reais (do grave/centro para agudos/laterais)
        if self._modo_visual == "listening":
            if bandas_brutas and len(bandas_brutas) > 0:
                alvos = [
                    _limitar_intervalo(float(bandas_brutas[min(idx, len(bandas_brutas) - 1)] or 0.0), 0.0, 1.0)
                    for idx in range(NUMERO_BANDAS_VOZ)
                ]
            else:
                alvos = [
                    _limitar_intervalo(alvo_nivel * max(0.25, 1.0 - (idx / float(NUMERO_BANDAS_VOZ)) * 0.68), 0.0, 1.0)
                    for idx in range(NUMERO_BANDAS_VOZ)
                ]

            for idx in range(NUMERO_BANDAS_VOZ):
                atual = self._bandas_suavizadas[idx]
                alvo_b = alvos[idx]
                fator_b = 0.58 if alvo_b > atual else 0.20
                novo_b = atual + (alvo_b - atual) * fator_b
                self._bandas_suavizadas[idx] = 0.0 if novo_b < 0.004 else _limitar_intervalo(novo_b, 0.0, 1.0)

        self.setNeedsDisplay_(True)
        return True

    def _desenhar_gradiente_radial(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        raio_inicial: float,
        raio_final: float,
        paradas_cor: list[tuple[float, float, float, float, float]],
    ) -> None:
        """
        Renderiza um gradiente radial suave via CGGradientCreateWithColors.
        Cada item de `paradas_cor` contém (posicao, r_255, g_255, b_255, alpha).
        """
        if raio_final <= max(0.5, raio_inicial):
            return

        cores_cg = []
        posicoes = []
        for posicao, vermelho, verde, azul, opacidade in paradas_cor:
            opacidade_segura = _limitar_intervalo(opacidade, 0.0, 1.0)
            cor_cg = Quartz.CGColorCreate(
                self._espaco_cor,
                (vermelho / 255.0, verde / 255.0, azul / 255.0, opacidade_segura),
            )
            cores_cg.append(cor_cg)
            posicoes.append(_limitar_intervalo(posicao, 0.0, 1.0))

        gradiente = Quartz.CGGradientCreateWithColors(self._espaco_cor, cores_cg, posicoes)
        if gradiente is None:
            return

        ponto_central = Quartz.CGPointMake(centro_x, centro_y)
        # Opção 0 garante que nada seja pintado além de raio_final (sem corte nas bordas).
        Quartz.CGContextDrawRadialGradient(
            contexto_cg,
            gradiente,
            ponto_central,
            max(0.0, raio_inicial),
            ponto_central,
            raio_final,
            0,
        )

    def _adicionar_retangulo_arredondado(
        self,
        contexto_cg,
        pos_x: float,
        pos_y: float,
        largura: float,
        altura: float,
        raio: float,
    ) -> None:
        """Constrói caminho CoreGraphics de retângulo com cantos arredondados perfeitos."""
        raio_lim = min(raio, largura * 0.5, altura * 0.5)
        caminho = Quartz.CGPathCreateWithRoundedRect(
            Quartz.CGRectMake(pos_x, pos_y, largura, altura),
            raio_lim,
            raio_lim,
            None,
        )
        Quartz.CGContextAddPath(contexto_cg, caminho)

    def _desenhar_capsula_base(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> tuple[float, float, float, float]:
        """Desenha cápsula flutuante estilo SuperWhisper dentro de 220x220 sem tocar bordas."""
        largura_cap = 166.0 * fator_escala
        altura_cap = 46.0 * fator_escala
        pos_x = centro_x - (largura_cap * 0.5)
        pos_y = centro_y - (altura_cap * 0.5)
        raio_cap = altura_cap * 0.5

        Quartz.CGContextSaveGState(contexto_cg)
        # Sombra sutil centralizada dentro da área (longe das bordas 0 e 219)
        cor_sombra = Quartz.CGColorCreate(
            self._espaco_cor,
            (0.0, 0.0, 0.0, 0.32 * opacidade_escala),
        )
        Quartz.CGContextSetShadowWithColor(
            contexto_cg, Quartz.CGSizeMake(0.0, -3.0), 8.0, cor_sombra
        )
        self._adicionar_retangulo_arredondado(
            contexto_cg, pos_x, pos_y, largura_cap, altura_cap, raio_cap
        )
        Quartz.CGContextSetRGBFillColor(
            contexto_cg, 17.0 / 255.0, 19.0 / 255.0, 24.0 / 255.0, 0.90 * opacidade_escala
        )
        Quartz.CGContextFillPath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)

        # Borda especular translúcida estilo vidro escuro macOS
        Quartz.CGContextSaveGState(contexto_cg)
        self._adicionar_retangulo_arredondado(
            contexto_cg, pos_x + 0.5, pos_y + 0.5, largura_cap - 1.0, altura_cap - 1.0, raio_cap
        )
        Quartz.CGContextSetLineWidth(contexto_cg, 1.15)
        Quartz.CGContextSetRGBStrokeColor(
            contexto_cg, 1.0, 1.0, 1.0, 0.18 * opacidade_escala
        )
        Quartz.CGContextStrokePath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)
        return pos_x, pos_y, largura_cap, altura_cap

    def _desenhar_barras_onda_superwhisper(
        self,
        contexto_cg,
        inicio_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        modo: str,
        opacidade_escala: float = 1.0,
    ) -> None:
        """Renderiza 11 barras verticais fluidas estilo SuperWhisper reativas à voz."""
        total_barras = 11
        largura_barra = 3.2
        espacamento = 4.2
        altura_max = 23.0
        altura_min = 4.5

        for idx in range(total_barras):
            distancia_centro = abs(idx - (total_barras - 1) * 0.5) / ((total_barras - 1) * 0.5)
            envelope_simetrico = max(0.32, 1.0 - (distancia_centro ** 1.45) * 0.55)

            if modo == "listening":
                onda = 0.5 + 0.5 * math.sin(tempo_decorrido * 7.8 - idx * 0.72)
                onda_sec = 0.5 + 0.5 * math.cos(tempo_decorrido * 4.9 + idx * 0.95)
                energia = _limitar_intervalo(
                    (0.14 + nivel_voz * 0.86) * (0.45 + 0.35 * onda + 0.20 * onda_sec) * envelope_simetrico,
                    0.06,
                    1.0,
                )
                r, g, b = (255.0 / 255.0, (244.0 - nivel_voz * 100.0) / 255.0, (244.0 - nivel_voz * 120.0) / 255.0)
            else:
                onda_proc = 0.5 + 0.5 * math.sin(tempo_decorrido * 6.2 - idx * 0.65)
                energia = _limitar_intervalo((0.20 + 0.55 * onda_proc) * envelope_simetrico, 0.10, 0.88)
                r, g, b = (253.0 / 255.0, 211.0 / 255.0, 128.0 / 255.0)

            alt = altura_min + (altura_max - altura_min) * energia
            bx = inicio_x + idx * (largura_barra + espacamento)
            by = centro_y - (alt * 0.5)
            Quartz.CGContextSetRGBFillColor(
                contexto_cg, r, g, b, (0.72 + 0.26 * energia) * opacidade_escala
            )
            self._adicionar_retangulo_arredondado(
                contexto_cg, bx, by, largura_barra, alt, largura_barra * 0.5
            )
            Quartz.CGContextFillPath(contexto_cg)

    def _desenhar_icone_microfone(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        opacidade_escala: float = 1.0,
    ) -> None:
        """Desenha microfone minimalista ao lado do LED vermelho pulsante."""
        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.88 * opacidade_escala)
        Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, 0.88 * opacidade_escala)
        Quartz.CGContextSetLineWidth(contexto_cg, 1.35)
        Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
        # Corpo do microfone
        self._adicionar_retangulo_arredondado(
            contexto_cg, centro_x - 2.4, centro_y - 1.2, 4.8, 8.2, 2.4
        )
        Quartz.CGContextFillPath(contexto_cg)
        # Arco inferior + haste
        Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y + 1.4, 4.7, math.pi, 0.0, 1)
        Quartz.CGContextStrokePath(contexto_cg)
        Quartz.CGContextMoveToPoint(contexto_cg, centro_x, centro_y - 3.3)
        Quartz.CGContextAddLineToPoint(contexto_cg, centro_x, centro_y - 6.0)
        Quartz.CGContextStrokePath(contexto_cg)
        Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 2.6, centro_y - 6.0)
        Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 2.6, centro_y - 6.0)
        Quartz.CGContextStrokePath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)

    def _desenhar_barras_gemini_brancas(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        """
        Renderiza 25 barras verticais em branco puro (#FFFFFF) com largura dobrada (440px),
        sem cápsula/fundo/borda e com efeito sanfona 100% reativo à voz real:
        - Silêncio: apenas o miolo central calmo indicando que o microfone está pronto.
        - Fala baixa: abre suavemente para os lados acompanhando as frequências reais.
        - Fala forte: expande até as laterais (~335px) e atinge até ~86px de altura no centro.
        """
        Quartz.CGContextSaveGState(contexto_cg)
        cor_sombra = Quartz.CGColorCreate(
            self._espaco_cor,
            (0.0, 0.0, 0.0, 0.36 * opacidade_escala),
        )
        Quartz.CGContextSetShadowWithColor(
            contexto_cg,
            Quartz.CGSizeMake(0.0, -1.0),
            5.0,
            cor_sombra,
        )

        if modo == "processing":
            # Processamento (sem gravação ativa): 7 barras centrais pulsando discretamente
            total_proc = 7
            largura_p = 4.6 * fator_escala
            espaco_p = 7.2 * fator_escala
            largura_total_p = (total_proc * largura_p) + ((total_proc - 1) * espaco_p)
            inicio_x_p = centro_x - (largura_total_p * 0.5)
            for idx in range(total_proc):
                dist_norm = abs(idx - 3) / 3.0
                envelope = max(0.32, 1.0 - (dist_norm ** 1.3) * 0.65)
                pulso = 0.5 + 0.5 * math.sin(tempo_decorrido * 4.4 - idx * 0.65)
                alt = (12.0 + 34.0 * pulso * envelope) * fator_escala
                bx = inicio_x_p + idx * (largura_p + espaco_p)
                by = centro_y - (alt * 0.5)
                alfa = (0.50 + 0.45 * pulso) * opacidade_escala
                Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, alfa)
                self._adicionar_retangulo_arredondado(
                    contexto_cg, bx, by, largura_p, alt, largura_p * 0.5
                )
                Quartz.CGContextFillPath(contexto_cg)
            Quartz.CGContextRestoreGState(contexto_cg)
            return

        total_barras = 25
        indice_central = 12
        abertura = self._abertura_sanfona if modo == "listening" else min(1.0, nivel_voz * 1.35)
        bandas = self._bandas_suavizadas if modo == "listening" else self._bandas_congeladas

        largura_barra = 4.6 * fator_escala
        # Espaçamento elástico sanfona: recolhe no silêncio e abre lateralmente com a voz
        espacamento = (4.6 + (4.4 * abertura)) * fator_escala
        largura_total = (total_barras * largura_barra) + ((total_barras - 1) * espacamento)
        inicio_x = centro_x - (largura_total * 0.5)

        raio_ativo = 0.17 + (0.83 * abertura)
        em_silencio = nivel_voz < 0.02

        for idx in range(total_barras):
            dist_idx = abs(idx - indice_central)
            dist_norm = dist_idx / float(indice_central)

            if dist_norm <= raio_ativo:
                peso_lateral = 1.0
            else:
                peso_lateral = max(0.0, 1.0 - ((dist_norm - raio_ativo) / 0.14))

            if peso_lateral <= 0.01:
                continue

            banda_real = bandas[dist_idx] if dist_idx < len(bandas) else 0.0
            banda_vizinha = bandas[max(0, dist_idx - 1)] if dist_idx > 0 else banda_real
            energia_voz = _limitar_intervalo(
                (0.68 * banda_real) + (0.20 * banda_vizinha) + (0.12 * nivel_voz),
                0.0,
                1.0,
            )
            envelope = max(0.24, 1.0 - (dist_norm ** 1.25) * 0.62)

            if em_silencio and modo == "listening":
                # Microfone aberto em silêncio: apenas o miolo discreto e calmo (sem animação rodando)
                respiracao = 1.0 + 0.08 * math.sin(tempo_decorrido * 2.1 - dist_idx * 0.5)
                alt = (10.0 + (4.0 * max(0.0, 1.0 - dist_norm * 3.0)) * respiracao) * peso_lateral * fator_escala
                alfa_barra = (0.42 + 0.36 * max(0.0, 1.0 - dist_norm * 3.2)) * peso_lateral * opacidade_escala
            else:
                alt = (10.0 + 76.0 * (energia_voz ** 0.82) * envelope) * peso_lateral * fator_escala
                alfa_base = 0.38 + 0.62 * max(energia_voz, 0.48 if dist_idx <= 1 else 0.0)
                alfa_barra = alfa_base * peso_lateral * opacidade_escala

            bx = inicio_x + idx * (largura_barra + espacamento)
            by = centro_y - (alt * 0.5)
            Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, _limitar_intervalo(alfa_barra, 0.0, 1.0))
            self._adicionar_retangulo_arredondado(
                contexto_cg, bx, by, largura_barra, alt, largura_barra * 0.5
            )
            Quartz.CGContextFillPath(contexto_cg)

        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_curvas_ondas_separadas(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        bandas: list[float],
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        """
        Desenha 3 ondas contínuas separadas em branco puro (#FFFFFF) reagindo
        de forma independente ao grave, médio e agudo da voz real.
        """
        grave, medio, agudo = self._calcular_faixas_suavizadas(bandas, nivel_voz)
        if modo == "processing":
            grave, medio, agudo = 0.38, 0.28, 0.20

        largura_util = 326.0 * fator_escala
        inicio_x = centro_x - (largura_util * 0.5)
        passos = 88

        camadas = (
            # (energia, frequencia_espacial, velocidade, fase, espessura, opacidade_base)
            (grave, 2.1, 6.2, 0.0, 3.2, 0.96),
            (medio, 3.8, -8.4, 1.35, 2.1, 0.72),
            (agudo, 6.1, 11.2, 2.6, 1.4, 0.48),
        )

        Quartz.CGContextSaveGState(contexto_cg)
        cor_sombra = Quartz.CGColorCreate(
            self._espaco_cor,
            (0.0, 0.0, 0.0, 0.38 * opacidade_escala),
        )
        Quartz.CGContextSetShadowWithColor(
            contexto_cg, Quartz.CGSizeMake(0.0, -1.0), 5.0, cor_sombra
        )
        Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
        Quartz.CGContextSetLineJoin(contexto_cg, Quartz.kCGLineJoinRound)

        for energia, freq, velocidade, fase, espessura, alfa_base in camadas:
            # Em silêncio absoluto fica um traço sereno no centro (~2px) sinalizando microfone pronto
            if energia < 0.02 and modo == "listening":
                amplitude = 2.0 * fator_escala
                alfa_final = alfa_base * 0.52 * opacidade_escala
            else:
                amplitude = (4.0 + 42.0 * (energia ** 0.78)) * fator_escala
                alfa_final = alfa_base * (0.55 + 0.45 * energia) * opacidade_escala

            Quartz.CGContextSetLineWidth(contexto_cg, espessura * fator_escala)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, _limitar_intervalo(alfa_final, 0.0, 1.0))

            for passo in range(passos + 1):
                t = passo / float(passos)
                px = inicio_x + (largura_util * t)
                envelope = math.sin(math.pi * t) ** 1.55
                angulo = (t * freq * 2.0 * math.pi) - (tempo_decorrido * velocidade) + fase
                py = centro_y + (math.sin(angulo) * amplitude * envelope)
                if passo == 0:
                    Quartz.CGContextMoveToPoint(contexto_cg, px, py)
                else:
                    Quartz.CGContextAddLineToPoint(contexto_cg, px, py)
            Quartz.CGContextStrokePath(contexto_cg)

        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_barras_wave_fluido(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        bandas: list[float],
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        """19 barras verticais brancas puras em onda fluida contínua modulada pela voz real."""
        total = 19
        largura_barra = 4.8 * fator_escala
        espacamento = 8.4 * fator_escala
        largura_total = (total * largura_barra) + ((total - 1) * espacamento)
        inicio_x = centro_x - (largura_total * 0.5)

        Quartz.CGContextSaveGState(contexto_cg)
        cor_sombra = Quartz.CGColorCreate(self._espaco_cor, (0.0, 0.0, 0.0, 0.36 * opacidade_escala))
        Quartz.CGContextSetShadowWithColor(contexto_cg, Quartz.CGSizeMake(0.0, -1.0), 5.0, cor_sombra)

        for idx in range(total):
            dist_idx = abs(idx - (total - 1) * 0.5)
            dist_norm = dist_idx / ((total - 1) * 0.5)
            envelope = max(0.22, 1.0 - (dist_norm ** 1.35) * 0.72)
            idx_banda = min(len(bandas) - 1, int(round(dist_norm * (len(bandas) - 1)))) if bandas else 0
            energia_banda = bandas[idx_banda] if bandas else nivel_voz
            energia = 0.48 if modo == "processing" else max(energia_banda, nivel_voz * 0.55)
            onda = 0.5 + 0.5 * math.sin(tempo_decorrido * 5.6 - idx * 0.54)
            onda_sec = 0.5 + 0.5 * math.cos(tempo_decorrido * 3.8 + idx * 0.42)

            if modo == "listening" and nivel_voz < 0.02:
                alt = (10.0 + 10.0 * onda * envelope) * fator_escala
                alfa = (0.42 + 0.34 * onda) * opacidade_escala
            else:
                alt = (10.0 + 76.0 * (0.20 + 0.80 * energia) * (0.48 + 0.34 * onda + 0.18 * onda_sec) * envelope) * fator_escala
                alfa = (0.55 + 0.45 * max(energia, onda * 0.6)) * opacidade_escala

            bx = inicio_x + idx * (largura_barra + espacamento)
            by = centro_y - (alt * 0.5)
            Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, _limitar_intervalo(alfa, 0.0, 1.0))
            self._adicionar_retangulo_arredondado(contexto_cg, bx, by, largura_barra, alt, largura_barra * 0.5)
            Quartz.CGContextFillPath(contexto_cg)

        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_gemini_barras_minimal(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        bandas: list[float],
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        """Estilo minimalista de 13 barras verticais brancas puras em arco."""
        total = 13
        largura_barra = 5.2 * fator_escala
        espacamento = 8.0 * fator_escala
        largura_total = (total * largura_barra) + ((total - 1) * espacamento)
        inicio_x = centro_x - (largura_total * 0.5)

        Quartz.CGContextSaveGState(contexto_cg)
        cor_sombra = Quartz.CGColorCreate(self._espaco_cor, (0.0, 0.0, 0.0, 0.36 * opacidade_escala))
        Quartz.CGContextSetShadowWithColor(contexto_cg, Quartz.CGSizeMake(0.0, -1.0), 5.0, cor_sombra)

        for idx in range(total):
            dist_norm = abs(idx - 6) / 6.0
            envelope = max(0.24, 1.0 - (dist_norm ** 1.3) * 0.68)
            idx_banda = min(len(bandas) - 1, int(abs(idx - 6) * 2)) if bandas else 0
            energia = 0.45 if modo == "processing" else max(bandas[idx_banda] if bandas else 0.0, nivel_voz * 0.6)
            onda = 0.5 + 0.5 * math.sin(tempo_decorrido * 5.0 - idx * 0.62)
            alt = (12.0 + 74.0 * max(0.16, energia) * (0.55 + 0.45 * onda) * envelope) * fator_escala
            alfa = (0.62 + 0.38 * max(energia, envelope * 0.4)) * opacidade_escala
            bx = inicio_x + idx * (largura_barra + espacamento)
            by = centro_y - (alt * 0.5)
            Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, _limitar_intervalo(alfa, 0.0, 1.0))
            self._adicionar_retangulo_arredondado(contexto_cg, bx, by, largura_barra, alt, largura_barra * 0.5)
            Quartz.CGContextFillPath(contexto_cg)

        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_capsula_classica(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        """Restaura o estilo clássico anterior (cápsula escura com LED/spinner e barras)."""
        pos_x, _pos_y, _largura, _altura = self._desenhar_capsula_base(
            contexto_cg, centro_x, centro_y, opacidade_escala=opacidade_escala, fator_escala=fator_escala
        )
        if modo == "listening":
            pulso = 0.5 + 0.5 * math.sin(tempo_decorrido * 3.8)
            cx_led = pos_x + 20.0 * fator_escala
            self._desenhar_gradiente_radial(
                contexto_cg,
                cx_led,
                centro_y,
                0.0,
                (11.0 + nivel_voz * 5.0) * fator_escala,
                [
                    (0.0, 239.0, 68.0, 68.0, (0.48 + 0.25 * pulso) * opacidade_escala),
                    (0.55, 220.0, 38.0, 38.0, 0.16 * opacidade_escala),
                    (1.0, 220.0, 38.0, 38.0, 0.0),
                ],
            )
            Quartz.CGContextSetRGBFillColor(contexto_cg, 239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0, 0.96 * opacidade_escala)
            Quartz.CGContextAddArc(contexto_cg, cx_led, centro_y, (4.8 + nivel_voz * 0.9) * fator_escala, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
            self._desenhar_icone_microfone(contexto_cg, pos_x + 39.0 * fator_escala, centro_y, opacidade_escala=opacidade_escala)
        else:
            cx_giratorio = pos_x + 24.0 * fator_escala
            ang_ini = -(tempo_decorrido * 4.4) % (2.0 * math.pi)
            ang_fim = ang_ini - (math.pi * 0.85)
            Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
            Quartz.CGContextSetLineWidth(contexto_cg, 1.8)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 245.0 / 255.0, 158.0 / 255.0, 11.0 / 255.0, 0.24 * opacidade_escala)
            Quartz.CGContextAddArc(contexto_cg, cx_giratorio, centro_y, 7.5 * fator_escala, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(contexto_cg)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 251.0 / 255.0, 191.0 / 255.0, 36.0 / 255.0, 0.95 * opacidade_escala)
            Quartz.CGContextAddArc(contexto_cg, cx_giratorio, centro_y, 7.5 * fator_escala, ang_ini, ang_fim, 1)
            Quartz.CGContextStrokePath(contexto_cg)

        self._desenhar_barras_onda_superwhisper(
            contexto_cg,
            inicio_x=pos_x + 56.0 * fator_escala,
            centro_y=centro_y,
            tempo_decorrido=tempo_decorrido,
            nivel_voz=nivel_voz,
            modo="listening" if modo == "listening" else "processing",
            opacidade_escala=opacidade_escala,
        )

    @objc.python_method
    def _renderizar_estilo_ativo(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
        bandas: list[float],
        modo: str,
        opacidade_escala: float = 1.0,
        fator_escala: float = 1.0,
    ) -> None:
        estilo = self._obter_estilo_ativo()
        if estilo == "ondas_fluida":
            self._desenhar_curvas_ondas_separadas(
                contexto_cg, centro_x, centro_y, tempo_decorrido, nivel_voz, bandas, modo, opacidade_escala, fator_escala
            )
        elif estilo == "barras_wave":
            self._desenhar_barras_wave_fluido(
                contexto_cg, centro_x, centro_y, tempo_decorrido, nivel_voz, bandas, modo, opacidade_escala, fator_escala
            )
        elif estilo == "gemini_barras":
            self._desenhar_gemini_barras_minimal(
                contexto_cg, centro_x, centro_y, tempo_decorrido, nivel_voz, bandas, modo, opacidade_escala, fator_escala
            )
        elif estilo == "capsula_superwhisper":
            self._desenhar_capsula_classica(
                contexto_cg, centro_x, centro_y, tempo_decorrido, nivel_voz, modo, opacidade_escala, fator_escala
            )
        else:
            self._desenhar_barras_gemini_brancas(
                contexto_cg, centro_x, centro_y, tempo_decorrido, nivel_voz, modo, opacidade_escala, fator_escala
            )

    def _desenhar_modo_ouvindo(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
        nivel_voz: float,
    ) -> None:
        """Renderiza o estilo selecionado reagindo em tempo real à voz."""
        self._renderizar_estilo_ativo(
            contexto_cg,
            centro_x=centro_x,
            centro_y=centro_y,
            tempo_decorrido=tempo_decorrido,
            nivel_voz=nivel_voz,
            bandas=self._bandas_suavizadas,
            modo="listening",
            opacidade_escala=1.0,
            fator_escala=1.0,
        )

    def _desenhar_modo_processando(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        tempo_decorrido: float,
    ) -> None:
        """Renderiza o estilo selecionado em animação contínua suave de processamento."""
        self._renderizar_estilo_ativo(
            contexto_cg,
            centro_x=centro_x,
            centro_y=centro_y,
            tempo_decorrido=tempo_decorrido,
            nivel_voz=0.45,
            bandas=[0.38] * NUMERO_BANDAS_VOZ,
            modo="processing",
            opacidade_escala=1.0,
            fator_escala=1.0,
        )

    def _desenhar_modo_esvaindo(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        progresso: float,
    ) -> None:
        """Dissolução elegante em 0.35s contraindo o overlay até desaparecer."""
        progresso_seguro = _limitar_intervalo(progresso, 0.0, 1.0)
        fator_exponencial = math.exp(-3.6 * progresso_seguro) * (1.0 - progresso_seguro)
        if fator_exponencial <= 0.01:
            return
        fator_contracao = 1.0 - (0.24 * (progresso_seguro ** 1.15))
        self._renderizar_estilo_ativo(
            contexto_cg,
            centro_x=centro_x,
            centro_y=centro_y,
            tempo_decorrido=0.0,
            nivel_voz=self._nivel_congelado,
            bandas=self._bandas_congeladas,
            modo=self._modo_anterior_ativo,
            opacidade_escala=fator_exponencial,
            fator_escala=fator_contracao,
        )

    def drawRect_(self, retangulo_sujo):
        contexto_atual = NSGraphicsContext.currentContext()
        if contexto_atual is None:
            return

        contexto_cg = contexto_atual.CGContext()
        limites = self.bounds()
        Quartz.CGContextClearRect(contexto_cg, limites)

        if self._modo_visual == "idle":
            return

        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextSetAllowsAntialiasing(contexto_cg, True)
        Quartz.CGContextSetShouldAntialias(contexto_cg, True)

        largura = float(limites.size.width)
        altura = float(limites.size.height)
        centro_x = largura * 0.5
        centro_y = altura * 0.5
        agora = time.monotonic()
        tempo_decorrido = agora - self._instante_referencia

        if self._modo_visual == "listening":
            self._desenhar_modo_ouvindo(
                contexto_cg,
                centro_x,
                centro_y,
                tempo_decorrido,
                self._nivel_suavizado,
            )
        elif self._modo_visual == "processing":
            self._desenhar_modo_processando(
                contexto_cg,
                centro_x,
                centro_y,
                tempo_decorrido,
            )
        elif self._modo_visual == "esvaindo":
            progresso = (agora - self._instante_inicio_esvaimento) / DURACAO_DISSOLUCAO_SEGUNDOS
            self._desenhar_modo_esvaindo(
                contexto_cg,
                centro_x,
                centro_y,
                progresso,
            )

        Quartz.CGContextRestoreGState(contexto_cg)


class VisaoPontoStatusTopo(NSView):
    """Indicador compacto persistente no canto superior direito (mesmo com barra oculta)."""

    def initWithFrame_(self, quadro):
        self = objc.super(VisaoPontoStatusTopo, self).initWithFrame_(quadro)
        if self is None:
            return None
        self._modo_visual = "idle"
        self._instante_referencia = time.monotonic()
        return self

    def isOpaque(self):
        return False

    def definir_modo(self, modo: str) -> None:
        self._modo_visual = modo
        self.setNeedsDisplay_(True)

    def drawRect_(self, _retangulo_sujo):
        contexto_atual = NSGraphicsContext.currentContext()
        if contexto_atual is None:
            return
        contexto_cg = contexto_atual.CGContext()
        limites = self.bounds()
        Quartz.CGContextClearRect(contexto_cg, limites)
        if self._modo_visual == "listening":
            pulsacao = 0.5 + 0.5 * math.sin((time.monotonic() - self._instante_referencia) * 4.2)
            cor_base = (239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0)
            alfa_halo = 0.28 + 0.14 * pulsacao
            alfa_nucleo = 0.95
        elif self._modo_visual == "processing":
            pulsacao = 0.5 + 0.5 * math.sin((time.monotonic() - self._instante_referencia) * 4.2)
            cor_base = (245.0 / 255.0, 158.0 / 255.0, 11.0 / 255.0)
            alfa_halo = 0.28 + 0.14 * pulsacao
            alfa_nucleo = 0.95
        else:
            pulsacao = 0.0
            cor_base = (34.0 / 255.0, 197.0 / 255.0, 94.0 / 255.0)
            alfa_halo = 0.22
            alfa_nucleo = 0.88

        largura = float(limites.size.width)
        altura = float(limites.size.height)
        centro_x = largura * 0.5
        centro_y = altura * 0.5
        raio_halo = min(largura, altura) * (0.34 + 0.08 * pulsacao)
        raio_nucleo = min(largura, altura) * 0.24

        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextSetAllowsAntialiasing(contexto_cg, True)
        Quartz.CGContextSetRGBFillColor(contexto_cg, cor_base[0], cor_base[1], cor_base[2], alfa_halo)
        Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, raio_halo, 0.0, 2.0 * math.pi, 0)
        Quartz.CGContextFillPath(contexto_cg)

        Quartz.CGContextSetRGBFillColor(contexto_cg, cor_base[0], cor_base[1], cor_base[2], alfa_nucleo)
        Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, raio_nucleo, 0.0, 2.0 * math.pi, 0)
        Quartz.CGContextFillPath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)


class VisaoBolhaRecuperacao(NSView):
    """
    Bolha circular interativa com contagem regressiva tipo pizza (360° -> 0°)
    durante 40 segundos (configurável) após cada transcrição e efeito de estouro tipo balão.
    """

    def initWithFrame_(self, quadro):
        self = objc.super(VisaoBolhaRecuperacao, self).initWithFrame_(quadro)
        if self is None:
            return None
        self._ativo = False
        self._estourando = False
        self._falha_foco = False
        self._texto_recuperavel = ""
        self._duracao_segundos = DURACAO_PADRAO_BOLHA_SEGUNDOS
        self._instante_inicio = 0.0
        self._instante_estouro = 0.0
        self._ao_clicar = None
        return self

    def isOpaque(self):
        return False

    def acceptsFirstMouse_(self, _evento):
        """Permite clique único direto sem ativar o aplicativo nem roubar foco do campo."""
        return True

    def mouseDown_(self, _evento):
        if not self._ativo or self._estourando:
            return
        texto = self._texto_recuperavel
        retorno = self._ao_clicar
        self.iniciar_estouro()
        if retorno is not None:
            threading.Thread(
                target=self._executar_retorno_clique,
                args=(retorno, texto),
                name="CliqueBolhaRecuperacaoThread",
                daemon=True,
            ).start()

    @objc.python_method
    def _executar_retorno_clique(self, retorno, texto: str) -> None:
        try:
            retorno(texto)
        except Exception as erro:
            print(f"[OVERLAY] Aviso ao executar ação da bolha pós-fala: {erro}")

    @objc.python_method
    def exibir(
        self,
        texto: str,
        falha_foco: bool = False,
        duracao_segundos: float = DURACAO_PADRAO_BOLHA_SEGUNDOS,
        ao_clicar=None,
    ) -> None:
        """Ativa a contagem circular em formato de fatia de pizza regressiva."""
        self._texto_recuperavel = texto or ""
        self._falha_foco = bool(falha_foco)
        self._duracao_segundos = max(1.0, float(duracao_segundos or DURACAO_PADRAO_BOLHA_SEGUNDOS))
        self._ao_clicar = ao_clicar
        self._instante_inicio = time.monotonic()
        self._instante_estouro = 0.0
        self._estourando = False
        self._ativo = True
        self.setNeedsDisplay_(True)

    @objc.python_method
    def iniciar_estouro(self) -> None:
        """Dispara a animação rápida de estouro estilo balão com gotículas radiais."""
        if not self._ativo or self._estourando:
            return
        self._estourando = True
        self._instante_estouro = time.monotonic()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def ocultar_imediato(self) -> None:
        """Oculta a bolha imediatamente sem animação."""
        self._ativo = False
        self._estourando = False
        self._texto_recuperavel = ""
        self._ao_clicar = None
        self.setNeedsDisplay_(True)

    @objc.python_method
    def atualizar_animacao(self) -> bool:
        """Atualiza um quadro da contagem ou do estouro; retorna False quando encerrar."""
        if not self._ativo and not self._estourando:
            return False

        agora = time.monotonic()
        if self._estourando:
            decorrido_estouro = agora - self._instante_estouro
            if decorrido_estouro >= DURACAO_ESTOURAR_BOLHA_SEGUNDOS:
                self._ativo = False
                self._estourando = False
                self._texto_recuperavel = ""
                self._ao_clicar = None
                self.setNeedsDisplay_(True)
                return False
            self.setNeedsDisplay_(True)
            return True

        decorrido = agora - self._instante_inicio
        if decorrido >= self._duracao_segundos:
            self.iniciar_estouro()
            return True

        self.setNeedsDisplay_(True)
        return True

    @objc.python_method
    def _desenhar_icone_prancheta(
        self,
        contexto_cg,
        centro_x: float,
        centro_y: float,
        opacidade_escala: float = 1.0,
    ) -> None:
        """Desenha símbolo minimalista de cópia rápida no centro do círculo."""
        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextSetRGBStrokeColor(
            contexto_cg, 1.0, 1.0, 1.0, 0.92 * opacidade_escala
        )
        Quartz.CGContextSetLineWidth(contexto_cg, 1.2)
        Quartz.CGContextSetLineJoin(contexto_cg, Quartz.kCGLineJoinRound)
        Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)

        # Cartão traseiro e frontal
        caminho_frente = Quartz.CGPathCreateWithRoundedRect(
            Quartz.CGRectMake(centro_x - 3.6, centro_y - 4.4, 6.8, 8.2),
            1.4,
            1.4,
            None,
        )
        Quartz.CGContextAddPath(contexto_cg, caminho_frente)
        Quartz.CGContextStrokePath(contexto_cg)

        # Presilha superior da prancheta
        Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 1.6, centro_y + 4.3)
        Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 1.4, centro_y + 4.3)
        Quartz.CGContextStrokePath(contexto_cg)

        # Duas linhas internas sugerindo texto copiado
        Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 1.8, centro_y + 0.5)
        Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 1.5, centro_y + 0.5)
        Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 1.8, centro_y - 1.8)
        Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 1.1, centro_y - 1.8)
        Quartz.CGContextStrokePath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)

    def drawRect_(self, _retangulo_sujo):
        contexto_atual = NSGraphicsContext.currentContext()
        if contexto_atual is None:
            return
        contexto_cg = contexto_atual.CGContext()
        limites = self.bounds()
        Quartz.CGContextClearRect(contexto_cg, limites)

        if not self._ativo and not self._estourando:
            return

        largura = float(limites.size.width)
        altura = float(limites.size.height)
        centro_x = largura * 0.5
        centro_y = altura * 0.5
        raio_disco = min(largura, altura) * 0.295  # ~15.3px em 52x52 (borda livre)
        agora = time.monotonic()

        Quartz.CGContextSaveGState(contexto_cg)
        Quartz.CGContextSetAllowsAntialiasing(contexto_cg, True)
        Quartz.CGContextSetShouldAntialias(contexto_cg, True)

        if self._falha_foco:
            cor_fatia = (249.0 / 255.0, 115.0 / 255.0, 22.0 / 255.0, 0.80)
            cor_base = (38.0 / 255.0, 20.0 / 255.0, 14.0 / 255.0, 0.72)
            cor_borda = (253.0 / 255.0, 186.0 / 255.0, 116.0 / 255.0, 0.82)
            cor_gota = (251.0 / 255.0, 146.0 / 255.0, 60.0 / 255.0)
        else:
            cor_fatia = (52.0 / 255.0, 211.0 / 255.0, 153.0 / 255.0, 0.58)
            cor_base = (17.0 / 255.0, 22.0 / 255.0, 28.0 / 255.0, 0.56)
            cor_borda = (1.0, 1.0, 1.0, 0.44)
            cor_gota = (110.0 / 255.0, 231.0 / 255.0, 183.0 / 255.0)

        if self._estourando:
            progresso = _limitar_intervalo(
                (agora - self._instante_estouro) / DURACAO_ESTOURAR_BOLHA_SEGUNDOS,
                0.0,
                1.0,
            )
            opacidade_estouro = max(0.0, 1.0 - (progresso ** 1.2))
            if progresso < 0.48:
                raio_onda = min(
                    min(largura, altura) * 0.40,
                    raio_disco * (1.0 + 0.30 * progresso),
                )
                Quartz.CGContextSetLineWidth(contexto_cg, 1.6 * (1.0 - progresso))
                Quartz.CGContextSetRGBStrokeColor(
                    contexto_cg,
                    cor_gota[0],
                    cor_gota[1],
                    cor_gota[2],
                    0.75 * opacidade_estouro,
                )
                Quartz.CGContextAddArc(
                    contexto_cg, centro_x, centro_y, raio_onda, 0.0, 2.0 * math.pi, 0
                )
                Quartz.CGContextStrokePath(contexto_cg)

            total_gotas = 8
            raio_max_gota = (min(largura, altura) * 0.5) - 3.2
            distancia_gota = min(
                raio_max_gota,
                raio_disco * (0.55 + 0.82 * progresso),
            )
            raio_gota = max(0.7, 2.3 * (1.0 - 0.65 * progresso))
            for idx in range(total_gotas):
                angulo = (2.0 * math.pi * idx) / total_gotas + 0.2
                gx = centro_x + math.cos(angulo) * distancia_gota
                gy = centro_y + math.sin(angulo) * distancia_gota
                Quartz.CGContextSetRGBFillColor(
                    contexto_cg,
                    cor_gota[0],
                    cor_gota[1],
                    cor_gota[2],
                    0.92 * opacidade_estouro,
                )
                Quartz.CGContextAddArc(
                    contexto_cg, gx, gy, raio_gota, 0.0, 2.0 * math.pi, 0
                )
                Quartz.CGContextFillPath(contexto_cg)

            Quartz.CGContextRestoreGState(contexto_cg)
            return

        # Base circular translúcida fosca
        Quartz.CGContextSetRGBFillColor(contexto_cg, *cor_base)
        Quartz.CGContextAddArc(
            contexto_cg, centro_x, centro_y, raio_disco, 0.0, 2.0 * math.pi, 0
        )
        Quartz.CGContextFillPath(contexto_cg)

        # Fatia de pizza regressiva no sentido horário (360° -> 0° ao longo da duração configurada)
        fracao_restante = _limitar_intervalo(
            1.0 - ((agora - self._instante_inicio) / self._duracao_segundos),
            0.0,
            1.0,
        )
        if fracao_restante > 0.005:
            Quartz.CGContextSetRGBFillColor(contexto_cg, *cor_fatia)
            if fracao_restante >= 0.995:
                Quartz.CGContextAddArc(
                    contexto_cg, centro_x, centro_y, raio_disco - 0.8, 0.0, 2.0 * math.pi, 0
                )
                Quartz.CGContextFillPath(contexto_cg)
            else:
                angulo_topo = math.pi * 0.5
                angulo_inicial = angulo_topo - (1.0 - fracao_restante) * (2.0 * math.pi)
                angulo_final = angulo_topo - (2.0 * math.pi)
                Quartz.CGContextMoveToPoint(contexto_cg, centro_x, centro_y)
                Quartz.CGContextAddArc(
                    contexto_cg,
                    centro_x,
                    centro_y,
                    raio_disco - 0.8,
                    angulo_inicial,
                    angulo_final,
                    1,
                )
                Quartz.CGContextClosePath(contexto_cg)
                Quartz.CGContextFillPath(contexto_cg)

        # Anel de acabamento translúcido e ícone central
        Quartz.CGContextSetLineWidth(contexto_cg, 1.1)
        Quartz.CGContextSetRGBStrokeColor(contexto_cg, *cor_borda)
        Quartz.CGContextAddArc(
            contexto_cg, centro_x, centro_y, raio_disco, 0.0, 2.0 * math.pi, 0
        )
        Quartz.CGContextStrokePath(contexto_cg)

        self._desenhar_icone_prancheta(
            contexto_cg,
            centro_x,
            centro_y,
            opacidade_escala=0.95 if self._falha_foco else 0.85,
        )
        Quartz.CGContextRestoreGState(contexto_cg)


class VisaoToastNotificacao(NSView):
    """
    Pilha animada de toasts ('prédio/escadinha') no canto superior direito com efeito
    gaveta (entra da direita para a esquerda e sai deslizando de volta para a gaveta,
    sem explosão). Suporta barra de progresso no background com semáforo
    Verde (0-30%) -> Amarelo (30-70%) -> Vermelho (70-100%) e clique direto sem foco.
    """

    def initWithFrame_(self, quadro):
        self = objc.super(VisaoToastNotificacao, self).initWithFrame_(quadro)
        if self is None:
            return None
        self._itens: list[dict] = []
        self._proximo_id = 1
        self._estilo_forcado: Optional[str] = None
        self._tema_cor_forcado: Optional[str] = None
        self._max_visiveis_forcado: Optional[int] = None
        self._barra_progresso_forcada: Optional[bool] = None
        self._id_hover: Optional[int] = None
        self._hover_botao_fechar: bool = False
        self._area_rastreamento = None
        self._espaco_cor = Quartz.CGColorSpaceCreateDeviceRGB()
        self._instalar_rastreamento_mouse()
        return self

    def isOpaque(self):
        return False

    def acceptsFirstMouse_(self, _evento):
        """Permite clicar no toast (fechar ou copiar) sem ativar o app nem roubar foco do editor."""
        return True

    @objc.python_method
    def _instalar_rastreamento_mouse(self) -> None:
        if NSTrackingArea is None:
            return
        try:
            if self._area_rastreamento is not None:
                self.removeTrackingArea_(self._area_rastreamento)
            opcoes = (
                NSTrackingMouseEnteredAndExited
                | NSTrackingMouseMoved
                | NSTrackingActiveAlways
                | NSTrackingInVisibleRect
            )
            area = NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(), opcoes, self, None
            )
            self.addTrackingArea_(area)
            self._area_rastreamento = area
        except Exception:
            pass

    def updateTrackingAreas(self):
        objc.super(VisaoToastNotificacao, self).updateTrackingAreas()
        self._instalar_rastreamento_mouse()

    @objc.python_method
    def _calcular_geometria_item(
        self,
        item: dict,
        largura_cartao: float,
        altura_cartao: float,
        altura_total: float,
        margem: float = 4.0,
    ) -> tuple[float, float, float, float, float, float, float]:
        altura_util = altura_cartao - 4.0
        cartao_x = MARGEM_RECUO_ESQUERDA_TOAST + margem + float(item["deslocamento_x"])
        cartao_y = altura_total - altura_cartao - margem - float(item["deslocamento_y"])
        btn_tam = 18.0
        btn_x = cartao_x + 5.0
        btn_y = cartao_y + altura_util - btn_tam - 5.0
        return (cartao_x, cartao_y, largura_cartao, altura_util, btn_x, btn_y, btn_tam)

    @objc.python_method
    def _largura_cartao_efetiva(self, largura_view: float, margem: float = 4.0) -> float:
        return max(120.0, float(largura_view) - MARGEM_RECUO_ESQUERDA_TOAST - (margem * 2.0))

    @objc.python_method
    def _atualizar_hover_ponto(self, px: float, py: float) -> None:
        estilo = self._obter_estilo_toast()
        compacto = estilo == "compacto_minimal"
        altura_cartao = ALTURA_TOAST_COMPACTO if compacto else ALTURA_TOAST
        margem = 4.0
        limites = self.bounds()
        largura_cartao = self._largura_cartao_efetiva(float(limites.size.width), margem)
        altura_total = float(limites.size.height)

        novo_id_hover: Optional[int] = None
        novo_hover_fechar = False
        for item in self._itens:
            if item.get("saindo"):
                continue
            cartao_x, cartao_y, larg, alt_util, btn_x, btn_y, btn_tam = (
                self._calcular_geometria_item(
                    item, largura_cartao, altura_cartao, altura_total, margem
                )
            )
            if cartao_x <= px <= (cartao_x + larg) and cartao_y <= py <= (cartao_y + alt_util):
                novo_id_hover = int(item["id"])
                novo_hover_fechar = (
                    (btn_x - 4.0) <= px <= (btn_x + btn_tam + 4.0)
                    and (btn_y - 4.0) <= py <= (btn_y + btn_tam + 4.0)
                )
                break

        if novo_id_hover != self._id_hover or novo_hover_fechar != self._hover_botao_fechar:
            self._id_hover = novo_id_hover
            self._hover_botao_fechar = novo_hover_fechar
            self.setNeedsDisplay_(True)

    def mouseEntered_(self, evento):
        try:
            ponto = self.convertPoint_fromView_(evento.locationInWindow(), None)
            self._atualizar_hover_ponto(float(ponto.x), float(ponto.y))
        except Exception:
            pass

    def mouseMoved_(self, evento):
        try:
            ponto = self.convertPoint_fromView_(evento.locationInWindow(), None)
            self._atualizar_hover_ponto(float(ponto.x), float(ponto.y))
        except Exception:
            pass

    def mouseExited_(self, _evento):
        if self._id_hover is not None or self._hover_botao_fechar:
            self._id_hover = None
            self._hover_botao_fechar = False
            self.setNeedsDisplay_(True)

    def mouseDown_(self, evento):
        """
        Clique no botão `×` (canto superior esquerdo) fecha sem executar ação.
        Clique no corpo: se for toast clicável (ex.: recuperação 60s), executa ação e recolhe;
        qualquer outro toast recolhe imediatamente para a gaveta ao ser clicado.
        """
        if not self._itens:
            return
        try:
            ponto = self.convertPoint_fromView_(evento.locationInWindow(), None)
            px = float(ponto.x)
            py = float(ponto.y)
        except Exception:
            return

        estilo = self._obter_estilo_toast()
        compacto = estilo == "compacto_minimal"
        altura_cartao = ALTURA_TOAST_COMPACTO if compacto else ALTURA_TOAST
        margem = 4.0
        limites = self.bounds()
        largura_cartao = self._largura_cartao_efetiva(float(limites.size.width), margem)
        altura_total = float(limites.size.height)

        for item in self._itens:
            if item.get("saindo"):
                continue
            cartao_x, cartao_y, larg, alt_util, btn_x, btn_y, btn_tam = (
                self._calcular_geometria_item(
                    item, largura_cartao, altura_cartao, altura_total, margem
                )
            )
            if not (
                cartao_x <= px <= (cartao_x + larg)
                and cartao_y <= py <= (cartao_y + alt_util)
            ):
                continue

            clicou_no_fechar = (
                (btn_x - 4.0) <= px <= (btn_x + btn_tam + 4.0)
                and (btn_y - 4.0) <= py <= (btn_y + btn_tam + 4.0)
            )
            retorno = None if clicou_no_fechar else item.get("ao_clicar")
            item["ao_clicar"] = None
            item["persistente"] = False
            item["saindo"] = True
            item["instante_saida"] = time.monotonic()
            item["x_inicio_saida"] = float(item.get("deslocamento_x", 0.0))
            if self._id_hover == item.get("id"):
                self._id_hover = None
                self._hover_botao_fechar = False
            self.setNeedsDisplay_(True)

            via = "botao_x" if clicou_no_fechar else ("acao_toast" if retorno is not None else "clique_card")
            registrar_evento(
                "overlay",
                "toast_fechado_usuario",
                "Toast fechado pelo usuário",
                via=via,
                chave_grupo=item.get("chave_grupo"),
                titulo=item.get("titulo"),
            )

            if retorno is not None:
                threading.Thread(
                    target=self._executar_clique_toast,
                    args=(retorno,),
                    name="CliqueToastRecuperacaoThread",
                    daemon=True,
                ).start()
            break

    @objc.python_method
    def _executar_clique_toast(self, retorno) -> None:
        try:
            retorno()
        except Exception as erro:
            print(f"[OVERLAY] Aviso ao executar ação de clique no toast: {erro}")

    @objc.python_method
    def definir_estilo(self, estilo: Optional[str]) -> None:
        self._estilo_forcado = str(estilo).strip().lower() if estilo else None
        self.setNeedsDisplay_(True)

    @objc.python_method
    def definir_preferencias_progresso(
        self,
        tema_cor: Optional[str] = None,
        barra_ativa: Optional[bool] = None,
        max_visiveis: Optional[int] = None,
    ) -> None:
        self._tema_cor_forcado = str(tema_cor).strip().lower() if tema_cor else None
        self._barra_progresso_forcada = barra_ativa
        self._max_visiveis_forcado = max_visiveis
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _obter_estilo_toast(self) -> str:
        if self._estilo_forcado:
            return self._estilo_forcado
        try:
            return str(getattr(obter_configuracoes(), "estilo_toast", "escadinha_gaveta") or "escadinha_gaveta")
        except Exception:
            return "escadinha_gaveta"

    @objc.python_method
    def _obter_tema_cor_progresso(self) -> str:
        if self._tema_cor_forcado:
            return self._tema_cor_forcado
        try:
            return str(getattr(obter_configuracoes(), "tema_cor_progresso_toast", "semaforo") or "semaforo")
        except Exception:
            return "semaforo"

    @objc.python_method
    def _barra_progresso_ativa(self) -> bool:
        if self._barra_progresso_forcada is not None:
            return bool(self._barra_progresso_forcada)
        try:
            return bool(getattr(obter_configuracoes(), "barra_progresso_toast_ativa", True))
        except Exception:
            return True

    @objc.python_method
    def _obter_max_visiveis(self) -> int:
        if self._max_visiveis_forcado is not None:
            return max(1, min(MAX_TOASTS_CAPACIDADE_MAXIMA, int(self._max_visiveis_forcado)))
        try:
            return max(
                1,
                min(
                    MAX_TOASTS_CAPACIDADE_MAXIMA,
                    int(getattr(obter_configuracoes(), "max_toasts_visiveis", MAX_TOASTS_VISIVEIS) or MAX_TOASTS_VISIVEIS),
                ),
            )
        except Exception:
            return MAX_TOASTS_VISIVEIS

    @objc.python_method
    def quantidade_ativos(self) -> int:
        return sum(1 for item in self._itens if not item.get("saindo"))

    @objc.python_method
    def possui_item_clicavel(self) -> bool:
        return any((not item.get("saindo")) and item.get("ao_clicar") is not None for item in self._itens)

    @objc.python_method
    def calcular_altura_necessaria(self) -> float:
        estilo = self._obter_estilo_toast()
        altura_cartao = ALTURA_TOAST_COMPACTO if estilo == "compacto_minimal" else ALTURA_TOAST
        qtd = max(1, min(self._obter_max_visiveis(), len(self._itens)))
        return float((qtd * (altura_cartao + ESPACAMENTO_TOAST)) + 10.0)

    @objc.python_method
    def _calcular_progresso_item(self, item: dict, agora: float) -> Optional[float]:
        """Calcula o percentual [0.0..1.0] atual de preenchimento do background do toast."""
        if item.get("progresso_fixo") is not None:
            return _limitar_intervalo(float(item["progresso_fixo"]), 0.0, 1.0)
        if item.get("progresso_automatico_tempo"):
            dur = max(0.5, float(item.get("duracao_segundos") or DURACAO_PADRAO_TOAST_SEGUNDOS))
            decorrido = max(0.0, agora - float(item.get("instante_inicio_progresso") or item["instante_criacao"]))
            return _limitar_intervalo(decorrido / dur, 0.0, 1.0)
        est = item.get("progresso_estimado_segundos")
        if est is not None and float(est) > 0.0:
            decorrido = max(0.0, agora - float(item.get("instante_inicio_progresso") or item["instante_criacao"]))
            # Curva suave assintótica até 92% enquanto aguarda resposta da API
            return _limitar_intervalo(0.92 * (1.0 - math.exp(-decorrido / max(0.8, float(est) * 0.55))), 0.04, 0.92)
        return None

    @objc.python_method
    def exibir(
        self,
        titulo: str,
        subtitulo: str = "",
        tipo: str = "info",
        duracao_segundos: float = DURACAO_PADRAO_TOAST_SEGUNDOS,
        persistente: bool = False,
        chave_grupo: Optional[str] = None,
        progresso: Optional[float] = None,
        progresso_automatico_tempo: bool = False,
        progresso_estimado_segundos: Optional[float] = None,
        ao_clicar=None,
        rotulo_progresso: Optional[str] = None,
    ) -> None:
        agora = time.monotonic()
        estilo = self._obter_estilo_toast()
        chave = str(chave_grupo).strip() if chave_grupo else ""
        titulo_limpo = str(titulo or "").strip()
        sub_limpo = str(subtitulo or "").strip()
        tipo_limpo = str(tipo or "info").strip().lower()
        duracao_limpa = max(0.6, float(duracao_segundos or DURACAO_PADRAO_TOAST_SEGUNDOS))
        max_visiveis = self._obter_max_visiveis()

        # Atualiza no lugar quando o mesmo grupo lógico já está ativo (preservando instante_entrada para não teleportar)
        if chave:
            for item in self._itens:
                if item.get("chave_grupo") == chave and not item.get("saindo"):
                    item["titulo"] = titulo_limpo
                    item["subtitulo"] = sub_limpo
                    item["tipo"] = tipo_limpo
                    item["persistente"] = bool(persistente)
                    item["duracao_segundos"] = duracao_limpa
                    item["instante_criacao"] = agora
                    if progresso is not None:
                        item["progresso_fixo"] = _limitar_intervalo(float(progresso), 0.0, 1.0)
                        item["progresso_automatico_tempo"] = False
                        item["progresso_estimado_segundos"] = None
                        item["progresso_suavizado"] = item["progresso_fixo"]
                    elif progresso_automatico_tempo:
                        item["progresso_fixo"] = None
                        item["progresso_automatico_tempo"] = True
                        item["progresso_estimado_segundos"] = None
                        item["instante_inicio_progresso"] = agora
                        item["progresso_suavizado"] = 0.0
                    elif progresso_estimado_segundos is not None:
                        item["progresso_fixo"] = None
                        item["progresso_automatico_tempo"] = False
                        item["progresso_estimado_segundos"] = float(progresso_estimado_segundos)
                    else:
                        item["progresso_fixo"] = None
                        item["progresso_automatico_tempo"] = False
                        item["progresso_estimado_segundos"] = None
                        item["progresso_suavizado"] = 0.0
                    item["ao_clicar"] = ao_clicar
                    item["rotulo_progresso"] = str(rotulo_progresso).strip() if rotulo_progresso else ""
                    self.setNeedsDisplay_(True)
                    return

        novo_item = {
            "id": self._proximo_id,
            "chave_grupo": chave,
            "titulo": titulo_limpo,
            "subtitulo": sub_limpo,
            "tipo": tipo_limpo,
            "duracao_segundos": duracao_limpa,
            "persistente": bool(persistente),
            "instante_criacao": agora,
            "instante_entrada": agora,
            "instante_inicio_progresso": agora,
            "progresso_fixo": _limitar_intervalo(float(progresso), 0.0, 1.0) if progresso is not None else None,
            "progresso_automatico_tempo": bool(progresso_automatico_tempo),
            "progresso_estimado_segundos": float(progresso_estimado_segundos) if progresso_estimado_segundos is not None else None,
            "progresso_suavizado": float(progresso) if progresso is not None else 0.0,
            "ao_clicar": ao_clicar,
            "rotulo_progresso": str(rotulo_progresso).strip() if rotulo_progresso else "",
            "saindo": False,
            "instante_saida": 0.0,
            "x_inicio_saida": 0.0,
            "deslocamento_x": LARGURA_TOAST + 24.0,
            "deslocamento_y": 0.0,
            "opacidade_saida": 1.0,
        }
        self._proximo_id += 1

        if estilo == "unico_classico":
            self._itens = [novo_item]
        else:
            # Novo toast sai da direita no topo (índice 0); anteriores descem empilhando em prédio
            self._itens.insert(0, novo_item)
            ativos = [it for it in self._itens if not it["saindo"]]
            if len(ativos) > max_visiveis:
                for excedente in ativos[max_visiveis:]:
                    excedente["saindo"] = True
                    excedente["instante_saida"] = agora
                    excedente["x_inicio_saida"] = float(excedente.get("deslocamento_x", 0.0))

        self.setNeedsDisplay_(True)

    @objc.python_method
    def iniciar_saida(self, chave_grupo: Optional[str] = None) -> None:
        """Recolhe um toast específico (ou todos) com recuo à esquerda e disparo à direita."""
        agora = time.monotonic()
        for item in self._itens:
            if item.get("saindo"):
                continue
            if chave_grupo is None or item.get("chave_grupo") == str(chave_grupo).strip():
                item["persistente"] = False
                item["saindo"] = True
                item["instante_saida"] = agora
                item["x_inicio_saida"] = float(item.get("deslocamento_x", 0.0))
        self.setNeedsDisplay_(True)

    @objc.python_method
    def iniciar_saida_por_tipo(self, tipo: str) -> int:
        """Recolhe suavemente todos os toasts ativos de um determinado tipo (ex.: 'transcrevendo')."""
        tipo_alvo = str(tipo or "").strip().lower()
        if not tipo_alvo:
            return 0
        agora = time.monotonic()
        removidos = 0
        for item in self._itens:
            if item.get("saindo"):
                continue
            if str(item.get("tipo") or "").strip().lower() == tipo_alvo:
                item["persistente"] = False
                item["saindo"] = True
                item["instante_saida"] = agora
                item["x_inicio_saida"] = float(item.get("deslocamento_x", 0.0))
                removidos += 1
        if removidos:
            self.setNeedsDisplay_(True)
        return removidos

    @objc.python_method
    def possui_transicao_ativa(self) -> bool:
        """Indica se há algum toast entrando, saindo ou reposicionando (para subir para 60fps)."""
        for item in self._itens:
            if item.get("saindo") or abs(float(item.get("deslocamento_x", 0.0))) > 0.6:
                return True
        return False

    @objc.python_method
    def ocultar_imediato(self) -> None:
        self._itens.clear()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def atualizar_animacao(self) -> bool:
        if not self._itens:
            return False

        agora = time.monotonic()
        estilo = self._obter_estilo_toast()
        altura_cartao = ALTURA_TOAST_COMPACTO if estilo == "compacto_minimal" else ALTURA_TOAST
        passo_y = altura_cartao + ESPACAMENTO_TOAST
        reduzir_mov = preferencia_reduzir_movimento_ativa()

        restantes: list[dict] = []
        indice_visivel = 0
        for item in self._itens:
            if item["saindo"]:
                decorrido_saida = max(0.0, agora - float(item.get("instante_saida") or agora))
                if decorrido_saida >= DURACAO_SAIDA_TOAST_SEGUNDOS:
                    continue
                x_saida, op_saida = calcular_deslocamento_saida_toast(
                    tempo_decorrido_s=decorrido_saida,
                    x_inicial=float(item.get("x_inicio_saida", 0.0)),
                    distancia_saida=LARGURA_TOAST + 42.0,
                    duracao_total=DURACAO_SAIDA_TOAST_SEGUNDOS,
                    reduzir_movimento=reduzir_mov,
                )
                item["deslocamento_x"] = x_saida
                item["opacidade_saida"] = op_saida
                restantes.append(item)
                continue

            if not item["persistente"] and (agora - item["instante_criacao"]) >= item["duracao_segundos"]:
                item["saindo"] = True
                item["instante_saida"] = agora
                item["x_inicio_saida"] = float(item.get("deslocamento_x", 0.0))
                restantes.append(item)
                continue

            # Watchdog de segurança: impede que qualquer toast persistente fique preso eternamente na tela
            if (
                item["persistente"]
                and item.get("tipo") == "transcrevendo"
                and (agora - item["instante_criacao"]) >= TIMEOUT_SEGURANCA_TOAST_PERSISTENTE_SEGUNDOS
            ):
                registrar_evento(
                    "overlay",
                    "watchdog_toast",
                    "Toast persistente de transcrição recolhido automaticamente por timeout de segurança",
                    nivel="WARNING",
                    chave_grupo=item.get("chave_grupo"),
                    titulo=item.get("titulo"),
                    idade_segundos=round(agora - item["instante_criacao"], 1),
                )
                item["persistente"] = False
                item["saindo"] = True
                item["instante_saida"] = agora
                item["x_inicio_saida"] = float(item.get("deslocamento_x", 0.0))
                restantes.append(item)
                continue

            # Entrada fluida baseada em tempo real (ease-out cúbico de 220ms) usando o menor entre instante_entrada e instante_criacao
            instante_ent = min(
                float(item.get("instante_entrada", item["instante_criacao"])),
                float(item["instante_criacao"]),
            )
            decorrido_entrada = max(0.0, agora - instante_ent)
            if reduzir_mov or decorrido_entrada >= 0.22:
                item["deslocamento_x"] = 0.0
            else:
                u_ent = decorrido_entrada / 0.22
                ease_out = 1.0 - ((1.0 - u_ent) ** 3)
                item["deslocamento_x"] = (LARGURA_TOAST + 24.0) * (1.0 - ease_out)

            # Empilhamento em prédio: empurra toasts antigos suavemente para baixo
            alvo_y = float(indice_visivel * passo_y)
            item["deslocamento_y"] += (alvo_y - item["deslocamento_y"]) * 0.24

            # Suavização do percentual de preenchimento do background
            alvo_prog = self._calcular_progresso_item(item, agora)
            if alvo_prog is not None:
                atual_p = float(item.get("progresso_suavizado", 0.0))
                if abs(alvo_prog - atual_p) < 0.004 or item.get("progresso_fixo") is not None:
                    item["progresso_suavizado"] = alvo_prog
                else:
                    item["progresso_suavizado"] = atual_p + (alvo_prog - atual_p) * 0.25

            indice_visivel += 1
            restantes.append(item)

        self._itens = restantes
        self.setNeedsDisplay_(True)
        return len(self._itens) > 0

    @objc.python_method
    def _desenhar_icone_item(
        self,
        contexto_cg,
        tipo: str,
        centro_x: float,
        centro_y: float,
        tempo: float,
        opacidade: float,
    ) -> None:
        Quartz.CGContextSaveGState(contexto_cg)
        if tipo == "gravando":
            for i, dx in enumerate((-5.0, 0.0, 5.0)):
                pulso = 0.5 + 0.5 * math.sin(tempo * 7.5 - i * 0.9)
                alt = 5.0 + 10.0 * pulso
                caminho = Quartz.CGPathCreateWithRoundedRect(
                    Quartz.CGRectMake(centro_x + dx - 1.4, centro_y - alt * 0.5, 2.8, alt),
                    1.4, 1.4, None,
                )
                Quartz.CGContextAddPath(contexto_cg, caminho)
                Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, 0.96 * opacidade)
                Quartz.CGContextFillPath(contexto_cg)
        elif tipo == "transcrevendo":
            ang_ini = -(tempo * 5.0) % (2.0 * math.pi)
            ang_fim = ang_ini - math.pi * 1.15
            Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
            Quartz.CGContextSetLineWidth(contexto_cg, 2.0)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.24 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, 7.2, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextStrokePath(contexto_cg)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.96 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, 7.2, ang_ini, ang_fim, 1)
            Quartz.CGContextStrokePath(contexto_cg)
        elif tipo == "recuperacao":
            # Ícone de prancheta nítido indicando clique para copiar/colar
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.95 * opacidade)
            Quartz.CGContextSetLineWidth(contexto_cg, 1.35)
            Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
            Quartz.CGContextSetLineJoin(contexto_cg, Quartz.kCGLineJoinRound)
            caixa = Quartz.CGPathCreateWithRoundedRect(
                Quartz.CGRectMake(centro_x - 5.2, centro_y - 6.0, 10.4, 12.0),
                2.0, 2.0, None,
            )
            Quartz.CGContextAddPath(contexto_cg, caixa)
            Quartz.CGContextStrokePath(contexto_cg)
            Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 2.4, centro_y + 6.2)
            Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 2.4, centro_y + 6.2)
            Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 2.6, centro_y + 1.0)
            Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 2.6, centro_y + 1.0)
            Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 2.6, centro_y - 2.2)
            Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 1.8, centro_y - 2.2)
            Quartz.CGContextStrokePath(contexto_cg)
        elif tipo == "sucesso":
            Quartz.CGContextSetRGBFillColor(contexto_cg, 16.0 / 255.0, 185.0 / 255.0, 129.0 / 255.0, 0.24 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, 8.5, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 52.0 / 255.0, 211.0 / 255.0, 153.0 / 255.0, 0.98 * opacidade)
            Quartz.CGContextSetLineWidth(contexto_cg, 1.9)
            Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
            Quartz.CGContextSetLineJoin(contexto_cg, Quartz.kCGLineJoinRound)
            Quartz.CGContextMoveToPoint(contexto_cg, centro_x - 3.6, centro_y - 0.2)
            Quartz.CGContextAddLineToPoint(contexto_cg, centro_x - 1.0, centro_y - 2.8)
            Quartz.CGContextAddLineToPoint(contexto_cg, centro_x + 4.0, centro_y + 2.8)
            Quartz.CGContextStrokePath(contexto_cg)
        elif tipo == "alerta_modelo":
            # Ícone vetorial de sininho (🔔) com leve balanço e ponto de alerta vermelho
            angulo = math.sin(tempo * 10.0) * 0.16 * max(0.0, 1.0 - tempo * 0.35)
            Quartz.CGContextTranslateCTM(contexto_cg, centro_x, centro_y)
            Quartz.CGContextRotateCTM(contexto_cg, angulo)
            # Cúpula do sino em âmbar dourado
            Quartz.CGContextSetRGBFillColor(contexto_cg, 251.0 / 255.0, 191.0 / 255.0, 36.0 / 255.0, 0.96 * opacidade)
            Quartz.CGContextMoveToPoint(contexto_cg, -6.4, -3.4)
            Quartz.CGContextAddLineToPoint(contexto_cg, 6.4, -3.4)
            Quartz.CGContextAddCurveToPoint(contexto_cg, 5.2, -1.6, 4.8, 1.4, 4.2, 4.2)
            Quartz.CGContextAddCurveToPoint(contexto_cg, 3.0, 7.2, -3.0, 7.2, -4.2, 4.2)
            Quartz.CGContextAddCurveToPoint(contexto_cg, -4.8, 1.4, -5.2, -1.6, -6.4, -3.4)
            Quartz.CGContextClosePath(contexto_cg)
            Quartz.CGContextFillPath(contexto_cg)
            # Badalo na base
            Quartz.CGContextAddArc(contexto_cg, 0.0, -5.0, 2.0, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
            # Ponto de alerta vermelho no canto superior direito do sino
            Quartz.CGContextSetRGBFillColor(contexto_cg, 239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0, 0.98 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, 5.4, 5.4, 2.8, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
        elif tipo in ("aviso", "erro"):
            r, g, b = (245.0 / 255.0, 158.0 / 255.0, 11.0 / 255.0) if tipo == "aviso" else (239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0)
            Quartz.CGContextSetRGBFillColor(contexto_cg, r, g, b, 0.95 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, 6.5, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
        else:
            Quartz.CGContextSetRGBFillColor(contexto_cg, 1.0, 1.0, 1.0, 0.85 * opacidade)
            Quartz.CGContextAddArc(contexto_cg, centro_x, centro_y, 5.2, 0.0, 2.0 * math.pi, 0)
            Quartz.CGContextFillPath(contexto_cg)
        Quartz.CGContextRestoreGState(contexto_cg)

    @objc.python_method
    def _desenhar_preenchimento_progresso(
        self,
        contexto_cg,
        cartao_x: float,
        cartao_y: float,
        largura_cartao: float,
        altura_util: float,
        raio: float,
        progresso: float,
        cor_rgb: tuple[float, float, float],
        opacidade: float,
    ) -> None:
        """Preenche o próprio background do toast como barra de progresso percentual com brilho na ponta."""
        p = _limitar_intervalo(progresso, 0.0, 1.0)
        if p <= 0.005:
            return
        largura_preenchimento = largura_cartao * p
        r, g, b = cor_rgb

        Quartz.CGContextSaveGState(contexto_cg)
        caminho_clip = Quartz.CGPathCreateWithRoundedRect(
            Quartz.CGRectMake(cartao_x, cartao_y, largura_cartao, altura_util),
            raio, raio, None,
        )
        Quartz.CGContextAddPath(contexto_cg, caminho_clip)
        Quartz.CGContextClip(contexto_cg)

        # 1. Gradiente suave preenchendo o background da esquerda para a direita
        cores = [
            Quartz.CGColorCreate(self._espaco_cor, (r, g, b, 0.24 * opacidade)),
            Quartz.CGColorCreate(self._espaco_cor, (r, g, b, 0.44 * opacidade)),
        ]
        gradiente = Quartz.CGGradientCreateWithColors(self._espaco_cor, cores, [0.0, 1.0])
        if gradiente is not None:
            Quartz.CGContextSaveGState(contexto_cg)
            Quartz.CGContextClipToRect(
                contexto_cg, Quartz.CGRectMake(cartao_x, cartao_y, largura_preenchimento, altura_util)
            )
            Quartz.CGContextDrawLinearGradient(
                contexto_cg,
                gradiente,
                Quartz.CGPointMake(cartao_x, cartao_y),
                Quartz.CGPointMake(cartao_x + max(2.0, largura_preenchimento), cartao_y),
                0,
            )
            Quartz.CGContextRestoreGState(contexto_cg)

        # 2. Linha luminosa sutil na fronteira de avanço
        if 0.02 < p < 0.99:
            Quartz.CGContextSetRGBFillColor(contexto_cg, r, g, b, 0.85 * opacidade)
            Quartz.CGContextFillRect(
                contexto_cg, Quartz.CGRectMake(cartao_x + largura_preenchimento - 1.8, cartao_y, 1.8, altura_util)
            )

        # 3. Micro-barra saturada de 3px na base reforçando leitura do percentual
        Quartz.CGContextSetRGBFillColor(contexto_cg, r, g, b, 0.94 * opacidade)
        Quartz.CGContextFillRect(
            contexto_cg, Quartz.CGRectMake(cartao_x, cartao_y, largura_preenchimento, 3.0)
        )
        Quartz.CGContextRestoreGState(contexto_cg)

    def drawRect_(self, _retangulo_sujo):
        contexto_atual = NSGraphicsContext.currentContext()
        if contexto_atual is None:
            return
        contexto_cg = contexto_atual.CGContext()
        limites = self.bounds()
        Quartz.CGContextClearRect(contexto_cg, limites)
        if not self._itens:
            return

        agora = time.monotonic()
        estilo = self._obter_estilo_toast()
        tema_cor = self._obter_tema_cor_progresso()
        mostrar_progresso = self._barra_progresso_ativa()
        compacto = estilo == "compacto_minimal"
        altura_cartao = ALTURA_TOAST_COMPACTO if compacto else ALTURA_TOAST
        altura_util = altura_cartao - 4.0
        margem = 4.0
        largura_cartao = self._largura_cartao_efetiva(float(limites.size.width), margem)
        altura_total = float(limites.size.height)

        # Desenha de baixo para cima para que o toast mais novo fique sempre por cima no prédio
        for item in reversed(self._itens):
            decorrido = max(
                0.0,
                agora
                - min(
                    float(item.get("instante_entrada", item["instante_criacao"])),
                    float(item["instante_criacao"]),
                ),
            )
            if item["saindo"]:
                opacidade = float(item.get("opacidade_saida", 0.0))
            else:
                opacidade = _limitar_intervalo(decorrido / 0.14, 0.28, 1.0)
            if opacidade <= 0.02:
                continue

            cartao_x = MARGEM_RECUO_ESQUERDA_TOAST + margem + float(item["deslocamento_x"])
            cartao_y = altura_total - altura_cartao - margem - float(item["deslocamento_y"])
            raio = 16.0 if compacto else 13.0

            progresso_atual = self._calcular_progresso_item(item, agora) if mostrar_progresso else None
            if progresso_atual is not None:
                progresso_visual = float(item.get("progresso_suavizado", progresso_atual))
                if item.get("tipo") == "sucesso" and progresso_visual >= 0.99:
                    cor_prog = (16.0 / 255.0, 185.0 / 255.0, 129.0 / 255.0)
                else:
                    cor_prog = calcular_cor_progresso_toast(progresso_visual, tema=tema_cor)
            else:
                progresso_visual = None
                cor_prog = None

            Quartz.CGContextSaveGState(contexto_cg)
            Quartz.CGContextSetAllowsAntialiasing(contexto_cg, True)

            # Base vidro escuro fosco
            caminho_cartao = Quartz.CGPathCreateWithRoundedRect(
                Quartz.CGRectMake(cartao_x, cartao_y, largura_cartao, altura_util),
                raio, raio, None,
            )
            Quartz.CGContextAddPath(contexto_cg, caminho_cartao)
            Quartz.CGContextSetRGBFillColor(
                contexto_cg, 15.0 / 255.0, 18.0 / 255.0, 26.0 / 255.0, 0.93 * opacidade
            )
            Quartz.CGContextFillPath(contexto_cg)

            # Background preenchido como barra de progresso percentual (Verde -> Amarelo -> Vermelho)
            if progresso_visual is not None and cor_prog is not None:
                self._desenhar_preenchimento_progresso(
                    contexto_cg,
                    cartao_x=cartao_x,
                    cartao_y=cartao_y,
                    largura_cartao=largura_cartao,
                    altura_util=altura_util,
                    raio=raio,
                    progresso=progresso_visual,
                    cor_rgb=cor_prog,
                    opacidade=opacidade,
                )

            # Borda especular translúcida (tingida suavemente pela cor ativa quando em progresso)
            caminho_borda = Quartz.CGPathCreateWithRoundedRect(
                Quartz.CGRectMake(cartao_x + 0.5, cartao_y + 0.5, largura_cartao - 1.0, altura_util - 1.0),
                raio, raio, None,
            )
            Quartz.CGContextAddPath(contexto_cg, caminho_borda)
            Quartz.CGContextSetLineWidth(contexto_cg, 1.05)
            if cor_prog is not None:
                Quartz.CGContextSetRGBStrokeColor(
                    contexto_cg, cor_prog[0], cor_prog[1], cor_prog[2], 0.42 * opacidade
                )
            else:
                Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.16 * opacidade)
            Quartz.CGContextStrokePath(contexto_cg)

            # Brilho hairline no topo do vidro
            Quartz.CGContextMoveToPoint(contexto_cg, cartao_x + raio, cartao_y + altura_util - 1.0)
            Quartz.CGContextAddLineToPoint(contexto_cg, cartao_x + largura_cartao - raio, cartao_y + altura_util - 1.0)
            Quartz.CGContextSetLineWidth(contexto_cg, 0.8)
            Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.18 * opacidade)
            Quartz.CGContextStrokePath(contexto_cg)
            Quartz.CGContextRestoreGState(contexto_cg)

            self._desenhar_icone_item(
                contexto_cg,
                item["tipo"],
                centro_x=cartao_x + 23.0,
                centro_y=cartao_y + altura_util * 0.5,
                tempo=decorrido,
                opacidade=opacidade,
            )

            # Etiqueta tabular à direita (% ou tempo restante) garantindo leitura além da cor
            rotulo_direita = ""
            if item.get("rotulo_progresso"):
                rotulo_direita = item["rotulo_progresso"]
            elif progresso_visual is not None:
                pct = int(round(progresso_visual * 100.0))
                if item.get("progresso_automatico_tempo"):
                    restante_s = max(0, int(math.ceil(item["duracao_segundos"] * (1.0 - progresso_visual))))
                    rotulo_direita = f"{pct}% · {restante_s}s"
                else:
                    rotulo_direita = f"{pct}%"

            largura_etiqueta = 64.0 if rotulo_direita else 0.0

            try:
                cor_titulo = NSColor.colorWithCalibratedWhite_alpha_(0.99, opacidade)
                fonte_titulo = AppKit.NSFont.systemFontOfSize_weight_(12.0 if compacto else 12.6, 0.45)
                texto_titulo = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                    item["titulo"],
                    {
                        AppKit.NSFontAttributeName: fonte_titulo,
                        AppKit.NSForegroundColorAttributeName: cor_titulo,
                    },
                )
                largura_texto = max(60.0, largura_cartao - 52.0 - largura_etiqueta)
                if item["subtitulo"] and not compacto:
                    texto_titulo.drawInRect_(NSMakeRect(cartao_x + 42.0, cartao_y + 27.0, largura_texto, 18.0))
                    cor_sub = NSColor.colorWithCalibratedWhite_alpha_(0.78, opacidade)
                    fonte_sub = AppKit.NSFont.systemFontOfSize_weight_(10.6, 0.0)
                    sub_cortado = (
                        item["subtitulo"][:42] + "..."
                        if len(item["subtitulo"]) > 45
                        else item["subtitulo"]
                    )
                    texto_sub = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                        sub_cortado,
                        {
                            AppKit.NSFontAttributeName: fonte_sub,
                            AppKit.NSForegroundColorAttributeName: cor_sub,
                        },
                    )
                    texto_sub.drawInRect_(NSMakeRect(cartao_x + 42.0, cartao_y + 9.0, largura_texto, 15.0))
                else:
                    y_txt = cartao_y + ((altura_util - 18.0) * 0.5)
                    resumo = f"{item['titulo']} · {item['subtitulo']}" if (compacto and item["subtitulo"]) else item["titulo"]
                    texto_compacto = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                        resumo[:44],
                        {
                            AppKit.NSFontAttributeName: fonte_titulo,
                            AppKit.NSForegroundColorAttributeName: cor_titulo,
                        },
                    )
                    texto_compacto.drawInRect_(NSMakeRect(cartao_x + 42.0, y_txt, largura_texto, 18.0))

                if rotulo_direita:
                    fonte_num = (
                        AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(10.8, 0.5)
                        if hasattr(AppKit.NSFont, "monospacedDigitSystemFontOfSize_weight_")
                        else AppKit.NSFont.systemFontOfSize_weight_(10.8, 0.5)
                    )
                    estilo_p = AppKit.NSMutableParagraphStyle.alloc().init()
                    estilo_p.setAlignment_(AppKit.NSTextAlignmentRight)
                    texto_etiqueta = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                        rotulo_direita,
                        {
                            AppKit.NSFontAttributeName: fonte_num,
                            AppKit.NSForegroundColorAttributeName: NSColor.colorWithCalibratedWhite_alpha_(0.95, opacidade),
                            AppKit.NSParagraphStyleAttributeName: estilo_p,
                        },
                    )
                    y_etiqueta = cartao_y + ((altura_util - 16.0) * 0.5)
                    texto_etiqueta.drawInRect_(
                        NSMakeRect(cartao_x + largura_cartao - largura_etiqueta - 10.0, y_etiqueta, largura_etiqueta, 16.0)
                    )
            except Exception:
                pass

            # Botão circular × no canto superior esquerdo ao passar o mouse sobre o card
            if (not item.get("saindo")) and self._id_hover == item.get("id"):
                btn_tam = 18.0
                btn_x = cartao_x + 5.0
                btn_y = cartao_y + altura_util - btn_tam - 5.0
                raio_btn = btn_tam * 0.5
                cx_btn = btn_x + raio_btn
                cy_btn = btn_y + raio_btn
                Quartz.CGContextSaveGState(contexto_cg)
                if self._hover_botao_fechar:
                    Quartz.CGContextSetRGBFillColor(contexto_cg, 239.0 / 255.0, 68.0 / 255.0, 68.0 / 255.0, 0.94 * opacidade)
                else:
                    Quartz.CGContextSetRGBFillColor(contexto_cg, 24.0 / 255.0, 29.0 / 255.0, 42.0 / 255.0, 0.92 * opacidade)
                Quartz.CGContextAddArc(contexto_cg, cx_btn, cy_btn, raio_btn, 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextFillPath(contexto_cg)
                Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.55 * opacidade)
                Quartz.CGContextSetLineWidth(contexto_cg, 1.0)
                Quartz.CGContextAddArc(contexto_cg, cx_btn, cy_btn, raio_btn, 0.0, 2.0 * math.pi, 0)
                Quartz.CGContextStrokePath(contexto_cg)
                # Desenha X nítido branco centralizado
                Quartz.CGContextSetRGBStrokeColor(contexto_cg, 1.0, 1.0, 1.0, 0.98 * opacidade)
                Quartz.CGContextSetLineWidth(contexto_cg, 1.55)
                Quartz.CGContextSetLineCap(contexto_cg, Quartz.kCGLineCapRound)
                desl = 3.4
                Quartz.CGContextMoveToPoint(contexto_cg, cx_btn - desl, cy_btn - desl)
                Quartz.CGContextAddLineToPoint(contexto_cg, cx_btn + desl, cy_btn + desl)
                Quartz.CGContextMoveToPoint(contexto_cg, cx_btn - desl, cy_btn + desl)
                Quartz.CGContextAddLineToPoint(contexto_cg, cx_btn + desl, cy_btn - desl)
                Quartz.CGContextStrokePath(contexto_cg)
                Quartz.CGContextRestoreGState(contexto_cg)


class ObservadorEspacoAtivo(NSObject):
    """Observa trocas de aplicativo/Space no macOS e mantém os painéis na frente."""

    def init(self):
        self = objc.super(ObservadorEspacoAtivo, self).init()
        if self is None:
            return None
        self._controlador = None
        return self

    def aoMudarEspaco_(self, _notificacao) -> None:
        if self._controlador is not None:
            self._controlador._ao_trocar_janela_ou_espaco()


class OverlayFlutuanteNativo:
    """
    Controlador thread-safe do painel transparente NSPanel (220x220 px)
    que hospeda a `VisaoOverlayBrilhoDifuso` e do ponto superior persistente.
    """

    def __init__(self) -> None:
        self._painel: Optional[NSPanel] = None
        self._visao: Optional[VisaoOverlayBrilhoDifuso] = None
        self._painel_topo: Optional[NSPanel] = None
        self._visao_topo: Optional[VisaoPontoStatusTopo] = None
        self._painel_bolha: Optional[NSPanel] = None
        self._visao_bolha: Optional[VisaoBolhaRecuperacao] = None
        self._painel_toast: Optional[NSPanel] = None
        self._visao_toast: Optional[VisaoToastNotificacao] = None
        self._observador_espaco: Optional[ObservadorEspacoAtivo] = None
        self._esta_visivel = False
        self._bolha_visivel = False
        self._toast_visivel = False
        self._inicializado = False
        self._modo_solicitado = "idle"
        self._trava = threading.Lock()
        self._evento_parar = threading.Event()
        self._evento_atividade = threading.Event()
        self._thread_quadros: Optional[threading.Thread] = None
        self._contador_ticks = 0

    def _configurar_painel_flutuante(self, quadro_alvo) -> NSPanel:
        mascara_estilo = (
            AppKit.NSWindowStyleMaskBorderless
            | AppKit.NSWindowStyleMaskNonactivatingPanel
        )
        painel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            quadro_alvo,
            mascara_estilo,
            NSBackingStoreBuffered,
            False,
        )
        if hasattr(painel, "setFloatingPanel_"):
            painel.setFloatingPanel_(True)
        # setLevel_ deve vir após setFloatingPanel_(True), pois setFloatingPanel_ redefine o nível para 3
        painel.setLevel_(_obter_nivel_janela_maximo())
        if hasattr(painel, "setWorksWhenModal_"):
            painel.setWorksWhenModal_(True)
        if hasattr(painel, "setCanHide_"):
            painel.setCanHide_(False)
        if hasattr(painel, "setBecomesKeyOnlyIfNeeded_"):
            painel.setBecomesKeyOnlyIfNeeded_(True)
        painel.setOpaque_(False)
        painel.setBackgroundColor_(NSColor.clearColor())
        painel.setIgnoresMouseEvents_(True)
        painel.setHasShadow_(False)
        painel.setHidesOnDeactivate_(False)
        # Evita Stationary para que o WindowServer acompanhe trocas de Space / tela cheia com 3 dedos
        comportamento = (
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
        )
        if hasattr(AppKit, "NSWindowCollectionBehaviorIgnoresCycle"):
            comportamento |= AppKit.NSWindowCollectionBehaviorIgnoresCycle
        painel.setCollectionBehavior_(comportamento)
        return painel

    def _registrar_observadores_espaco(self) -> None:
        if self._observador_espaco is not None:
            return
        try:
            obs = ObservadorEspacoAtivo.alloc().init()
            obs._controlador = self
            centro = NSWorkspace.sharedWorkspace().notificationCenter()
            if hasattr(AppKit, "NSWorkspaceActiveSpaceDidChangeNotification"):
                centro.addObserver_selector_name_object_(
                    obs,
                    "aoMudarEspaco:",
                    AppKit.NSWorkspaceActiveSpaceDidChangeNotification,
                    None,
                )
            if hasattr(AppKit, "NSWorkspaceDidActivateApplicationNotification"):
                centro.addObserver_selector_name_object_(
                    obs,
                    "aoMudarEspaco:",
                    AppKit.NSWorkspaceDidActivateApplicationNotification,
                    None,
                )
            self._observador_espaco = obs
        except Exception as erro:
            print(f"[OVERLAY] Aviso ao registrar observador de Space: {erro}")

    def _reafirmar_painel_frente(self, painel: Optional[NSPanel], quadro=None) -> None:
        """Reposiciona e força o painel para o topo absoluto da tela e do Space ativo."""
        if painel is None:
            return
        if quadro is not None:
            painel.setFrame_display_(quadro, False)
        if hasattr(painel, "setLevel_"):
            painel.setLevel_(_obter_nivel_janela_maximo())
        painel.orderFrontRegardless()

    def _reafirmar_frente_ativos(self) -> None:
        """Garante que todos os indicadores visíveis estejam na frente do Space/janela atual."""
        self._reposicionar_painel_se_necessario()
        if self._painel_topo is not None:
            self._reafirmar_painel_frente(self._painel_topo)
        if self._modo_solicitado == "listening":
            self._reafirmar_painel_frente(self._painel)
        if self._toast_visivel and self._painel_toast is not None:
            self._reafirmar_painel_frente(self._painel_toast)
        if self._bolha_visivel and self._painel_bolha is not None:
            self._reafirmar_painel_frente(self._painel_bolha)

    def _ao_trocar_janela_ou_espaco(self) -> None:
        try:
            from input_hunter import limpar_cache_campo_ax

            limpar_cache_campo_ax()
        except Exception:
            pass
        self._reafirmar_frente_ativos()
        # Reafirma após a animação de deslize com 3 dedos (~0.35s e ~0.80s) concluir no WindowServer
        if hasattr(AppHelper, "callLater"):
            AppHelper.callLater(0.35, self._reafirmar_frente_ativos)
            AppHelper.callLater(0.80, self._reafirmar_frente_ativos)

    def _garantir_painel_na_thread_principal(self) -> None:
        """Cria e configura o NSPanel transparente caso ainda não exista."""
        if (
            self._inicializado
            and self._painel is not None
            and self._visao is not None
            and self._painel_bolha is not None
            and self._visao_bolha is not None
            and self._painel_toast is not None
            and self._visao_toast is not None
        ):
            return

        try:
            quadro_alvo = _obter_quadro_alvo(
                largura=LARGURA_PADRAO_OVERLAY,
                altura=ALTURA_PADRAO_OVERLAY,
            )
            painel = self._configurar_painel_flutuante(quadro_alvo)
            quadro_interno = NSMakeRect(
                0.0,
                0.0,
                LARGURA_PADRAO_OVERLAY,
                ALTURA_PADRAO_OVERLAY,
            )
            visao = VisaoOverlayBrilhoDifuso.alloc().initWithFrame_(quadro_interno)
            painel.setContentView_(visao)

            quadro_topo = _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO)
            painel_topo = self._configurar_painel_flutuante(quadro_topo)
            visao_topo = VisaoPontoStatusTopo.alloc().initWithFrame_(
                NSMakeRect(0.0, 0.0, TAMANHO_PONTO_TOPO, TAMANHO_PONTO_TOPO)
            )
            painel_topo.setContentView_(visao_topo)

            quadro_bolha = _obter_quadro_bolha_recuperacao(TAMANHO_BOLHA_RECUPERACAO)
            painel_bolha = self._configurar_painel_flutuante(quadro_bolha)
            visao_bolha = VisaoBolhaRecuperacao.alloc().initWithFrame_(
                NSMakeRect(0.0, 0.0, TAMANHO_BOLHA_RECUPERACAO, TAMANHO_BOLHA_RECUPERACAO)
            )
            painel_bolha.setContentView_(visao_bolha)

            quadro_toast = _obter_quadro_toast(LARGURA_PAINEL_TOAST, ALTURA_PILHA_TOASTS)
            painel_toast = self._configurar_painel_flutuante(quadro_toast)
            visao_toast = VisaoToastNotificacao.alloc().initWithFrame_(
                NSMakeRect(0.0, 0.0, LARGURA_PAINEL_TOAST, ALTURA_PILHA_TOASTS)
            )
            painel_toast.setContentView_(visao_toast)

            self._painel = painel
            self._visao = visao
            self._painel_topo = painel_topo
            self._visao_topo = visao_topo
            self._painel_bolha = painel_bolha
            self._visao_bolha = visao_bolha
            self._painel_toast = painel_toast
            self._visao_toast = visao_toast
            self._inicializado = True
            self._registrar_observadores_espaco()
        except Exception as erro:
            print(f"[OVERLAY] Falha ao inicializar painel difuso: {erro}")

    def _sincronizar_geometria_e_clique_toast(self) -> None:
        """Ajusta altura dinâmica do painel e habilita clique/hover sempre que houver toast ativo."""
        if self._painel_toast is None or self._visao_toast is None:
            return
        altura_dinamica = self._visao_toast.calcular_altura_necessaria()
        quadro_toast = _obter_quadro_toast(LARGURA_PAINEL_TOAST, altura_dinamica)
        self._painel_toast.setFrame_display_(quadro_toast, False)
        self._visao_toast.setFrame_(NSMakeRect(0.0, 0.0, LARGURA_PAINEL_TOAST, altura_dinamica))
        tem_ativo = self._visao_toast.quantidade_ativos() > 0
        self._painel_toast.setIgnoresMouseEvents_(not tem_ativo)
        try:
            self._painel_toast.setAcceptsMouseMovedEvents_(tem_ativo)
        except Exception:
            pass

    def _reposicionar_painel_se_necessario(self) -> None:
        """Mantém os painéis posicionados na tela ativa caso o monitor/Space mude."""
        if self._painel is not None:
            quadro_alvo = _obter_quadro_alvo(
                largura=LARGURA_PADRAO_OVERLAY,
                altura=ALTURA_PADRAO_OVERLAY,
            )
            self._painel.setFrame_display_(quadro_alvo, False)
        if self._painel_topo is not None:
            quadro_topo = _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO)
            self._painel_topo.setFrame_display_(quadro_topo, False)
        if self._painel_toast is not None:
            self._sincronizar_geometria_e_clique_toast()
        if self._painel_bolha is not None:
            quadro_bolha = _obter_quadro_bolha_recuperacao(TAMANHO_BOLHA_RECUPERACAO)
            self._painel_bolha.setFrame_display_(quadro_bolha, False)

    def _laco_renderizacao(self) -> None:
        """
        Laço de quadros (~50fps) ativo apenas enquanto o brilho estiver em exibição
        ou em dissolução, mantendo consumo zero de CPU quando ocioso.
        """
        while not self._evento_parar.is_set():
            self._evento_atividade.wait()
            if self._evento_parar.is_set():
                break

            nivel_capturado = float(getattr(gravador, "nivel_atual", 0.0) or 0.0)
            bandas_capturadas = (
                gravador.obter_bandas_voz()
                if hasattr(gravador, "obter_bandas_voz")
                else None
            )
            self._contador_ticks += 1
            reafirmar_frente = (self._contador_ticks % 25) == 0

            def _atualizar_quadro_interface(
                nivel_local: float = nivel_capturado,
                bandas_local: Optional[list[float]] = bandas_capturadas,
                reafirmar: bool = reafirmar_frente,
            ) -> None:
                if self._visao is None or self._painel is None:
                    return
                continua_ativo = self._visao.atualizar_animacao(nivel_local, bandas_local)
                if self._visao_topo is not None:
                    self._visao_topo.setNeedsDisplay_(True)

                bolha_ativa = (
                    self._visao_bolha.atualizar_animacao()
                    if self._visao_bolha is not None
                    else False
                )
                toast_ativo = (
                    self._visao_toast.atualizar_animacao()
                    if self._visao_toast is not None
                    else False
                )

                if reafirmar and self._modo_solicitado == "listening":
                    self._reposicionar_painel_se_necessario()
                    self._painel.orderFrontRegardless()
                    if self._painel_topo is not None:
                        self._painel_topo.orderFrontRegardless()
                elif reafirmar and self._modo_solicitado == "processing":
                    if self._painel_topo is not None:
                        self._reafirmar_painel_frente(
                            self._painel_topo,
                            _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO),
                        )

                if reafirmar and self._toast_visivel and toast_ativo and self._painel_toast is not None:
                    self._sincronizar_geometria_e_clique_toast()
                    self._painel_toast.orderFrontRegardless()
                elif self._toast_visivel and toast_ativo and self._painel_toast is not None and self._visao_toast is not None:
                    tem_ativo = self._visao_toast.quantidade_ativos() > 0
                    self._painel_toast.setIgnoresMouseEvents_(not tem_ativo)
                    try:
                        self._painel_toast.setAcceptsMouseMovedEvents_(tem_ativo)
                    except Exception:
                        pass

                if reafirmar and self._bolha_visivel and bolha_ativa and self._painel_bolha is not None:
                    quadro_bolha = _obter_quadro_bolha_recuperacao(TAMANHO_BOLHA_RECUPERACAO)
                    self._painel_bolha.setFrame_display_(quadro_bolha, False)
                    self._painel_bolha.orderFrontRegardless()

                if not continua_ativo and self._modo_solicitado != "listening":
                    if self._esta_visivel:
                        self._painel.orderOut_(None)
                        self._esta_visivel = False
                    if self._painel_topo is not None:
                        self._reafirmar_painel_frente(
                            self._painel_topo,
                            _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO),
                        )

                if not toast_ativo and self._toast_visivel and self._painel_toast is not None:
                    self._painel_toast.setIgnoresMouseEvents_(True)
                    self._painel_toast.orderOut_(None)
                    self._toast_visivel = False

                if not bolha_ativa and self._bolha_visivel and self._painel_bolha is not None:
                    self._painel_bolha.setIgnoresMouseEvents_(True)
                    self._painel_bolha.orderOut_(None)
                    self._bolha_visivel = False

                if (
                    not continua_ativo
                    and self._modo_solicitado == "idle"
                    and not bolha_ativa
                    and not toast_ativo
                ):
                    self._evento_atividade.clear()

                self._em_transicao_60fps = bool(
                    self._visao_toast is not None and self._visao_toast.possui_transicao_ativa()
                )

            _executar_na_thread_principal(_atualizar_quadro_interface)
            time.sleep(
                INTERVALO_QUADRO_TRANSICAO_SEGUNDOS
                if getattr(self, "_em_transicao_60fps", False)
                else INTERVALO_QUADRO_SEGUNDOS
            )

    def _garantir_painel_inicial_visivel(self) -> None:
        """Inicializa os painéis e mantém o ponto de status visível em todos os Spaces."""
        self._garantir_painel_na_thread_principal()
        if self._painel_topo is not None:
            self._reafirmar_painel_frente(
                self._painel_topo,
                _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO),
            )

    def iniciar(self) -> None:
        """Inicia o trabalhador de animação do overlay de forma idempotente."""
        with self._trava:
            if self._thread_quadros is not None and self._thread_quadros.is_alive():
                return
            self._evento_parar.clear()
            self._thread_quadros = threading.Thread(
                target=self._laco_renderizacao,
                name="OverlayBrilhoDifusoThread",
                daemon=True,
            )
            self._thread_quadros.start()
        _executar_na_thread_principal(self._garantir_painel_inicial_visivel)

    def definir_modo(self, modo: str) -> None:
        """
        Define o modo operacional do overlay: 'idle', 'listening' ou 'processing'.
        Idempotente para preservar a dissolução suave de 0.35s ao retornar a 'idle'.
        """
        modo_normalizado = modo if modo in ("idle", "listening", "processing") else "idle"

        with self._trava:
            if modo_normalizado == self._modo_solicitado and (
                modo_normalizado != "listening" or self._esta_visivel
            ):
                return
            self._modo_solicitado = modo_normalizado

        if modo_normalizado in ("listening", "processing"):
            self.iniciar()

        def _aplicar_modo_interface() -> None:
            self._garantir_painel_na_thread_principal()
            if self._painel is None or self._visao is None:
                return

            if modo_normalizado == "listening":
                if self._bolha_visivel:
                    if self._visao_bolha is not None:
                        self._visao_bolha.ocultar_imediato()
                    if self._painel_bolha is not None:
                        self._painel_bolha.setIgnoresMouseEvents_(True)
                        self._painel_bolha.orderOut_(None)
                    self._bolha_visivel = False
                self._reposicionar_painel_se_necessario()
                self._visao.definir_modo_visual("listening")
                if self._visao_topo is not None:
                    self._visao_topo.definir_modo("listening")
                self._painel.orderFrontRegardless()
                if self._painel_topo is not None:
                    self._painel_topo.orderFrontRegardless()
                self._esta_visivel = True
                self._evento_atividade.set()
            elif modo_normalizado == "processing":
                # Durante transcrição, exibe apenas o ponto superior; linhas centrais somem.
                if self._visao_topo is not None:
                    self._visao_topo.definir_modo("processing")
                if self._painel_topo is not None:
                    self._reafirmar_painel_frente(
                        self._painel_topo,
                        _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO),
                    )
                if self._esta_visivel:
                    self._visao.definir_modo_visual("idle")
                else:
                    self._visao.forcar_ocultacao_imediata()
                    self._painel.orderOut_(None)
                self._evento_atividade.set()
            else:
                if self._visao_topo is not None:
                    self._visao_topo.definir_modo("idle")
                if self._painel_topo is not None:
                    self._reafirmar_painel_frente(
                        self._painel_topo,
                        _obter_quadro_ponto_topo(TAMANHO_PONTO_TOPO),
                    )
                if self._esta_visivel:
                    self._visao.definir_modo_visual("idle")
                    self._evento_atividade.set()
                else:
                    self._visao.forcar_ocultacao_imediata()
                    if not self._bolha_visivel and not self._toast_visivel:
                        self._evento_atividade.clear()

        _executar_na_thread_principal(_aplicar_modo_interface)

    def definir_estilo_overlay(self, estilo: str) -> None:
        """Aplica imediatamente um novo estilo visual ao overlay nativo."""
        def _aplicar() -> None:
            self._garantir_painel_na_thread_principal()
            if self._visao is not None:
                self._visao.definir_estilo(estilo or None)
                self._visao.setNeedsDisplay_(True)

        _executar_na_thread_principal(_aplicar)

    def definir_estilo_toast(self, estilo: str) -> None:
        """Atualiza imediatamente o estilo de empilhamento dos toasts e reajusta a altura do painel."""
        def _aplicar() -> None:
            self._garantir_painel_na_thread_principal()
            if self._visao_toast is not None:
                self._visao_toast.definir_estilo(estilo or None)
                self._sincronizar_geometria_e_clique_toast()
                self._visao_toast.setNeedsDisplay_(True)

        _executar_na_thread_principal(_aplicar)

    def exibir_toast(
        self,
        titulo: str,
        subtitulo: str = "",
        tipo: str = "info",
        duracao_segundos: float = DURACAO_PADRAO_TOAST_SEGUNDOS,
        persistente: bool = False,
        chave_grupo: Optional[str] = None,
        progresso: Optional[float] = None,
        progresso_automatico_tempo: bool = False,
        progresso_estimado_segundos: Optional[float] = None,
        ao_clicar=None,
        rotulo_progresso: Optional[str] = None,
    ) -> None:
        """Exibe pop-up toast em pilha ('prédio/escadinha') com efeito gaveta e barra de progresso."""
        if not (titulo or "").strip():
            return
        self.iniciar()

        def _mostrar_toast_interface() -> None:
            self._garantir_painel_na_thread_principal()
            if self._painel_toast is None or self._visao_toast is None:
                return
            self._visao_toast.exibir(
                titulo=titulo,
                subtitulo=subtitulo,
                tipo=tipo,
                duracao_segundos=duracao_segundos,
                persistente=persistente,
                chave_grupo=chave_grupo,
                progresso=progresso,
                progresso_automatico_tempo=progresso_automatico_tempo,
                progresso_estimado_segundos=progresso_estimado_segundos,
                ao_clicar=ao_clicar,
                rotulo_progresso=rotulo_progresso,
            )
            self._sincronizar_geometria_e_clique_toast()
            self._painel_toast.orderFrontRegardless()
            self._toast_visivel = True
            self._em_transicao_60fps = True
            self._evento_atividade.set()

        _executar_na_thread_principal(_mostrar_toast_interface)

    def ocultar_toast(self, chave_grupo: Optional[str] = None) -> None:
        """Inicia saída suave de um toast específico ou de todos os toasts ativos."""
        def _ocultar_toast_interface() -> None:
            if self._visao_toast is not None and self._toast_visivel:
                self._visao_toast.iniciar_saida(chave_grupo=chave_grupo)
                self._em_transicao_60fps = True
                self._evento_atividade.set()

        _executar_na_thread_principal(_ocultar_toast_interface)

    def ocultar_toasts_por_tipo(self, tipo: str) -> None:
        """Inicia saída suave de todos os toasts ativos de um determinado tipo."""
        def _ocultar_por_tipo_interface() -> None:
            if self._visao_toast is not None and self._toast_visivel:
                qtd = self._visao_toast.iniciar_saida_por_tipo(tipo)
                if qtd > 0:
                    registrar_evento(
                        "overlay",
                        "limpeza_toasts_tipo",
                        "Toasts residuais recolhidos por tipo",
                        tipo=tipo,
                        quantidade=qtd,
                    )
                    self._em_transicao_60fps = True
                    self._evento_atividade.set()

        _executar_na_thread_principal(_ocultar_por_tipo_interface)

    def exibir_bolha_recuperacao(
        self,
        texto: str,
        falha_foco: bool = False,
        duracao_segundos: float = DURACAO_PADRAO_BOLHA_SEGUNDOS,
        ao_clicar=None,
    ) -> None:
        """Exibe a bolha regressiva de 40s (configurável) no canto superior direito da tela ativa."""
        if not (texto or "").strip():
            return
        self.iniciar()

        def _mostrar_bolha_interface() -> None:
            self._garantir_painel_na_thread_principal()
            if self._painel_bolha is None or self._visao_bolha is None:
                return
            quadro_bolha = _obter_quadro_bolha_recuperacao(TAMANHO_BOLHA_RECUPERACAO)
            self._painel_bolha.setFrame_display_(quadro_bolha, False)
            self._painel_bolha.setIgnoresMouseEvents_(False)
            self._visao_bolha.exibir(
                texto=texto,
                falha_foco=falha_foco,
                duracao_segundos=duracao_segundos,
                ao_clicar=ao_clicar,
            )
            self._painel_bolha.orderFrontRegardless()
            self._bolha_visivel = True
            self._evento_atividade.set()

        _executar_na_thread_principal(_mostrar_bolha_interface)

    def ocultar_bolha_recuperacao(self, estourar: bool = False) -> None:
        """Encerra a bolha pós-fala imediatamente ou com animação de estouro."""
        def _ocultar_bolha_interface() -> None:
            if self._visao_bolha is None or self._painel_bolha is None:
                self._bolha_visivel = False
                return
            self._painel_bolha.setIgnoresMouseEvents_(True)
            if estourar and self._bolha_visivel:
                self._visao_bolha.iniciar_estouro()
                self._evento_atividade.set()
            else:
                self._visao_bolha.ocultar_imediato()
                self._painel_bolha.orderOut_(None)
                self._bolha_visivel = False

        _executar_na_thread_principal(_ocultar_bolha_interface)

    def ocultar(self) -> None:
        """Solicita o fechamento suave do overlay (dissolução de 0.35s até desaparecer)."""
        self.definir_modo("idle")

    def parar(self) -> None:
        """Encerra imediatamente a thread de renderização e remove o painel da tela."""
        with self._trava:
            self._modo_solicitado = "idle"
            self._evento_parar.set()
            self._evento_atividade.set()

        def _ocultar_imediato_interface() -> None:
            if self._visao is not None:
                self._visao.forcar_ocultacao_imediata()
            if self._visao_topo is not None:
                self._visao_topo.definir_modo("idle")
            if self._visao_bolha is not None:
                self._visao_bolha.ocultar_imediato()
            if self._visao_toast is not None:
                self._visao_toast.ocultar_imediato()
            if self._painel is not None and self._esta_visivel:
                self._painel.orderOut_(None)
                if self._painel_topo is not None:
                    self._painel_topo.orderOut_(None)
                self._esta_visivel = False
            if self._painel_toast is not None and self._toast_visivel:
                self._painel_toast.orderOut_(None)
                self._toast_visivel = False
            if self._painel_bolha is not None and self._bolha_visivel:
                self._painel_bolha.setIgnoresMouseEvents_(True)
                self._painel_bolha.orderOut_(None)
                self._bolha_visivel = False

        _executar_na_thread_principal(_ocultar_imediato_interface)


overlay_flutuante = OverlayFlutuanteNativo()
