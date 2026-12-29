"""Caçador inteligente de campos de entrada editáveis visíveis na janela ativa."""

import math
import threading
import time
from typing import Any, List, Optional, Tuple

from AppKit import NSScreen
import ApplicationServices as AS
import Quartz

try:
    import config as _modulo_configuracao
    from config import obter_configuracoes
except ImportError:
    from backend import config as _modulo_configuracao
    from backend.config import obter_configuracoes

try:
    import active_app as _modulo_aplicativo_ativo
    from active_app import (
        ativar_acessibilidade_aprimorada,
        eh_elemento_editavel,
        encontrar_areas_web_ax,
        obter_aplicativo_ativo,
        obter_atributo_texto_ax,
        obter_janela_focada_ax,
        obter_papel_ax,
        percorrer_arvore_ax_contextual,
    )
except ImportError:
    from backend import active_app as _modulo_aplicativo_ativo
    from backend.active_app import (
        ativar_acessibilidade_aprimorada,
        eh_elemento_editavel,
        encontrar_areas_web_ax,
        obter_aplicativo_ativo,
        obter_atributo_texto_ax,
        obter_janela_focada_ax,
        obter_papel_ax,
        percorrer_arvore_ax_contextual,
    )

_referencia_inicial_config = obter_configuracoes
_referencia_inicial_app_ativo = obter_aplicativo_ativo

# Cache curto vinculado à assinatura da janela/aba (protegido por trava) para streaming
_trava_cache_campo_ax = threading.Lock()
_cache_campo_ax: dict[str, Any] = {
    "pid": 0,
    "assinatura_janela": None,
    "elemento": None,
    "expira_em": 0.0,
}
_TTL_CACHE_CAMPO_AX_SEGUNDOS = 4.0


def limpar_cache_campo_ax() -> None:
    """Limpa o cache temporário do elemento AX focado."""
    with _trava_cache_campo_ax:
        _cache_campo_ax["pid"] = 0
        _cache_campo_ax["assinatura_janela"] = None
        _cache_campo_ax["elemento"] = None
        _cache_campo_ax["expira_em"] = 0.0


def _altura_tela_primaria_segura() -> float:
    """Obtém altura da tela primária via CoreGraphics (100% thread-safe fora da Main Thread)."""
    try:
        func_main = getattr(Quartz, "CGMainDisplayID", None)
        func_bounds = getattr(Quartz, "CGDisplayBounds", None)
        if func_main is not None and func_bounds is not None:
            ret = func_bounds(func_main())
            altura = float(ret.size.height)
            if altura > 0:
                return altura
    except Exception:
        pass
    try:
        telas = NSScreen.screens()
        if telas and len(telas) > 0:
            return float(telas[0].frame().size.height)
    except Exception:
        pass
    return 900.0


def converter_ponto_ax_para_cocoa(ax_x: float, ax_y: float, ax_altura: float = 0.0) -> Tuple[float, float]:
    """
    Converte coordenada da API de Acessibilidade (origem no topo-esquerdo da tela principal,
    Y cresce para baixo) para coordenada AppKit/Cocoa (origem na base-esquerda, Y cresce para cima).
    """
    altura_primaria = _altura_tela_primaria_segura()
    cocoa_y = altura_primaria - float(ax_y) - (float(ax_altura) * 0.5)
    return (float(ax_x), float(cocoa_y))


def _extrair_quadro_intervalo_texto_ax(elemento: Any) -> Optional[Tuple[float, float, float, float]]:
    """Tenta obter o retângulo exato do cursor de texto via AXSelectedTextRange + AXBoundsForRange."""
    if elemento is None:
        return None
    try:
        err_rng, intervalo = AS.AXUIElementCopyAttributeValue(
            elemento, "AXSelectedTextRange", None
        )
        if err_rng != 0 or intervalo is None:
            return None
        func_param = getattr(AS, "AXUIElementCopyParameterizedAttributeValue", None)
        if func_param is None:
            return None
        err_b, bounds_val = func_param(elemento, "AXBoundsForRange", intervalo, None)
        if err_b != 0 or bounds_val is None:
            return None
        tipo_rect = getattr(AS, "kAXValueTypeCGRect", None)
        func_val = getattr(AS, "AXValueGetValue", None)
        if func_val is not None and tipo_rect is not None:
            ok, rect = func_val(bounds_val, tipo_rect, None)
            if ok and rect is not None:
                ox = float(rect.origin.x)
                oy = float(rect.origin.y)
                lw = float(rect.size.width)
                lh = float(rect.size.height)
                if lh > 0 or lw > 0:
                    return (ox, oy, max(2.0, lw), max(12.0, lh))
        if hasattr(bounds_val, "origin") and hasattr(bounds_val, "size"):
            return (
                float(bounds_val.origin.x),
                float(bounds_val.origin.y),
                max(2.0, float(bounds_val.size.width)),
                max(12.0, float(bounds_val.size.height)),
            )
    except Exception:
        pass
    return None


