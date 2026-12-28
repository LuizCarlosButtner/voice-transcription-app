"""Servidor FastAPI, streaming de eventos em tempo real e inicialização unificada do aplicativo."""

import asyncio
import base64
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

# Amplia a pilha padrão de threads secundárias no macOS (512 KB -> 8 MB)
# evitando estouro de pilha (SIGBUS) em bibliotecas C de áudio (libsndfile/libvorbis)
try:
    threading.stack_size(8 * 1024 * 1024)
except Exception:
    pass
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import config
from active_app import (
    acessibilidade_ativa,
    monitoramento_entrada_ativo,
    obter_aplicativo_ativo,
)
from autostart import (
    autoinicio_esta_instalado,
    desinstalar_autoinicio,
    instalar_autoinicio,
)
from config import (
    ARQUIVO_BANCO_HISTORICO,
    DIRETORIO_AUDIOS,
    atualizar_configuracoes,
    obter_chave_groq,
    obter_configuracoes,
)
from daemon import servico_voz
from history import gerenciador_historico, validar_caminho_audio_seguro
from protocolo_inicializacao import protocolo_inicializacao
from recorder import obter_status_microfone_macos
from registrador_logs import (
    configurar_logging_aplicacao,
    ler_ultimas_linhas_log,
    limpar_arquivo_log,
    registrar_evento,
)
from rewriter import reescritor
from roteador_chaves_groq import redigir_segredos, roteador_chaves_groq
from transcriber import transcritor

_TAMANHO_MAXIMO_BASE64_BYTES = 45 * 1024 * 1024  # ~33 MB de áudio decodificado
_TAMANHO_MAXIMO_CORPO_HTTP_BYTES = 48 * 1024 * 1024
_PADRAO_ID_SEGURO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_trava_inicializacao = threading.Lock()
_inicializado = False


def inicializar_servicos() -> Optional[dict[str, Any]]:
    """Executa o protocolo de autoteste e inicia a escuta global apenas uma vez por processo."""
    global _inicializado
    with _trava_inicializacao:
        if _inicializado:
            return protocolo_inicializacao.obter_ultimo_relatorio()

        configurar_logging_aplicacao()
        registrar_evento("main", "boot", "Inicializando serviços do Voice Transcription App")

        relatorio = None
        try:
            relatorio = protocolo_inicializacao.executar_autoteste_com_auto_reparo(
                servico_voz_ref=servico_voz,
                recarregar_audio=True,
                executar_teste_gravacao=True,
            )
            registrar_evento(
                "main",
                "autoteste_boot",
                "Protocolo de autoteste concluído",
                nivel="INFO" if (relatorio or {}).get("ok") else "WARNING",
                ok=(relatorio or {}).get("ok"),
                duracao_ms=(relatorio or {}).get("duracao_ms"),
                reparo_aplicado=(relatorio or {}).get("reparo_aplicado"),
            )
        except Exception as erro:
            registrar_evento(
                "main",
                "autoteste_erro",
                "Falha ao executar autoteste de inicialização",
                nivel="ERROR",
                incluir_traceback=True,
                erro=redigir_segredos(str(erro)),
            )

        try:
            servico_voz.iniciar_escuta()
            registrar_evento("main", "escuta", "Escuta global de atalho inicializada")
        except Exception as erro:
            registrar_evento(
                "main",
                "escuta_erro",
                "Não foi possível iniciar escuta global de atalho",
                nivel="ERROR",
                incluir_traceback=True,
                erro=redigir_segredos(str(erro)),
            )

        # Retenção automática opcional de áudios antigos já enviados (0 = nunca apagar)
        try:
            dias_retencao = int(getattr(obter_configuracoes(), "dias_retencao_audios", 0) or 0)
            if dias_retencao > 0:
                gerenciador_historico.limpar_audios_antigos(dias=dias_retencao)
        except Exception:
            pass

        _inicializado = True
        return relatorio


def encerrar_servicos() -> None:
    """Encerra de forma limpa o escutador global ao finalizar o ciclo de vida."""
    global _inicializado
    with _trava_inicializacao:
        try:
            servico_voz.parar_escuta()
        except Exception:
            pass
        _inicializado = False


@asynccontextmanager
async def ciclo_vida_aplicacao(aplicacao: FastAPI):
    """Gerencia a inicialização idempotente e o desligamento do backend FastAPI."""
    inicializar_servicos()
    try:
        yield
    finally:
        encerrar_servicos()


app = FastAPI(
    title="Voice Transcription Daemon & API",
    description="Backend local para transcrição universal de voz no macOS",
    version="1.0.0",
    lifespan=ciclo_vida_aplicacao,
)

def _origens_locais_permitidas() -> set[str]:
    """Calcula o conjunto estrito de origens aceitas apenas na porta ativa de loopback."""
    porta_ativa = int(getattr(obter_configuracoes(), "porta", 8100) or 8100)
    return {
        f"http://127.0.0.1:{porta_ativa}",
        f"http://localhost:{porta_ativa}",
        f"https://127.0.0.1:{porta_ativa}",
        f"https://localhost:{porta_ativa}",
    }


def _hosts_locais_permitidos() -> set[str]:
    """Hosts permitidos no cabeçalho Host para bloquear ataques de DNS Rebinding."""
    porta_ativa = int(getattr(obter_configuracoes(), "porta", 8100) or 8100)
    return {
        f"127.0.0.1:{porta_ativa}",
        f"localhost:{porta_ativa}",
        f"[::1]:{porta_ativa}",
        "127.0.0.1",
        "localhost",
        "[::1]",
        "testserver",
    }


