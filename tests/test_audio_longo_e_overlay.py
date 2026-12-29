"""Testes para suporte a gravações longas, recuperação de fatias truncadas e ponto de status no topo."""

import asyncio
import json
from pathlib import Path

import AppKit
import pytest
from AppKit import (
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSGraphicsContext,
    NSMakeRect,
)


def test_transcritor_encadeia_fatias_com_contexto_e_recupera_arquivo_truncado(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida transcrever_fatias e transcrever_registro quando o arquivo principal está corrompido."""
    import history
    import recorder
    import transcriber

    diretorio_audios = ambiente_isolado["diretorio_audios"]
    fatia_0 = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, diretorio_audios / "sessao_longa_chunk_0.ogg"
    )
    fatia_1 = recorder.salvar_arquivo_audio(
        onda_senoidal_fala, diretorio_audios / "sessao_longa_chunk_1.ogg"
    )
    # Simula arquivo principal corrompido/truncado bem menor que as fatias
    arquivo_truncado = diretorio_audios / "sessao_longa.ogg"
    arquivo_truncado.write_bytes(b"OggS")

    gerenciador = history.GerenciadorHistorico()
    recuperadas = gerenciador.recuperar_fatias_orfas()
    assert recuperadas == 1
    registro = gerenciador.obter_registro("sessao_longa")
    assert registro is not None
    assert registro["status"] == "partial"
    assert str(fatia_0) in json.loads(registro["chunk_files_json"])

    chamadas_recebidas: list[tuple[str, str | None]] = []

    class ProvedorFalsoGroq(transcriber.ProvedorGroqSTT):
        async def transcrever(self, caminho_audio: Path, idioma: str = "pt", contexto_anterior: str | None = None):
            chamadas_recebidas.append((Path(caminho_audio).name, contexto_anterior))
            if "chunk_0" in str(caminho_audio):
                return {
                    "ok": True,
                    "text": "Primeira parte da gravação longa.",
                    "provider": "groq",
                    "took_ms": 120,
                    "error": None,
                }
            return {
                "ok": True,
                "text": "Segunda parte com continuidade perfeita.",
                "provider": "groq",
                "took_ms": 130,
                "error": None,
            }

    gestor = transcriber.GerenciadorTranscricao()
    monkeypatch.setattr(gestor, "_provedores", {"groq": ProvedorFalsoGroq()})
    monkeypatch.setattr(gestor, "obter_cadeia_ativa", lambda: [ProvedorFalsoGroq()])

    resultado = asyncio.run(gestor.transcrever_registro(registro, idioma="pt"))
    assert resultado["ok"] is True
    assert "Primeira parte" in resultado["text"]
    assert "Segunda parte" in resultado["text"]
    assert len(chamadas_recebidas) == 2
    assert chamadas_recebidas[0][1] is None
    assert "Primeira parte" in (chamadas_recebidas[1][1] or "")


def test_reescritor_divide_textos_longos_e_usa_modelo_contingencia(
    monkeypatch: pytest.MonkeyPatch,
):
    """Garante reescrita em blocos acima de 2400 chars e fallback automático quando modelo retorna HTTP 404."""
    import rewriter

    texto_grande = ("Esta é uma frase de teste bastante clara para o gravador longo. " * 60).strip()
    assert len(texto_grande) > 3000

    modelos_chamados: list[str] = []

    class RespostaHttpSimulada:
        def __init__(self, codigo: int, dados: dict | None = None, texto: str = ""):
            self.status_code = codigo
            self._dados = dados or {}
            self.text = texto

        def json(self):
            return self._dados

    class ClienteAsyncSimulado:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, headers=None, json=None):
            _ = headers
            modelo = json["model"]
            modelos_chamados.append(modelo)
            if modelo == "qwen/qwen3.8-27b":
                return RespostaHttpSimulada(404, texto="model_not_found")
            conteudo = json["messages"][1]["content"]
            return RespostaHttpSimulada(
                200,
                {"choices": [{"message": {"content": conteudo}}]},
            )

    monkeypatch.setattr(rewriter.httpx, "AsyncClient", ClienteAsyncSimulado)
    instancia = rewriter.ReescritorTexto(chave_api="chave-teste-falsa")
    res = asyncio.run(
        instancia.reescrever(texto_grande, tom="semiformal", correcao_gramatical=True)
    )

    assert res["ok"] is True
    assert res["fallback_used"] is False
    assert "llama-3.3-70b-versatile" in modelos_chamados
    assert len(res["text"]) >= len(texto_grande) - 20


def test_visao_ponto_topo_renderiza_em_escuta_e_processamento():
    """Valida desenho offscreen do indicador compacto de canto superior direito."""
    import floating_overlay

    quadro_topo = floating_overlay._obter_quadro_ponto_topo()
    assert float(quadro_topo.size.width) == floating_overlay.TAMANHO_PONTO_TOPO

    visao = floating_overlay.VisaoPontoStatusTopo.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, 22.0, 22.0)
    )
    assert visao is not None
    assert visao.isOpaque() is False

    for modo in ("idle", "listening", "processing"):
        visao.definir_modo(modo)
        bitmap = (
            NSBitmapImageRep.alloc()
            .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
                None, 22, 22, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
            )
        )
        ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
        NSGraphicsContext.saveGraphicsState()
        try:
            NSGraphicsContext.setCurrentContext_(ctx)
            visao.drawRect_(NSMakeRect(0.0, 0.0, 22.0, 22.0))
            ctx.flushGraphics()
        finally:
            NSGraphicsContext.restoreGraphicsState()
        cor_centro = bitmap.colorAtX_y_(11, 11)
        assert cor_centro is not None
        assert float(cor_centro.alphaComponent()) > 0.5


def test_salvar_audio_longo_em_blocos_nao_estoura_pilha(
    ambiente_isolado: dict[str, Path],
    onda_senoidal_fala,
):
    """Valida gravação de 90 segundos (1.440.000 amostras) sem stack overflow em libvorbis."""
    import numpy as np
    import soundfile as sf
    import recorder

    diretorio_audios = ambiente_isolado["diretorio_audios"]
    # 360 repetições de 4000 amostras = 1.440.000 amostras = 90s @ 16kHz
    audio_longo = np.tile(onda_senoidal_fala, 360)
    destino = diretorio_audios / "audio_longo_90s.ogg"
    salvo = recorder.salvar_arquivo_audio(audio_longo, destino, 16000)
    assert salvo.exists()
    assert salvo.stat().st_size > 10000
    info = sf.info(str(salvo))
    assert float(info.duration) >= 89.0


def _renderizar_visao_offscreen(visao, tamanho: int) -> NSBitmapImageRep:
    """Auxiliar para desenhar uma NSView em bitmap offscreen nos testes."""
    bitmap = (
        NSBitmapImageRep.alloc()
        .initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None,
            tamanho,
            tamanho,
            8,
            4,
            True,
            False,
            NSCalibratedRGBColorSpace,
            0,
            0,
        )
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(ctx)
        visao.drawRect_(NSMakeRect(0.0, 0.0, float(tamanho), float(tamanho)))
        ctx.flushGraphics()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    return bitmap


def test_bolha_recuperacao_contagem_pizza_estouro_e_clique():
    """Valida desenho de contagem regressiva em pizza (20s), bordas transparentes, clique e estouro."""
    import time
    import floating_overlay

    quadro_bolha = floating_overlay._obter_quadro_bolha_recuperacao()
    assert float(quadro_bolha.size.width) == floating_overlay.TAMANHO_BOLHA_RECUPERACAO

    tamanho = int(floating_overlay.TAMANHO_BOLHA_RECUPERACAO)
    visao = floating_overlay.VisaoBolhaRecuperacao.alloc().initWithFrame_(
        NSMakeRect(0.0, 0.0, float(tamanho), float(tamanho))
    )
    assert visao is not None
    assert visao.isOpaque() is False
    assert visao.acceptsFirstMouse_(None) is True

    textos_recebidos: list[str] = []

    import threading

    sinal = threading.Event()

    def _ao_clicar(txt: str) -> None:
        textos_recebidos.append(txt)
        sinal.set()

    # 1. Exibição normal (sem falha de foco) e metade do tempo decorrido (10s de 20s)
    visao.exibir(
        "Texto de teste para recuperar",
        falha_foco=False,
        duracao_segundos=20.0,
        ao_clicar=_ao_clicar,
    )
    visao._instante_inicio = time.monotonic() - 10.0
    bitmap_normal = _renderizar_visao_offscreen(visao, tamanho)
    cor_centro = bitmap_normal.colorAtX_y_(26, 26)
    assert cor_centro is not None
    assert float(cor_centro.alphaComponent()) > 0.35

    for px, py in ((0, 26), (51, 26), (26, 0), (26, 51)):
        borda = bitmap_normal.colorAtX_y_(px, py)
        assert float(borda.alphaComponent()) == 0.0

    # 2. Exibição com alerta de foco (cores âmbar/coral)
    visao.exibir(
        "Sem foco ativo",
        falha_foco=True,
        duracao_segundos=20.0,
        ao_clicar=_ao_clicar,
    )
    bitmap_alerta = _renderizar_visao_offscreen(visao, tamanho)
    cor_alerta = bitmap_alerta.colorAtX_y_(26, 26)
    assert float(cor_alerta.alphaComponent()) > 0.45

    # 3. Clique dispara callback e animação de estouro de balão sem tocar nas bordas
    visao.mouseDown_(None)
    assert sinal.wait(timeout=1.5) is True
    assert textos_recebidos == ["Sem foco ativo"]
    assert visao._estourando is True

    visao._instante_estouro = time.monotonic() - 0.14
    assert visao.atualizar_animacao() is True
    bitmap_estouro = _renderizar_visao_offscreen(visao, tamanho)
    for px, py in ((0, 26), (51, 26), (26, 0), (26, 51)):
        borda_estouro = bitmap_estouro.colorAtX_y_(px, py)
        assert float(borda_estouro.alphaComponent()) == 0.0

    visao._instante_estouro = time.monotonic() - 0.40
    assert visao.atualizar_animacao() is False
    assert visao._ativo is False


def test_configuracoes_e_daemon_bolha_recuperacao(
    ambiente_isolado: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
):
    """Valida novas configurações da bolha de 20s e cópia rápida da última transcrição."""
    import pyperclip
    import config
    import daemon

    padrao = config.obter_configuracoes()
    assert padrao.modo_bolha_recuperacao == "sempre"
    assert padrao.acao_clique_bolha == "copiar"
    assert padrao.duracao_bolha_recuperacao_segundos == 30
    assert padrao.duracao_bolha_recuperacao_longa_segundos == 60
    assert padrao.limiar_gravacao_longa_segundos == 300
    assert padrao.parada_silencio_segundos == 120
    assert padrao.sobreposicao_fatia_segundos == 1.0
    assert padrao.tentativas_por_provedor == 3

    dicionario = padrao.para_dicionario_api()
    assert dicionario["recovery_bubble_mode"] == "sempre"
    assert dicionario["recovery_bubble_click_action"] == "copiar"
    assert dicionario["recovery_bubble_seconds"] == 30
    assert dicionario["recovery_bubble_long_seconds"] == 60
    assert dicionario["recovery_long_threshold_seconds"] == 300
    assert dicionario["silence_auto_stop_seconds"] == 120

    atualizado = config.atualizar_configuracoes(
        {
            "recovery_bubble_mode": "somente_falha",
            "recovery_bubble_click_action": "colar_com_atraso",
            "recovery_bubble_seconds": 25,
        }
    )
    assert atualizado.modo_bolha_recuperacao == "somente_falha"
    assert atualizado.acao_clique_bolha == "colar_com_atraso"
    assert atualizado.duracao_bolha_recuperacao_segundos == 25

    copiados: list[str] = []
    monkeypatch.setattr(pyperclip, "copy", lambda txt: copiados.append(txt))

    servico = daemon.ServicoVoz()
    assert servico.copiar_ultimo_texto("Frase finalizada com sucesso") is True
    assert copiados == ["Frase finalizada com sucesso"]

    recebidos: list[tuple[str, bool]] = []
    servico.ao_concluir_transcricao = lambda t, ok: recebidos.append((t, ok))
    servico._notificar_conclusao_transcricao("Teste callback", False)
    assert recebidos == [("Teste callback", False)]


def test_painel_flutuante_acompanha_todos_espacos_e_tela_cheia(monkeypatch: pytest.MonkeyPatch):
    """Garante nível máximo de janela, ausência de Stationary e reafirmação ao trocar Space."""
    import floating_overlay

    quadro = floating_overlay._obter_quadro_ponto_topo()
    controlador = floating_overlay.OverlayFlutuanteNativo()
    painel = controlador._configurar_painel_flutuante(quadro)

    comportamento = int(painel.collectionBehavior())
    assert comportamento & int(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces)
    assert comportamento & int(AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
    assert not (comportamento & int(AppKit.NSWindowCollectionBehaviorStationary))
    assert int(painel.level()) >= int(AppKit.NSScreenSaverWindowLevel)
    assert painel.isFloatingPanel() is True

    chamadas_frente: list[str] = []

    class PainelEspiao:
        def __init__(self, nome: str) -> None:
            self.nome = nome

        def setFrame_display_(self, _q, _d) -> None:
            pass

        def setLevel_(self, _n) -> None:
            pass

        def orderFrontRegardless(self) -> None:
            chamadas_frente.append(self.nome)

    controlador._painel = PainelEspiao("principal")
    controlador._painel_topo = PainelEspiao("topo")
    controlador._painel_bolha = PainelEspiao("bolha")
    controlador._modo_solicitado = "idle"
    controlador._bolha_visivel = True

    agendados: list[float] = []
    monkeypatch.setattr(floating_overlay.AppHelper, "callLater", lambda atraso, _fn: agendados.append(atraso))

    controlador._ao_trocar_janela_ou_espaco()
    assert "topo" in chamadas_frente
    assert "bolha" in chamadas_frente
    assert "principal" not in chamadas_frente
    assert agendados == [0.35, 0.8]