def obter_coordenada_cursor_ou_campo_focado(elemento_preferido: Any = None) -> dict[str, Any]:
    """
    Descobre a posição real na tela (em coordenadas Cocoa) do cursor de texto atual para
    ancorar animações de inserção (raio, portal, arremesso, etc.):
    1. `AXSelectedTextRange` → `AXBoundsForRange` (posição exata do caret);
    2. `AXPosition` + `AXSize` do elemento editável focado;
    3. Centro da janela ativa focada;
    4. Fallback seguro no centro da tela ativa.
    """
    alvo_el = elemento_preferido
    if alvo_el is None:
        try:
            sistema = AS.AXUIElementCreateSystemWide()
            err, focado = AS.AXUIElementCopyAttributeValue(
                sistema, getattr(AS, "kAXFocusedUIElementAttribute", "AXFocusedUIElement"), None
            )
            if err == 0 and focado is not None:
                alvo_el = focado
        except Exception:
            alvo_el = None

    if alvo_el is not None:
        quadro_el = _obter_quadro_elemento(alvo_el)
        ret_caret = _extrair_quadro_intervalo_texto_ax(alvo_el)
        if ret_caret is not None:
            # Descarta retângulo espúrio (0, 0) comum em contenteditable vazio fora do quadro do elemento pai
            caret_espurio = (
                abs(ret_caret[0]) < 1.0
                and abs(ret_caret[1]) < 1.0
                and quadro_el is not None
                and (quadro_el[0] > 40.0 or quadro_el[1] > 40.0)
            )
            if not caret_espurio:
                cx, cy = converter_ponto_ax_para_cocoa(
                    ret_caret[0] + (ret_caret[2] * 0.5), ret_caret[1], ret_caret[3]
                )
                return {
                    "x": cx,
                    "y": cy,
                    "largura": ret_caret[2],
                    "altura": ret_caret[3],
                    "origem": "caret_ax",
                }
        if quadro_el is not None and quadro_el[2] > 0 and quadro_el[3] > 0:
            x_alvo = quadro_el[0] + min(quadro_el[2] * 0.35, 140.0)
            cx, cy = converter_ponto_ax_para_cocoa(x_alvo, quadro_el[1], quadro_el[3])
            return {
                "x": cx,
                "y": cy,
                "largura": quadro_el[2],
                "altura": quadro_el[3],
                "origem": "campo_ax",
            }

    # Contingência 3: janela focada do aplicativo ativo
    try:
        dados_app = _ler_aplicativo_ativo_atual()
        pid = int(dados_app.get("pid") or 0)
        if pid > 0:
            el_app = AS.AXUIElementCreateApplication(pid)
            janela = obter_janela_focada_ax(el_app)
            quadro_j = _obter_quadro_elemento(janela) if janela is not None else None
            if quadro_j is not None and quadro_j[2] > 0 and quadro_j[3] > 0:
                cx, cy = converter_ponto_ax_para_cocoa(
                    quadro_j[0] + quadro_j[2] * 0.5,
                    quadro_j[1] + quadro_j[3] * 0.65,
                    24.0,
                )
                return {
                    "x": cx,
                    "y": cy,
                    "largura": quadro_j[2],
                    "altura": quadro_j[3],
                    "origem": "janela_ativa",
                }
    except Exception:
        pass

    # Contingência 4: centro da tela principal (CoreGraphics, thread-safe)
    try:
        func_main = getattr(Quartz, "CGMainDisplayID", None)
        func_bounds = getattr(Quartz, "CGDisplayBounds", None)
        if func_main is not None and func_bounds is not None:
            q = func_bounds(func_main())
            return {
                "x": float(q.origin.x + q.size.width * 0.5),
                "y": float(q.size.height * 0.45),
                "largura": 240.0,
                "altura": 32.0,
                "origem": "tela_centro",
            }
    except Exception:
        pass
    return {"x": 720.0, "y": 420.0, "largura": 240.0, "altura": 32.0, "origem": "padrao"}