@app.middleware("http")
async def _validar_origem_local_segura(requisicao: Request, chamar_proximo):
    """
    Protege a API loopback contra DNS Rebinding (Host), CSRF cross-site (Sec-Fetch-Site/Origin),
    acesso cross-port de outros servidores locais e payloads HTTP desproporcionais.
    """
    cabecalho_host = (requisicao.headers.get("host") or "").strip().lower()
    if cabecalho_host and cabecalho_host not in _hosts_locais_permitidos():
        registrar_evento(
            "seguranca",
            "host_bloqueado",
            "Requisição bloqueada por cabeçalho Host inválido (anti-DNS Rebinding)",
            nivel="WARNING",
            host=cabecalho_host,
            caminho=requisicao.url.path,
        )
        return JSONResponse(
            status_code=403,
            content={"detail": "Cabeçalho Host não autorizado pela política local (anti-DNS Rebinding)."},
        )

    sec_fetch_site = (requisicao.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
        registrar_evento(
            "seguranca",
            "csrf_bloqueado",
            "Requisição cross-site bloqueada (Sec-Fetch-Site)",
            nivel="WARNING",
            sec_fetch_site=sec_fetch_site,
            caminho=requisicao.url.path,
        )
        return JSONResponse(
            status_code=403,
            content={"detail": "Requisição cross-site bloqueada pela política de segurança local."},
        )

    origem = requisicao.headers.get("origin")
    origens_permitidas = _origens_locais_permitidas()
    origem_limpa = origem.strip().lower() if origem is not None else None
    if origem_limpa is not None and origem_limpa not in origens_permitidas:
        registrar_evento(
            "seguranca",
            "origem_bloqueada",
            "Origem externa ou cross-port bloqueada",
            nivel="WARNING",
            origin=origem_limpa,
            caminho=requisicao.url.path,
        )
        return JSONResponse(
            status_code=403,
            content={"detail": "Origem externa bloqueada pela política de segurança local."},
        )

    tamanho_corpo_str = requisicao.headers.get("content-length")
    if tamanho_corpo_str:
        try:
            if int(tamanho_corpo_str) > _TAMANHO_MAXIMO_CORPO_HTTP_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Tamanho da requisição excede o limite de segurança permitido."},
                )
        except ValueError:
            pass

    if requisicao.method == "OPTIONS" and origem_limpa in origens_permitidas:
        resposta_preflight = JSONResponse(status_code=204, content=None)
        resposta_preflight.headers["Access-Control-Allow-Origin"] = origem.strip()
        resposta_preflight.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
        resposta_preflight.headers["Access-Control-Allow-Headers"] = "Content-Type, Accept"
        resposta_preflight.headers["Vary"] = "Origin"
        return resposta_preflight

    resposta = await chamar_proximo(requisicao)
    if origem_limpa is not None and origem_limpa in origens_permitidas:
        resposta.headers["Access-Control-Allow-Origin"] = origem.strip()
        resposta.headers["Vary"] = "Origin"
    resposta.headers.setdefault("X-Content-Type-Options", "nosniff")
    resposta.headers.setdefault("X-Frame-Options", "DENY")
    resposta.headers.setdefault("Referrer-Policy", "no-referrer")
    return resposta


def _validar_identificador_seguro(identificador: str) -> str:
    """Impede Path Traversal ou caracteres de controle em identificadores de rota."""
    limpo = (identificador or "").strip()
    if not limpo or ".." in limpo or "/" in limpo or "\\" in limpo or not _PADRAO_ID_SEGURO.match(limpo):
        raise HTTPException(status_code=400, detail="Identificador inválido")
    return limpo


# --- Modelos de Entrada Pydantic ---


class RequisicaoTranscricao(BaseModel):
    """Carga de entrada para transcrição direta de áudio codificado em base64."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    dados_base64: str = Field(
        alias="dataBase64",
        description="Áudio codificado em base64",
    )
    tipo_mime: str = Field(default="audio/wav", alias="mimeType")
    idioma: Optional[str] = Field(default=None, alias="language")
    tom: Optional[str] = Field(default=None, alias="tone")
    traduzir_para_ingles: Optional[bool] = Field(
        default=None,
        alias="translate_to_english",
    )


class RequisicaoReescrita(BaseModel):
    """Carga de entrada para reescrita isolada de texto."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    texto: str = Field(alias="text", max_length=100_000)
    tom: Optional[str] = Field(default=None, alias="tone")
    correcao_gramatical: Optional[bool] = Field(
        default=None,
        alias="grammar_correction",
    )
    traduzir_para_ingles: Optional[bool] = Field(
        default=None,
        alias="translate_to_english",
    )