def _ler_configuracoes_atuais() -> Any:
    """Obtém as configurações respeitando substituição em testes tanto neste módulo quanto em config."""
    if obter_configuracoes is not _referencia_inicial_config:
        return obter_configuracoes()
    return _modulo_configuracao.obter_configuracoes()


def _ler_aplicativo_ativo_atual() -> dict:
    """Obtém o aplicativo ativo respeitando substituição em testes neste módulo ou em active_app."""
    if obter_aplicativo_ativo is not _referencia_inicial_app_ativo:
        return obter_aplicativo_ativo()
    return _modulo_aplicativo_ativo.obter_aplicativo_ativo()

_TERMOS_SEMANTICOS_CHAT = (
    "mensagem",
    "message",
    "chat",
    "prompt",
    "digite",
    "escreva",
    "pergunt",
    "gemini",
    "claude",
    "chatgpt",
    "ask",
    "escrev",
    "reply",
    "resposta",
    "comentário",
    "comentario",
    "comment",
    "composer",
    "enviar",
    "nota",
    "assunto",
    "corpo",
)

_TERMOS_BARRA_ENDERECO = (
    "address",
    "endereço",
    "endereco",
    "url",
    "omnibox",
    "pesquisar ou digitar",
)

_TERMOS_PESQUISA_LATERAL = (
    "buscar",
    "search",
    "filtrar",
    "find",
    "pesquisar conversa",
    "pesquisar",
    "procurar",
)

_PISTAS_NAVEGADOR_ELECTRON = (
    "chrome",
    "safari",
    "arc",
    "brave",
    "edge",
    "firefox",
    "electron",
    "code",
    "cursor",
    "slack",
    "discord",
    "whatsapp",
    "notion",
)

_ATRIBUTOS_DESCRICAO_AX = (
    "AXPlaceholderValue",
    "AXDescription",
    "AXTitle",
    "AXRoleDescription",
    "AXSubrole",
)


def _obter_limites_telas() -> Optional[Tuple[float, float, float, float]]:
    """Retorna (min_x, min_y, max_x, max_y) da união de todas as telas ativas."""
    limites_coletados: List[Tuple[float, float, float, float]] = []

    try:
        funcao_telas_quartz = getattr(Quartz, "CGGetActiveDisplayList", None)
        funcao_quadro_quartz = getattr(Quartz, "CGDisplayBounds", None)
        if funcao_telas_quartz is not None and funcao_quadro_quartz is not None:
            erro, ids_telas, quantidade = funcao_telas_quartz(16, None, None)
            if erro == 0 and ids_telas and quantidade:
                for id_tela in ids_telas[:quantidade]:
                    retangulo = funcao_quadro_quartz(id_tela)
                    ox = float(retangulo.origin.x)
                    oy = float(retangulo.origin.y)
                    largura = float(retangulo.size.width)
                    altura = float(retangulo.size.height)
                    if largura > 0 and altura > 0:
                        limites_coletados.append((ox, oy, ox + largura, oy + altura))
    except Exception:
        pass

    # Só recorre a NSScreen se CoreGraphics não devolveu nenhuma tela (evita misturar Quartz e Cocoa)
    if not limites_coletados:
        try:
            telas_cocoa = NSScreen.screens()
            if telas_cocoa:
                for tela in telas_cocoa:
                    quadro = tela.frame()
                    ox = float(quadro.origin.x)
                    oy = float(quadro.origin.y)
                    largura = float(quadro.size.width)
                    altura = float(quadro.size.height)
                    if largura > 0 and altura > 0:
                        limites_coletados.append((ox, oy, ox + largura, oy + altura))
        except Exception:
            pass

    if not limites_coletados:
        return None

    menor_x = min(item[0] for item in limites_coletados)
    menor_y = min(item[1] for item in limites_coletados)
    maior_x = max(item[2] for item in limites_coletados)
    maior_y = max(item[3] for item in limites_coletados)
    return (menor_x, menor_y, maior_x, maior_y)


def _extrair_par_numerico(
    valor_ax: Any, tipo_ax: Any, atributos_par: Tuple[str, str]
) -> Optional[Tuple[float, float]]:
    """Converte um AXValue (ou estrutura equivalente em testes) em um par numérico (a, b)."""
    if valor_ax is None:
        return None

    chave_a, chave_b = atributos_par

    try:
        funcao_extrair = getattr(AS, "AXValueGetValue", None)
        if funcao_extrair is not None and tipo_ax is not None:
            sucesso, estrutura = funcao_extrair(valor_ax, tipo_ax, None)
            if sucesso and estrutura is not None:
                if hasattr(estrutura, chave_a) and hasattr(estrutura, chave_b):
                    return (
                        float(getattr(estrutura, chave_a)),
                        float(getattr(estrutura, chave_b)),
                    )
                return (float(estrutura[0]), float(estrutura[1]))
    except Exception:
        pass

    try:
        if hasattr(valor_ax, chave_a) and hasattr(valor_ax, chave_b):
            return (
                float(getattr(valor_ax, chave_a)),
                float(getattr(valor_ax, chave_b)),
            )
        if isinstance(valor_ax, dict) and chave_a in valor_ax and chave_b in valor_ax:
            return (float(valor_ax[chave_a]), float(valor_ax[chave_b]))
        if isinstance(valor_ax, (tuple, list)) and len(valor_ax) >= 2:
            return (float(valor_ax[0]), float(valor_ax[1]))
    except Exception:
        pass

    return None


def _obter_quadro_elemento(
    elemento: Any,
) -> Optional[Tuple[float, float, float, float]]:
    """Extrai (x, y, largura, altura) do elemento via AXPosition e AXSize."""
    if elemento is None:
        return None
    try:
        atributo_pos = getattr(AS, "kAXPositionAttribute", "AXPosition")
        atributo_tam = getattr(AS, "kAXSizeAttribute", "AXSize")
        erro_pos, valor_pos = AS.AXUIElementCopyAttributeValue(
            elemento, atributo_pos, None
        )
        erro_tam, valor_tam = AS.AXUIElementCopyAttributeValue(
            elemento, atributo_tam, None
        )
        if erro_pos != 0 or erro_tam != 0:
            return None

        tipo_ponto = getattr(AS, "kAXValueTypeCGPoint", None)
        tipo_tamanho = getattr(AS, "kAXValueTypeCGSize", None)

        ponto = _extrair_par_numerico(valor_pos, tipo_ponto, ("x", "y"))
        tamanho = _extrair_par_numerico(valor_tam, tipo_tamanho, ("width", "height"))
        if ponto is None or tamanho is None:
            return None

        return (ponto[0], ponto[1], tamanho[0], tamanho[1])
    except Exception:
        return None


def _elemento_esta_focado(elemento: Any) -> bool:
    """Verifica se o atributo AXFocused do elemento é explicitamente verdadeiro."""
    if elemento is None:
        return False
    try:
        atributo_focado = getattr(AS, "kAXFocusedAttribute", "AXFocused")
        erro, focado = AS.AXUIElementCopyAttributeValue(elemento, atributo_focado, None)
        return erro == 0 and bool(focado)
    except Exception:
        return False


def _elemento_esta_visivel(
    elemento: Any,
    quadro: Tuple[float, float, float, float],
    quadro_janela: Optional[Tuple[float, float, float, float]] = None,
) -> bool:
    """Confirma se o elemento não está oculto e possui centro visível na janela ou tela."""
    try:
        erro_oculto, oculto = AS.AXUIElementCopyAttributeValue(
            elemento, "AXHidden", None
        )
        if erro_oculto == 0 and oculto is not None and bool(oculto):
            return False
    except Exception:
        pass

    x, y, largura, altura = quadro
    if largura <= 0 or altura <= 0:
        return False

    centro_x = x + (largura / 2.0)
    centro_y = y + (altura / 2.0)

    if quadro_janela is not None:
        jx, jy, jlargura, jaltura = quadro_janela
        if jlargura > 0 and jaltura > 0:
            if (
                jx - 20.0 <= centro_x <= jx + jlargura + 20.0
                and jy - 20.0 <= centro_y <= jy + jaltura + 20.0
            ):
                return True

    limites = _obter_limites_telas()
    if limites is not None:
        min_x, min_y, max_x, max_y = limites
        if not (
            min_x - 20.0 <= centro_x <= max_x + 20.0
            and min_y - 20.0 <= centro_y <= max_y + 20.0
        ):
            return False

    return True