class AtualizacaoConfiguracoes(BaseModel):
    """Carga parcial de atualização aceitando todos os campos de Configuracoes."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    atalho: Optional[str] = Field(default=None, alias="hotkey")
    modo_acionamento: Optional[str] = Field(default=None)
    modo_alternar: Optional[bool] = Field(default=None, alias="toggle_mode")
    limiar_toque_segundos: Optional[float] = Field(
        default=None,
        alias="tap_threshold_seconds",
    )
    idioma: Optional[str] = Field(default=None, alias="language")
    provedor: Optional[str] = Field(default=None, alias="provider")
    provedor_contingencia: Optional[str] = Field(
        default=None,
        alias="fallback_provider",
    )
    cadeia_provedores_contingencia: Optional[list[str]] = Field(
        default=None,
        alias="fallback_chain",
    )
    tentativas_por_provedor: Optional[int] = Field(
        default=None,
        ge=1,
        le=5,
        alias="provider_max_retries",
    )
    modelo_whisper_local: Optional[str] = Field(
        default=None,
        alias="local_whisper_model",
    )
    modelo_stt_groq: Optional[str] = Field(default=None, alias="groq_stt_model")
    modelo_llm_groq: Optional[str] = Field(default=None, alias="groq_llm_model")
    modo_roteamento_groq: Optional[str] = Field(default=None, alias="groq_routing_mode")
    estrategia_roteamento_groq: Optional[str] = Field(
        default=None, alias="groq_routing_strategy"
    )
    erros_para_molho_groq: Optional[int] = Field(
        default=None, alias="groq_errors_before_cooldown"
    )
    molho_imediato_em_429: Optional[bool] = Field(
        default=None, alias="groq_immediate_cooldown_on_429"
    )
    degraus_molho_minutos: Optional[list[int]] = Field(
        default=None, alias="groq_cooldown_steps_minutes"
    )
    dias_alerta_chave_falha: Optional[int] = Field(
        default=None, alias="groq_key_alert_after_days"
    )
    alertas_chave_por_dia: Optional[int] = Field(
        default=None, alias="groq_key_alerts_per_day"
    )
    local_apenas_emergencia: Optional[bool] = Field(
        default=None, alias="local_emergency_only"
    )
    tom: Optional[str] = Field(default=None, alias="tone")
    tons_disponiveis: Optional[list[str]] = Field(
        default=None,
        alias="available_tones",
    )
    correcao_gramatical: Optional[bool] = Field(
        default=None,
        alias="grammar_correction",
    )
    traduzir_para_ingles: Optional[bool] = Field(
        default=None,
        alias="translate_to_english",
    )
    apps_traducao_automatica: Optional[list[str]] = Field(
        default=None,
        alias="translate_auto_apps",
    )
    adicionar_no_cursor: Optional[bool] = Field(
        default=None,
        alias="append_at_cursor",
    )
    metodo_insercao: Optional[str] = Field(default=None, alias="insertion_method")
    cacar_input_automatico: Optional[bool] = Field(
        default=None,
        alias="auto_hunt_input",
    )
    clicar_para_focar_input: Optional[bool] = Field(
        default=None,
        alias="click_to_focus_input",
    )
    profundidade_busca_ax: Optional[int] = Field(
        default=None, ge=1, le=64, alias="ax_search_depth"
    )
    alerta_modal_sem_foco: Optional[bool] = Field(
        default=None,
        alias="no_focus_modal_alert",
    )
    backup_fatias_ativo: Optional[bool] = Field(
        default=None,
        alias="chunk_backup_enabled",
    )
    inicio_fatias_segundos: Optional[int] = Field(
        default=None,
        alias="chunk_start_seconds",
    )
    duracao_fatia_segundos: Optional[int] = Field(default=None, alias="chunk_seconds")
    sobreposicao_fatia_segundos: Optional[float] = Field(
        default=None,
        alias="chunk_overlap_seconds",
    )
    corte_inteligente_pausa_ativo: Optional[bool] = Field(
        default=None,
        alias="smart_pause_split_enabled",
    )
    janela_busca_pausa_segundos: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=12.0,
        alias="smart_pause_search_window_seconds",
    )
    parada_silencio_segundos: Optional[int] = Field(
        default=None,
        alias="silence_auto_stop_seconds",
    )
    transcricao_progressiva_ativa: Optional[bool] = Field(
        default=None, alias="progressive_transcription_enabled"
    )
    insercao_progressiva_ativa: Optional[bool] = Field(
        default=None, alias="progressive_insertion_enabled"
    )
    reescrever_no_streaming: Optional[bool] = Field(
        default=None, alias="progressive_rewrite_enabled"
    )
    formato_notificacao_recuperacao: Optional[str] = Field(
        default=None, alias="recovery_notification_format"
    )
    modo_bolha_recuperacao: Optional[str] = Field(
        default=None,
        alias="recovery_bubble_mode",
    )
    acao_clique_bolha: Optional[str] = Field(
        default=None,
        alias="recovery_bubble_click_action",
    )
    duracao_bolha_recuperacao_segundos: Optional[int] = Field(
        default=None,
        alias="recovery_bubble_seconds",
    )
    exibir_toasts_nativos: Optional[bool] = Field(
        default=None,
        alias="native_toasts_enabled",
    )
    estilo_overlay: Optional[str] = Field(
        default=None,
        alias="overlay_style",
    )
    estilo_toast: Optional[str] = Field(
        default=None,
        alias="toast_style",
    )
    modo_toasts_fatias: Optional[str] = Field(
        default=None,
        alias="chunk_toasts_mode",
    )
    barra_progresso_toast_ativa: Optional[bool] = Field(
        default=None,
        alias="toast_progress_bar_enabled",
    )
    tema_cor_progresso_toast: Optional[str] = Field(
        default=None,
        alias="toast_progress_color_theme",
    )
    max_toasts_visiveis: Optional[int] = Field(
        default=None,
        alias="max_visible_toasts",
    )
    auto_reiniciar_apos_erros: Optional[int] = Field(
        default=None,
        alias="auto_restart_error_threshold",
    )
    dias_retencao_audios: Optional[int] = Field(
        default=None,
        alias="audio_retention_days",
    )
    endereco_host: Optional[str] = Field(default=None, alias="host")
    porta: Optional[int] = Field(default=None, ge=1024, le=65535, alias="port")
    iniciar_no_login: Optional[bool] = Field(default=None, alias="auto_start_login")


class RequisicaoAdicionarChaveGroq(BaseModel):
    """Carga para cadastrar uma nova chave Groq no cofre local (chmod 0600)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    chave_api: str = Field(alias="api_key", max_length=300)
    apelido: str = Field(default="", alias="label", max_length=80)
    ativa: bool = Field(default=True, alias="enabled")
    testar_antes: bool = Field(default=False, alias="test_first")


class RequisicaoImportarLoteGroq(BaseModel):
    """Carga para importar várias chaves Groq em lote (uma por linha)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    conteudo: str = Field(alias="lines", max_length=32_768)


class RequisicaoAtualizarChaveGroq(BaseModel):
    """Carga parcial para renomear, pausar/ativar ou ajustar prioridade de uma chave."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    apelido: Optional[str] = Field(default=None, alias="label")
    ativa: Optional[bool] = Field(default=None, alias="enabled")
    prioridade: Optional[int] = Field(default=None, alias="priority")


class RequisicaoReordenarChavesGroq(BaseModel):
    """Carga com a lista ordenada de identificadores das chaves Groq."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    ordem_ids: list[str] = Field(alias="order")


class RequisicaoLimpezaAudios(BaseModel):
    """Carga para limpeza segura de arquivos de áudio antigos já enviados."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    dias: int = Field(default=30, ge=1, le=3650, alias="days")


# --- Funções Auxiliares de Mídia ---


def _extensao_por_tipo_mime(tipo_mime: str) -> str:
    """Resolve a extensão de arquivo adequada para o tipo MIME recebido."""
    texto_mime = (tipo_mime or "").lower()
    if "webm" in texto_mime:
        return ".webm"
    if "ogg" in texto_mime or "opus" in texto_mime:
        return ".ogg"
    if "mp4" in texto_mime or "m4a" in texto_mime:
        return ".m4a"
    return ".wav"