def _coletar_descricao_elemento(elemento: Any) -> str:
    """Agrega os metadados descritivos curtos do elemento AX para análise semântica."""
    partes: List[str] = []
    for atributo in _ATRIBUTOS_DESCRICAO_AX:
        texto = obter_atributo_texto_ax(elemento, atributo)
        if texto:
            partes.append(texto)
    return " ".join(partes)


def calcular_pontuacao_relevancia(
    papel: str,
    quadro: Tuple[float, float, float, float],
    quadro_janela: Optional[Tuple[float, float, float, float]],
    dentro_area_web: bool,
    ja_focado: bool = False,
    descricao: str = "",
) -> float:
    """Calcula a pontuação de relevância de um candidato a campo de entrada de texto."""
    x, y, largura, altura = quadro
    if largura < 24.0 or altura < 14.0:
        return -1.0

    area_util = float(largura) * float(altura)
    pontuacao = min(110.0, math.log10(max(area_util, 1.0)) * 18.0)

    if ja_focado:
        pontuacao += 500.0

    if dentro_area_web:
        pontuacao += 120.0

    if papel in ("AXTextArea", "AXTextView"):
        pontuacao += 90.0

    descricao_minuscula = (descricao or "").lower()
    if any(termo in descricao_minuscula for termo in _TERMOS_SEMANTICOS_CHAT):
        pontuacao += 75.0

    centro_y = float(y) + (float(altura) / 2.0)

    if not dentro_area_web:
        indicio_barra_endereco = any(
            termo in descricao_minuscula for termo in _TERMOS_BARRA_ENDERECO
        )
        no_topo_janela = False
        if quadro_janela is not None and quadro_janela[3] > 0:
            jy, jaltura = float(quadro_janela[1]), float(quadro_janela[3])
            no_topo_janela = papel in ("AXTextField", "AXComboBox") and (
                -20.0 <= (centro_y - jy) <= 0.12 * jaltura
            )
        if indicio_barra_endereco or no_topo_janela:
            pontuacao -= 220.0

    if quadro_janela is not None and quadro_janela[3] > 0:
        jx, jy, jlargura, jaltura = (
            float(quadro_janela[0]),
            float(quadro_janela[1]),
            float(quadro_janela[2]),
            float(quadro_janela[3]),
        )
        posicao_relativa_y = (centro_y - jy) / jaltura
        if 0.35 <= posicao_relativa_y <= 1.05:
            pontuacao += 35.0
        # Bônus para compositores largos posicionados no terço inferior da janela
        if jlargura > 0 and posicao_relativa_y >= 0.55 and float(largura) >= 0.30 * jlargura:
            pontuacao += 45.0
        # Penaliza campos estreitos de busca na barra lateral esquerda
        if jlargura > 0:
            x_relativo = (float(x) - jx) / jlargura
            if x_relativo < 0.22 and float(largura) < 0.28 * jlargura:
                pontuacao -= 95.0

    # Penaliza campos de pesquisa/filtro quando concorrem com compositores de chat/texto
    indicio_pesquisa = papel == "AXSearchField" or (
        any(termo in descricao_minuscula for termo in _TERMOS_PESQUISA_LATERAL)
        and not any(termo in descricao_minuscula for termo in _TERMOS_SEMANTICOS_CHAT)
    )
    if indicio_pesquisa:
        pontuacao -= 130.0

    return pontuacao


def _coletar_candidatos_pontuados(
    raiz: Any,
    profundidade_maxima: int,
    quadro_janela: Optional[Tuple[float, float, float, float]],
) -> List[Tuple[float, Any]]:
    """Percorre a subárvore AX indicada e pontua todos os elementos editáveis visíveis."""
    candidatos: List[Tuple[float, Any]] = []
    if raiz is None:
        return candidatos

    for elemento, dentro_area_web in percorrer_arvore_ax_contextual(
        raiz, profundidade_maxima=profundidade_maxima
    ):
        if not eh_elemento_editavel(elemento):
            continue

        quadro = _obter_quadro_elemento(elemento)
        if quadro is None:
            continue

        if not _elemento_esta_visivel(elemento, quadro, quadro_janela):
            continue

        papel = obter_papel_ax(elemento)
        ja_focado = _elemento_esta_focado(elemento)
        descricao = _coletar_descricao_elemento(elemento)

        pontuacao = calcular_pontuacao_relevancia(
            papel=papel,
            quadro=quadro,
            quadro_janela=quadro_janela,
            dentro_area_web=dentro_area_web,
            ja_focado=ja_focado,
            descricao=descricao,
        )
        if pontuacao > 0.0:
            candidatos.append((pontuacao, elemento))

    return candidatos


def cacar_input_visivel(profundidade_maxima: Optional[int] = None) -> Optional[Any]:
    """Localiza e ordena por relevância o melhor campo editável visível na aba ou janela ativa."""
    if profundidade_maxima is None:
        try:
            limite_profundidade = int(
                getattr(_ler_configuracoes_atuais(), "profundidade_busca_ax", 28)
            )
        except Exception:
            limite_profundidade = 28
    else:
        limite_profundidade = int(profundidade_maxima)

    dados_app = _ler_aplicativo_ativo_atual()
    pid = int(dados_app.get("pid") or 0)
    if pid <= 0:
        return None

    nome_app_baixo = str(dados_app.get("name") or "").lower()
    eh_navegador_ou_electron = any(
        pista in nome_app_baixo for pista in _PISTAS_NAVEGADOR_ELECTRON
    )

    try:
        elemento_app = AS.AXUIElementCreateApplication(pid)
    except Exception:
        return None

    ativar_acessibilidade_aprimorada(elemento_app)

    janela_focada = obter_janela_focada_ax(elemento_app)
    quadro_janela = (
        _obter_quadro_elemento(janela_focada) if janela_focada is not None else None
    )
    titulo_janela = (
        obter_atributo_texto_ax(janela_focada, "AXTitle")
        if janela_focada is not None
        else ""
    ) or ""
    areas_web = (
        encontrar_areas_web_ax(janela_focada, profundidade_maxima=12)
        if janela_focada is not None
        else []
    )
    url_web = ""
    if areas_web:
        try:
            url_web = obter_atributo_texto_ax(areas_web[0], "AXURL") or ""
        except Exception:
            url_web = ""
    assinatura_janela = (
        pid,
        titulo_janela[:120],
        url_web[:200],
        tuple(round(v, 0) for v in quadro_janela) if quadro_janela else None,
    )

    # Reaproveita campo editável somente na mesma janela/aba/URL se ainda visível dentro de quadro_janela
    agora_mono = time.monotonic()
    el_cache = None
    with _trava_cache_campo_ax:
        if (
            _cache_campo_ax["pid"] == pid
            and _cache_campo_ax["assinatura_janela"] == assinatura_janela
            and _cache_campo_ax["elemento"] is not None
            and agora_mono < float(_cache_campo_ax["expira_em"])
        ):
            el_cache = _cache_campo_ax["elemento"]
    if el_cache is not None:
        quadro_cache = _obter_quadro_elemento(el_cache)
        if (
            quadro_cache is not None
            and eh_elemento_editavel(el_cache)
            and _elemento_esta_visivel(el_cache, quadro_cache, quadro_janela)
        ):
            return el_cache

    candidatos: List[Tuple[float, Any]] = []

    # Estágio 1: busca prioritária dentro de AXWebArea (SPAs, chats e editores web)
    if janela_focada is not None:
        for area in areas_web:
            candidatos.extend(
                _coletar_candidatos_pontuados(area, limite_profundidade, quadro_janela)
            )
        if not candidatos and eh_navegador_ou_electron and areas_web:
            time.sleep(0.06)
            for area in areas_web:
                candidatos.extend(
                    _coletar_candidatos_pontuados(area, limite_profundidade, quadro_janela)
                )

    # Estágio 2: janela focada inteira
    if not candidatos and janela_focada is not None:
        candidatos = _coletar_candidatos_pontuados(
            janela_focada, limite_profundidade, quadro_janela
        )

    # Estágio 3: raiz do aplicativo (contingência)
    if not candidatos:
        candidatos = _coletar_candidatos_pontuados(
            elemento_app, limite_profundidade, quadro_janela
        )

    if not candidatos:
        return None

    candidatos.sort(key=lambda item: item[0], reverse=True)
    melhor = candidatos[0][1]
    with _trava_cache_campo_ax:
        _cache_campo_ax["pid"] = pid
        _cache_campo_ax["assinatura_janela"] = assinatura_janela
        _cache_campo_ax["elemento"] = melhor
        _cache_campo_ax["expira_em"] = time.monotonic() + _TTL_CACHE_CAMPO_AX_SEGUNDOS
    return melhor