def _tipo_mime_por_arquivo(caminho_audio: Path) -> str:
    """Resolve o media_type HTTP real a partir da extensão do arquivo no disco."""
    extensao = caminho_audio.suffix.lower()
    if extensao in (".ogg", ".oga", ".opus"):
        return "audio/ogg"
    if extensao == ".wav":
        return "audio/wav"
    if extensao == ".webm":
        return "audio/webm"
    if extensao in (".m4a", ".mp4"):
        return "audio/mp4"
    return "audio/wav"


# --- Rotas HTTP ---


@app.get("/health")
def verificar_saude() -> dict[str, Any]:
    """Verifica disponibilidade imediata do servidor HTTP e presença da chave Groq."""
    resumo_byok = roteador_chaves_groq.obter_resumo()
    return {
        "status": "ok",
        "app": "Voice Transcription Daemon & API",
        "version": "1.0.0",
        "groq_key_configured": bool(obter_chave_groq()) or resumo_byok.get("chaves_ativas", 0) > 0,
        "groq_keys_available": resumo_byok.get("chaves_disponiveis", 0),
        "groq_keys_total": resumo_byok.get("total_chaves", 0),
    }


@app.get("/status")
def obter_status_geral() -> dict[str, Any]:
    """Retorna configurações ativas, permissões do macOS, estatísticas e diagnóstico."""
    configuracoes = obter_configuracoes()
    resposta = configuracoes.para_dicionario_api().copy()
    resposta.update(
        {
            "permissions": {
                "accessibility_trusted": acessibilidade_ativa(),
                "microphone_status": obter_status_microfone_macos(),
                "input_monitoring_trusted": monitoramento_entrada_ativo(),
            },
            "autostart_installed": autoinicio_esta_instalado(),
            "frontmost_app": obter_aplicativo_ativo(),
            "stats": gerenciador_historico.obter_estatisticas(),
            "daemon_state": servico_voz.obter_estado_tempo_real(),
            "startup_diagnostics": protocolo_inicializacao.obter_ultimo_relatorio(),
            "providers_status": transcritor.obter_status_provedores(),
            "groq_byok": roteador_chaves_groq.obter_resumo(),
        }
    )
    return resposta


@app.get("/chaves-groq")
def listar_chaves_groq_rota() -> dict[str, Any]:
    """Lista todas as chaves Groq mascaradas, estado de molho e resumo do roteamento BYOK."""
    return roteador_chaves_groq.obter_resumo()