def _clicar_centro_e_restaurar_cursor(centro_x: float, centro_y: float) -> bool:
    """Dispara clique esquerdo suave no ponto alvo e restaura imediatamente o cursor original."""
    posicao_original: Optional[Tuple[float, float]] = None
    try:
        evento_leitura = Quartz.CGEventCreate(None)
        if evento_leitura is not None:
            localizacao = Quartz.CGEventGetLocation(evento_leitura)
            ox = (
                float(localizacao.x)
                if hasattr(localizacao, "x")
                else float(localizacao[0])
            )
            oy = (
                float(localizacao.y)
                if hasattr(localizacao, "y")
                else float(localizacao[1])
            )
            posicao_original = (ox, oy)
    except Exception:
        posicao_original = None

    try:
        ponto_clique = (float(centro_x), float(centro_y))
        evento_pressionar = Quartz.CGEventCreateMouseEvent(
            None,
            Quartz.kCGEventLeftMouseDown,
            ponto_clique,
            Quartz.kCGMouseButtonLeft,
        )
        evento_soltar = Quartz.CGEventCreateMouseEvent(
            None,
            Quartz.kCGEventLeftMouseUp,
            ponto_clique,
            Quartz.kCGMouseButtonLeft,
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, evento_pressionar)
        time.sleep(0.015)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, evento_soltar)

        if posicao_original is not None:
            time.sleep(0.02)
            try:
                funcao_reposicionar = getattr(
                    Quartz, "CGWarpMouseCursorPosition", None
                )
                if funcao_reposicionar is not None:
                    funcao_reposicionar(posicao_original)
                else:
                    evento_mover = Quartz.CGEventCreateMouseEvent(
                        None,
                        Quartz.kCGEventMouseMoved,
                        posicao_original,
                        Quartz.kCGMouseButtonLeft,
                    )
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, evento_mover)
            except Exception:
                pass
        return True
    except Exception:
        return False


def focar_elemento(
    elemento: Any, permitir_clique_fallback: Optional[bool] = None
) -> bool:
    """Tenta focar o elemento via AXFocused, AXPress ou clique suave com restauração do mouse."""
    if elemento is None:
        return False

    try:
        atributo_focado = getattr(AS, "kAXFocusedAttribute", "AXFocused")
        AS.AXUIElementSetAttributeValue(elemento, atributo_focado, True)
    except Exception:
        pass

    if _elemento_esta_focado(elemento):
        return True

    try:
        acao_pressionar = getattr(AS, "kAXPressAction", "AXPress")
        AS.AXUIElementPerformAction(elemento, acao_pressionar)
    except Exception:
        pass

    if _elemento_esta_focado(elemento):
        return True

    if permitir_clique_fallback is None:
        try:
            permitir_clique = bool(
                getattr(_ler_configuracoes_atuais(), "clicar_para_focar_input", True)
            )
        except Exception:
            permitir_clique = True
    else:
        permitir_clique = bool(permitir_clique_fallback)

    if not permitir_clique:
        return False

    quadro = _obter_quadro_elemento(elemento)
    if quadro is None:
        return False

    x, y, largura, altura = quadro
    if largura <= 0 or altura <= 0:
        return False

    # Em compositores muito largos (>360px), clica na área esquerda-centro para evitar
    # atingir botões de anexo/microfone/enviar posicionados na borda direita.
    if float(largura) > 360.0:
        deslocamento_x = min(64.0, float(largura) * 0.25)
        alvo_x = float(x) + deslocamento_x
    else:
        alvo_x = float(x) + (float(largura) / 2.0)
    alvo_y = float(y) + (float(altura) / 2.0)
    clicou = _clicar_centro_e_restaurar_cursor(alvo_x, alvo_y)
    if clicou:
        time.sleep(0.04)
    return clicou