@app.post("/chaves-groq")
async def adicionar_chave_groq_rota(dados: RequisicaoAdicionarChaveGroq) -> dict[str, Any]:
    """Adiciona uma nova chave Groq ao cofre local (permissão 0600) com mascaramento na resposta."""
    try:
        chave_criada = roteador_chaves_groq.adicionar_chave(
            chave_api=dados.chave_api,
            apelido=dados.apelido,
            ativa=dados.ativa,
        )
    except ValueError as erro:
        raise HTTPException(status_code=400, detail=str(erro)) from erro

    # Limpa apenas o cooldown em memória do transcritor sem apagar o molho de outras chaves
    transcritor.limpar_cooldown("groq", limpar_molho_byok=False)
    resultado_teste = None
    if dados.testar_antes and chave_criada.get("id_chave"):
        resultado_teste = await roteador_chaves_groq.testar_chave_api(chave_criada["id_chave"])

    return {
        "ok": True,
        "chave": chave_criada,
        "teste": resultado_teste,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.post("/chaves-groq/importar-lote")
def importar_lote_chaves_groq_rota(dados: RequisicaoImportarLoteGroq) -> dict[str, Any]:
    """Importa várias chaves Groq de uma vez (uma por linha ou `Apelido=gsk_...`)."""
    resultado = roteador_chaves_groq.importar_chaves_em_lote(dados.conteudo)
    if resultado.get("adicionadas", 0) > 0:
        transcritor.limpar_cooldown("groq", limpar_molho_byok=False)
    return {
        "ok": True,
        **resultado,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.patch("/chaves-groq/{id_chave}")
def atualizar_chave_groq_rota(
    id_chave: str, dados: RequisicaoAtualizarChaveGroq
) -> dict[str, Any]:
    """Atualiza apelido, ativação ou prioridade de uma chave Groq cadastrada."""
    id_limpo = _validar_identificador_seguro(id_chave)
    atualizada = roteador_chaves_groq.atualizar_chave(
        id_chave=id_limpo,
        apelido=dados.apelido,
        ativa=dados.ativa,
        prioridade=dados.prioridade,
    )
    if atualizada is None:
        raise HTTPException(status_code=404, detail="Chave Groq não encontrada")
    if dados.ativa:
        transcritor.limpar_cooldown("groq", limpar_molho_byok=False)
    return {
        "ok": True,
        "chave": atualizada,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.post("/chaves-groq/reordenar")
def reordenar_chaves_groq_rota(dados: RequisicaoReordenarChavesGroq) -> dict[str, Any]:
    """Reordena a prioridade das chaves Groq para o roteamento BYOK."""
    ordem_validada = [_validar_identificador_seguro(cid) for cid in dados.ordem_ids]
    roteador_chaves_groq.reordenar_chaves(ordem_validada)
    return {
        "ok": True,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.delete("/chaves-groq/{id_chave}")
def remover_chave_groq_rota(id_chave: str) -> dict[str, Any]:
    """Remove uma chave salva no cofre local (chaves de ambiente devem ser pausadas)."""
    id_limpo = _validar_identificador_seguro(id_chave)
    removida, mensagem = roteador_chaves_groq.remover_chave(id_limpo)
    if not removida:
        codigo = 400 if "ambiente" in mensagem.lower() else 404
        raise HTTPException(status_code=codigo, detail=mensagem)
    return {
        "ok": True,
        "detalhe": mensagem,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.post("/chaves-groq/{id_chave}/testar")
async def testar_chave_groq_rota(id_chave: str) -> dict[str, Any]:
    """Testa conectividade e validade de uma chave Groq específica sem consumir tokens."""
    id_limpo = _validar_identificador_seguro(id_chave)
    resultado = await roteador_chaves_groq.testar_chave_api(id_limpo)
    return {
        **resultado,
        "resumo": roteador_chaves_groq.obter_resumo(),
    }


@app.post("/chaves-groq/liberar-molho")
async def liberar_molho_chaves_groq_rota(requisicao: Request) -> dict[str, Any]:
    """Libera manualmente uma chave específica (`id_chave`) ou todas as chaves do molho."""
    try:
        corpo = await requisicao.json()
    except Exception:
        corpo = {}
    id_alvo = (corpo or {}).get("id_chave")
    if id_alvo:
        id_alvo = _validar_identificador_seguro(str(id_alvo))
    liberadas = roteador_chaves_groq.liberar_molho(id_alvo)
    transcritor.limpar_cooldown("groq", limpar_molho_byok=False)
    return {
        "ok": True,
        "liberadas": liberadas,
        "resumo": roteador_chaves_groq.obter_resumo(),
        "providers_status": transcritor.obter_status_provedores(),
    }


@app.post("/manutencao/limpar-audios-antigos")
def limpar_audios_antigos_rota(dados: RequisicaoLimpezaAudios) -> dict[str, Any]:
    """Remove arquivos de áudio antigos já enviados preservando qualquer gravação pendente ou com erro."""
    resultado = gerenciador_historico.limpar_audios_antigos(dias=dados.dias)
    return {"ok": True, **resultado}


@app.post("/provedores/resetar-cooldown")
def limpar_pausa_provedores() -> dict[str, Any]:
    """Limpa manualmente qualquer pausa de cota ativa (ex.: após renovação de limite Groq)."""
    transcritor.limpar_cooldown(None, limpar_molho_byok=True)
    return {
        "ok": True,
        "providers_status": transcritor.obter_status_provedores(),
    }


@app.post("/provedores/testar-local")
def testar_motor_stt_local() -> dict[str, Any]:
    """Executa verificação rápida da camada local (Apple Speech offline e whisper.cpp)."""
    etapa = protocolo_inicializacao._verificar_contingencia_stt_local()
    return {
        "ok": bool(etapa.get("ok", False)),
        "detalhe": etapa.get("detalhe", ""),
        "etapa": etapa,
        "providers_status": transcritor.obter_status_provedores(),
    }


@app.get("/diagnostico")
def obter_diagnostico() -> dict[str, Any]:
    """Retorna o último relatório do protocolo de inicialização ou executa se ausente."""
    relatorio = protocolo_inicializacao.obter_ultimo_relatorio()
    if relatorio is None:
        relatorio = protocolo_inicializacao.executar_autoteste(
            servico_voz_ref=servico_voz
        )
    return relatorio


@app.post("/diagnostico/executar")
def executar_diagnostico_agora() -> dict[str, Any]:
    """Executa nova rodada completa do autoteste de 10 etapas com auto-reparo."""
    return protocolo_inicializacao.executar_autoteste_com_auto_reparo(
        servico_voz_ref=servico_voz,
        recarregar_audio=True,
        executar_teste_gravacao=True,
    )


@app.get("/eventos")
async def transmitir_eventos_tempo_real(requisicao: Request) -> StreamingResponse:
    """Transmite via Server-Sent Events (SSE) o estado em tempo real do serviço de voz."""

    async def gerador_eventos():
        try:
            while True:
                if await requisicao.is_disconnected():
                    break
                estado = servico_voz.obter_estado_tempo_real()
                carga_json = json.dumps(estado, ensure_ascii=False)
                yield f"data: {carga_json}\n\n"
                em_atividade = bool(
                    estado.get("esta_gravando")
                    or estado.get("esta_processando")
                    or estado.get("estado") in ("listening", "processing")
                )
                await asyncio.sleep(0.12 if em_atividade else 1.0)
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        gerador_eventos(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/history")
def listar_historico(
    requisicao: Request,
    limite: int = Query(default=50, ge=1, le=200, alias="limit"),
    deslocamento: int = Query(default=0, ge=0, alias="offset"),
    status: Optional[str] = Query(default=None),
    busca: Optional[str] = Query(default=None, alias="query"),
) -> dict[str, Any]:
    """Lista os registros de histórico paginados junto às estatísticas globais."""
    parametros_url = requisicao.query_params
    if "limite" in parametros_url and "limit" not in parametros_url:
        try:
            limite = max(1, min(200, int(parametros_url["limite"])))
        except ValueError:
            pass
    if "deslocamento" in parametros_url and "offset" not in parametros_url:
        try:
            deslocamento = max(0, int(parametros_url["deslocamento"]))
        except ValueError:
            pass
    if "busca" in parametros_url and "query" not in parametros_url:
        busca = parametros_url["busca"]

    registros = gerenciador_historico.listar_registros(
        limite=limite,
        deslocamento=deslocamento,
        status=status,
        busca=busca,
    )
    estatisticas = gerenciador_historico.obter_estatisticas()
    return {
        "entries": registros,
        "stats": estatisticas,
        "count": len(registros),
    }


@app.get("/history/{id_registro}")
def obter_item_historico(id_registro: str) -> dict[str, Any]:
    """Retorna os detalhes completos de um registro específico do histórico."""
    id_limpo = _validar_identificador_seguro(id_registro)
    registro = gerenciador_historico.obter_registro(id_limpo)
    if not registro:
        raise HTTPException(status_code=404, detail="Registro não encontrado")
    return registro


@app.delete("/history/{id_registro}")
def remover_item_historico(id_registro: str) -> dict[str, Any]:
    """Remove o registro do banco SQLite e apaga o respectivo áudio salvo em disco."""
    id_limpo = _validar_identificador_seguro(id_registro)
    removido = gerenciador_historico.excluir_registro(
        id_limpo,
        remover_audio=True,
    )
    if not removido:
        raise HTTPException(status_code=404, detail="Registro não encontrado")
    return {"ok": True, "id": id_limpo, "entry_id": id_limpo}


@app.post("/transcribe")
async def transcrever_audio_rota(dados: RequisicaoTranscricao) -> dict[str, Any]:
    """Recebe áudio em base64, salva em DIRETORIO_AUDIOS e executa transcrição + reescrita."""
    conteudo_base64 = (dados.dados_base64 or "").strip()
    if len(conteudo_base64) > _TAMANHO_MAXIMO_BASE64_BYTES:
        raise HTTPException(status_code=413, detail="Payload de áudio excede o limite permitido.")
    if "," in conteudo_base64 and conteudo_base64.lower().startswith("data:"):
        conteudo_base64 = conteudo_base64.split(",", 1)[1]

    try:
        dados_binarios_audio = base64.b64decode(conteudo_base64)
    except Exception as erro:
        raise HTTPException(status_code=400, detail=f"Base64 inválido: {erro}") from erro

    if not dados_binarios_audio:
        raise HTTPException(status_code=400, detail="Conteúdo de áudio vazio")

    diretorio_destino = Path(config.DIRETORIO_AUDIOS)
    diretorio_destino.mkdir(parents=True, exist_ok=True)

    id_registro = str(uuid.uuid4())
    extensao = _extensao_por_tipo_mime(dados.tipo_mime)
    caminho_audio = diretorio_destino / f"{id_registro}{extensao}"
    caminho_audio.write_bytes(dados_binarios_audio)

    configuracoes = obter_configuracoes()
    idioma = dados.idioma or configuracoes.idioma
    tom = dados.tom or configuracoes.tom
    deve_traduzir = (
        configuracoes.traduzir_para_ingles
        if dados.traduzir_para_ingles is None
        else dados.traduzir_para_ingles
    )

    gerenciador_historico.criar_registro_pendente(
        caminho_audio=str(caminho_audio),
        id_registro=id_registro,
        aplicativo_ativo="Painel Web",
        modo="api",
        idioma=idioma,
        provedor=configuracoes.provedor,
        tom=tom,
    )

    resultado_transcricao = await transcritor.transcrever(caminho_audio, idioma=idioma)
    tempo_ms = int(resultado_transcricao.get("took_ms", 0) or 0)

    if not resultado_transcricao.get("ok"):
        mensagem_erro = redigir_segredos(
            resultado_transcricao.get("error") or "Falha na transcrição"
        )
        gerenciador_historico.marcar_erro(
            id_registro,
            tempo_ms,
            mensagem_erro,
            provedor=resultado_transcricao.get("provider"),
            caminho_audio=str(caminho_audio),
        )
        return {
            "ok": False,
            "entry_id": id_registro,
            "text_raw": "",
            "text_final": "",
            "provider": resultado_transcricao.get("provider", "none"),
            "took_ms": tempo_ms,
            "error": mensagem_erro,
        }

    texto_bruto = (resultado_transcricao.get("text") or "").strip()
    if not texto_bruto:
        gerenciador_historico.marcar_vazio(
            id_registro,
            tempo_ms,
            caminho_audio=str(caminho_audio),
        )
        return {
            "ok": True,
            "entry_id": id_registro,
            "text_raw": "",
            "text_final": "",
            "tone": tom,
            "translated": False,
            "provider": resultado_transcricao.get("provider"),
            "took_ms": tempo_ms,
            "error": None,
        }

    resultado_reescrita = await reescritor.reescrever(
        texto_bruto=texto_bruto,
        tom=tom,
        correcao_gramatical=configuracoes.correcao_gramatical,
        traduzir_para_ingles=deve_traduzir,
    )
    texto_final = (resultado_reescrita.get("text") or texto_bruto).strip()

    gerenciador_historico.marcar_enviado(
        id_registro=id_registro,
        duracao_ms=tempo_ms,
        texto_bruto=texto_bruto,
        texto_final=texto_final,
        tom=tom,
        gramatica_corrigida=bool(resultado_reescrita.get("grammar_fixed", False)),
        provedor=resultado_transcricao.get("provider"),
        caminho_audio=str(caminho_audio),
    )

    return {
        "ok": True,
        "entry_id": id_registro,
        "text_raw": texto_bruto,
        "text_final": texto_final,
        "tone": tom,
        "translated": bool(resultado_reescrita.get("translated", False)),
        "provider": resultado_transcricao.get("provider"),
        "took_ms": tempo_ms,
        "error": None,
    }


@app.post("/rewrite")
async def reescrever_texto_rota(dados: RequisicaoReescrita) -> dict[str, Any]:
    """Executa reescrita isolada de um texto bruto informado."""
    return await reescritor.reescrever(
        texto_bruto=dados.texto,
        tom=dados.tom,
        correcao_gramatical=dados.correcao_gramatical,
        traduzir_para_ingles=dados.traduzir_para_ingles,
    )


@app.post("/retry/{id_registro}")
async def repetir_transcricao_rota(id_registro: str) -> dict[str, Any]:
    """Reprocessa a transcrição de um registro existente usando o arquivo de áudio salvo."""
    id_limpo = _validar_identificador_seguro(id_registro)
    registro = gerenciador_historico.obter_registro(id_limpo)
    if not registro:
        raise HTTPException(status_code=404, detail="Registro não encontrado")

    caminho_seguro = validar_caminho_audio_seguro(registro.get("audio_path"))
    fatias_seguras: list[str] = []
    if registro.get("chunk_files_json"):
        try:
            brutas = json.loads(registro["chunk_files_json"])
            if isinstance(brutas, list):
                for item in brutas:
                    validado = validar_caminho_audio_seguro(str(item))
                    if validado is not None:
                        fatias_seguras.append(str(validado))
        except Exception:
            fatias_seguras = []

    if not fatias_seguras and (caminho_seguro is None or caminho_seguro.stat().st_size == 0):
        raise HTTPException(
            status_code=400,
            detail="Arquivo de áudio original não encontrado em disco para reprocessamento",
        )

    registro_seguro = dict(registro)
    if caminho_seguro is not None:
        registro_seguro["audio_path"] = str(caminho_seguro)
    if fatias_seguras:
        registro_seguro["chunk_files_json"] = json.dumps(fatias_seguras)

    configuracoes = obter_configuracoes()
    idioma = registro.get("language") or configuracoes.idioma
    tom = registro.get("tone") or configuracoes.tom

    resultado_transcricao = await transcritor.transcrever_registro(registro_seguro, idioma=idioma)
    tempo_ms = int(resultado_transcricao.get("took_ms", 0) or 0)
    if not resultado_transcricao.get("ok"):
        mensagem_erro = redigir_segredos(
            resultado_transcricao.get("error") or "Falha ao reprocessar transcrição"
        )
        gerenciador_historico.marcar_erro(
            id_limpo,
            tempo_ms,
            mensagem_erro,
            provedor=resultado_transcricao.get("provider"),
        )
        return {"ok": False, "error": mensagem_erro}

    texto_bruto = (resultado_transcricao.get("text") or "").strip()
    resultado_reescrita = await reescritor.reescrever(
        texto_bruto=texto_bruto,
        tom=tom,
        correcao_gramatical=configuracoes.correcao_gramatical,
        traduzir_para_ingles=configuracoes.traduzir_para_ingles,
    )
    texto_final = (resultado_reescrita.get("text") or texto_bruto).strip()

    gerenciador_historico.marcar_enviado(
        id_registro=id_limpo,
        duracao_ms=tempo_ms,
        texto_bruto=texto_bruto,
        texto_final=texto_final,
        tom=tom,
        gramatica_corrigida=bool(resultado_reescrita.get("grammar_fixed", False)),
        provedor=resultado_transcricao.get("provider"),
        caminho_audio=str(caminho_seguro) if caminho_seguro is not None else registro.get("audio_path"),
    )

    return {
        "ok": True,
        "entry_id": id_limpo,
        "text_raw": texto_bruto,
        "text_final": texto_final,
        "provider": resultado_transcricao.get("provider"),
    }


@app.post("/settings")
def atualizar_configuracoes_rota(dados: AtualizacaoConfiguracoes) -> dict[str, Any]:
    """Atualiza as preferências persistentes e sincroniza o agente de login se solicitado."""
    atualizacoes = {
        chave: valor
        for chave, valor in dados.model_dump(exclude_unset=True).items()
        if valor is not None
    }
    # Proteção de segurança: nunca expor a API local fora de loopback via /settings
    if "endereco_host" in atualizacoes:
        host_norm = str(atualizacoes["endereco_host"]).strip().lower()
        if host_norm not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(
                status_code=400,
                detail="Por segurança, o servidor local aceita apenas endereços loopback (127.0.0.1 ou localhost).",
            )

    atualizado = atualizar_configuracoes(atualizacoes)

    if dados.iniciar_no_login is not None:
        if dados.iniciar_no_login:
            instalar_autoinicio()
        else:
            desinstalar_autoinicio()

    if dados.modo_roteamento_groq is not None:
        transcritor.limpar_cooldown("groq", limpar_molho_byok=False)

    if (
        dados.estilo_overlay is not None
        or dados.estilo_toast is not None
        or dados.exibir_toasts_nativos is not None
        or dados.formato_notificacao_recuperacao is not None
        or dados.modo_bolha_recuperacao is not None
    ):
        try:
            from floating_overlay import overlay_flutuante

            if dados.estilo_overlay is not None:
                overlay_flutuante.definir_estilo_overlay(atualizado.estilo_overlay)
            if dados.estilo_toast is not None:
                overlay_flutuante.definir_estilo_toast(atualizado.estilo_toast)
            if dados.exibir_toasts_nativos is False:
                overlay_flutuante.ocultar_toast(None)
            if atualizado.formato_notificacao_recuperacao in ("toast", "desativada") or atualizado.modo_bolha_recuperacao == "desativada":
                overlay_flutuante.ocultar_bolha_recuperacao(estourar=False)
        except Exception:
            pass

    return atualizado.para_dicionario_api()


@app.post("/visual/testar-overlay")
async def testar_estilo_overlay_rota(requisicao: Request) -> dict[str, Any]:
    """Exibe uma demonstração rápida do estilo de onda selecionado na tela do macOS."""
    try:
        corpo = await requisicao.json()
    except Exception:
        corpo = {}
    estilo = str((corpo or {}).get("overlay_style") or obter_configuracoes().estilo_overlay)
    atualizar_configuracoes({"overlay_style": estilo})

    def _demonstrar() -> None:
        try:
            from floating_overlay import overlay_flutuante
            from recorder import gravador

            overlay_flutuante.definir_estilo_overlay(estilo)
            if servico_voz.esta_gravando:
                return
            overlay_flutuante.definir_modo("listening")
            passos = 24
            for passo in range(passos):
                if servico_voz.esta_gravando:
                    break
                import math

                fase = passo * 0.45
                nivel = 0.35 + 0.55 * (0.5 + 0.5 * math.sin(fase))
                bandas = [
                    max(0.05, min(1.0, nivel * (0.55 + 0.45 * math.sin(fase * 1.1 - i * 0.4))))
                    for i in range(13)
                ]
                gravador.nivel_atual = nivel
                gravador.bandas_voz = bandas
                time.sleep(0.08)
            if not servico_voz.esta_gravando:
                gravador.nivel_atual = 0.0
                gravador.bandas_voz = [0.0] * 13
                overlay_flutuante.ocultar()
        except Exception:
            pass

    threading.Thread(target=_demonstrar, name="DemoOverlayThread", daemon=True).start()
    return {"ok": True, "overlay_style": estilo}


@app.post("/visual/testar-toasts")
async def testar_estilo_toasts_rota(requisicao: Request) -> dict[str, Any]:
    """Dispara 5 toasts empilhados em prédio demonstrando a barra semáforo Verde→Amarelo→Vermelho."""
    try:
        corpo = await requisicao.json()
    except Exception:
        corpo = {}
    estilo = str((corpo or {}).get("toast_style") or obter_configuracoes().estilo_toast)
    atualizar_configuracoes({"toast_style": estilo})

    def _demonstrar_toasts() -> None:
        try:
            from floating_overlay import overlay_flutuante

            overlay_flutuante.definir_estilo_toast(estilo)
            partes = [
                ("Parte 1/5 · Groq Principal", "Início do processamento", 0.18, "demo_p1"),
                ("Parte 2/5 · Groq Principal", "Progresso intermediário", 0.52, "demo_p2"),
                ("Parte 3/5 · Groq Reserva 1", "Quase concluindo...", 0.84, "demo_p3"),
                ("Parte 4/5 · Groq Reserva 1", "Empilhamento em prédio", 0.35, "demo_p4"),
            ]
            for titulo_p, sub_p, prog_p, grp_p in partes:
                overlay_flutuante.exibir_toast(
                    titulo_p,
                    sub_p,
                    tipo="transcrevendo",
                    duracao_segundos=4.2,
                    chave_grupo=grp_p,
                    progresso=prog_p,
                )
                time.sleep(0.32)

            overlay_flutuante.exibir_toast(
                "Clique para copiar (Cmd+V)",
                "Recuperação com barra 0→100% (volta à gaveta)",
                tipo="recuperacao",
                duracao_segundos=6.0,
                chave_grupo="demo_recuperacao",
                progresso_automatico_tempo=True,
                ao_clicar=lambda: None,
            )
        except Exception:
            pass

    threading.Thread(target=_demonstrar_toasts, name="DemoToastsThread", daemon=True).start()
    return {"ok": True, "toast_style": estilo}


@app.get("/logs")
def obter_logs_aplicacao(
    limit: int = Query(200, ge=10, le=1000),
    level: Optional[str] = Query(None, max_length=20),
    module: Optional[str] = Query(None, max_length=64),
    query: Optional[str] = Query(None, max_length=120),
) -> dict[str, Any]:
    """Retorna as linhas mais recentes do log estruturado `aplicativo.log` com redação garantida."""
    return ler_ultimas_linhas_log(
        limite=limit,
        nivel=level,
        modulo=module,
        busca=query,
    )


@app.post("/logs/limpar")
def limpar_logs_aplicacao() -> dict[str, Any]:
    """Trunca com segurança o arquivo de log preservando permissão restrita 0600."""
    ok = limpar_arquivo_log()
    return {"ok": bool(ok)}


@app.get("/audio/{id_registro}")
def servir_arquivo_audio(id_registro: str) -> FileResponse:
    """Serve o arquivo de áudio validando o identificador e confinamento ao diretório de áudios."""
    id_limpo = _validar_identificador_seguro(id_registro)
    registro = gerenciador_historico.obter_registro(id_limpo)
    if not registro:
        raise HTTPException(
            status_code=404,
            detail="Registro não encontrado no histórico",
        )

    caminho_str = registro.get("audio_path")
    if not caminho_str:
        raise HTTPException(status_code=404, detail="Caminho de áudio não registrado")

    caminho_bruto = Path(caminho_str)
    if caminho_bruto.is_symlink():
        raise HTTPException(
            status_code=403,
            detail="Acesso negado a links simbólicos no diretório de áudios.",
        )

    caminho_audio = caminho_bruto.resolve()
    diretorio_audios_seguro = Path(config.DIRETORIO_AUDIOS).resolve()
    try:
        if caminho_audio == diretorio_audios_seguro:
            raise ValueError("Diretório raiz não permitido")
        caminho_audio.relative_to(diretorio_audios_seguro)
    except ValueError as erro:
        raise HTTPException(
            status_code=403,
            detail="Acesso negado fora do diretório de áudios da aplicação.",
        ) from erro
    if not caminho_audio.exists() or not caminho_audio.is_file() or caminho_audio.stat().st_size == 0:
        raise HTTPException(
            status_code=404,
            detail="Arquivo de áudio não encontrado no disco",
        )

    tipo_mime = _tipo_mime_por_arquivo(caminho_audio)
    extensao = caminho_audio.suffix.lower() or ".wav"
    return FileResponse(
        str(caminho_audio),
        media_type=tipo_mime,
        filename=f"{id_limpo}{extensao}",
    )


# Monta os arquivos estáticos do painel web na raiz
DIRETORIO_FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
DIRETORIO_FRONTEND.mkdir(parents=True, exist_ok=True)
app.mount(
    "/",
    StaticFiles(directory=str(DIRETORIO_FRONTEND), html=True),
    name="frontend",
)


def encerrar_porta_zumbi(porta: int) -> None:
    """Encerra apenas listeners TCP antigos presos exatamente na porta HTTP local."""
    porta_int = int(porta)
    if not (1024 <= porta_int <= 65535):
        return
    try:
        resultado = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{porta_int}", "-sTCP:LISTEN", "-t"],
            capture_output=True,
            text=True,
            check=False,
        )
        identificadores_processo = resultado.stdout.strip().split()
        meu_id_processo = str(os.getpid())
        for id_processo_texto in identificadores_processo:
            if id_processo_texto and id_processo_texto != meu_id_processo:
                try:
                    os.kill(int(id_processo_texto), signal.SIGTERM)
                except Exception:
                    pass
    except Exception:
        pass


def iniciar_servidor() -> None:
    """Inicia o servidor HTTP Uvicorn sempre em loopback na porta configurada."""
    configuracoes = obter_configuracoes()
    host_seguro = (
        configuracoes.endereco_host
        if str(configuracoes.endereco_host or "").strip().lower() in ("127.0.0.1", "localhost", "::1")
        else "127.0.0.1"
    )
    porta_segura = int(configuracoes.porta) if 1024 <= int(configuracoes.porta or 0) <= 65535 else 8100
    encerrar_porta_zumbi(porta_segura)
    uvicorn.run(
        app,
        host=host_seguro,
        port=porta_segura,
        log_level="warning",
    )


def iniciar_aplicativo() -> None:
    """Inicia serviços, servidor HTTP em segundo plano e aplicativo nativo na barra de menus."""
    configuracoes = obter_configuracoes()
    encerrar_porta_zumbi(configuracoes.porta)

    inicializar_servicos()

    tarefa_servidor = threading.Thread(target=iniciar_servidor, daemon=True)
    tarefa_servidor.start()
    time.sleep(0.3)

    from status_icon import criar_app_bandeja

    app_bandeja = criar_app_bandeja(servico_ref=servico_voz)
    servico_voz.registrar_observador_status(app_bandeja.atualizar_status)
    app_bandeja.run()


if __name__ == "__main__":
    if "--headless" in sys.argv or "--server-only" in sys.argv:
        iniciar_servidor()
    else:
        iniciar_aplicativo()
