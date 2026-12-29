"""
Aplicativo nativo da barra de menus do macOS (rumps + PyObjC AppHelper).

Gerencia o ícone animado de status com total segurança de threads (Main Thread),
acionamento manual, seleção dos 3 modos de acionamento, tons de voz, recuperação
de áudios pendentes e execução sob demanda do protocolo de autoteste.
"""

import asyncio
import datetime
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Optional

import AppKit
import pyperclip
import rumps
from PyObjCTools import AppHelper

from animacoes_insercao import (
    CATALOGO_ANIMACOES_INSERCAO,
    motor_animacoes_insercao,
)
from autostart import (
    autoinicio_esta_instalado,
    desinstalar_autoinicio,
    disparar_reinicio_servico,
    instalar_autoinicio,
    obter_executavel_app,
)
from central_notificacoes import central_notificacoes
from config import (
    DIRETORIO_BASE_APP,
    atualizar_configuracoes,
    obter_configuracoes,
    registrar_observador_configuracoes,
)
from daemon import calcular_duracao_recuperacao_segundos
from floating_overlay import overlay_flutuante
from history import gerenciador_historico
from input_hunter import obter_coordenada_cursor_ou_campo_focado
from inserter import inseridor
from protocolo_inicializacao import protocolo_inicializacao
from registrador_logs import obter_caminho_arquivo_log, registrar_evento
from roteador_chaves_groq import roteador_chaves_groq
from transcriber import transcritor

ICONES_STATUS = {
    "idle": "🟢",
    "listening": "🔴 REC",
    "processing": "🟡 REC ...",
    "no_focus": "⚠️ Sem Foco",
    "error": "⚠️ Erro",
}

ROTULOS_STATUS_PADRAO = {
    "idle": "Pronto (Ocioso)",
    "listening": "Ouvindo sua voz...",
    "processing": "Transcrevendo e ajustando tom...",
    "no_focus": "Nenhum campo editável em foco",
    "error": "Falha no processamento",
}

TONS_VOZ = [
    ("verbatim", "Verbatim (Sem filtro)"),
    ("colloquial", "Coloquial"),
    ("semiformal", "Semiformal"),
    ("formal", "Formal"),
]

MODOS_ACIONAMENTO = [
    ("hibrido", "Híbrido (Segurar ou Toque Rápido)"),
    ("segurar", "Segurar para Falar (Push-and-Hold)"),
    ("alternar", "Toque para Alternar (Liga/Desliga)"),
]

MODOS_BOLHA_RECUPERACAO = [
    ("sempre", "Sempre exibir após falar (30s / 60s ≥5min)"),
    ("somente_falha", "Somente se falhar foco/inserção"),
    ("desativada", "Desativada"),
]

TAMANHOS_FATIA_RAPIDOS = [
    (30, "30 segundos"),
    (60, "1 minuto (Padrão)"),
    (120, "2 minutos"),
    (180, "3 minutos"),
    (300, "5 minutos"),
    (0, "Desligado (Áudio único)"),
]

ACOES_CLIQUE_BOLHA = [
    ("copiar", "Ao clicar: Copiar texto (Cmd+V)"),
    ("colar_com_atraso", "Ao clicar: Aguardar 2s e colar no cursor"),
]

ESTILOS_OVERLAY = [
    ("ondas_fluida", "Ondas Separadas (Grave / Médio / Agudo)"),
    ("barras_wave", "Barras em Wave Fluido"),
    ("sanfona_fft", "Sanfona Lateral FFT (25 barras)"),
    ("gemini_barras", "Gemini Minimal (13 barras)"),
    ("capsula_superwhisper", "Cápsula Clássica (LED + Barras)"),
]

ESTILOS_TOAST = [
    ("escadinha_gaveta", "Escadinha em Gaveta (Empilhados)"),
    ("compacto_minimal", "Pílulas Compactas Empilhadas"),
    ("unico_classico", "Toast Único (Substitui anterior)"),
]

FORMATOS_RECUPERACAO = [
    ("toast", "Somente Toast com Barra % (Padrão)"),
    ("bolha", "Bolha Circular Clássica"),
    ("ambos", "Toast + Bolha Juntos"),
    ("desativada", "Desativada"),
]

MODOS_ROTEAMENTO_GROQ = [
    ("roteamento_byok", "Roteamento Automático (BYOK Multi-Chaves)"),
    ("unica", "Conta Única (Somente Chave Principal)"),
]

MODOS_TOASTS_FATIAS = [
    ("individual", "1 Toast por Parte (Prédio)"),
    ("agrupado", "1 Toast Atualizado (Agrupado)"),
]

TEMAS_PROGRESSO_TOAST = [
    ("semaforo", "Barra % Semáforo (Verde → Amarelo → Vermelho)"),
    ("neutro", "Barra % Neutra (Branco Translúcido)"),
]


def _despachar_para_thread_principal(operacao) -> None:
    """Garante que mutações de itens Cocoa/rumps ocorram exclusivamente na Main Thread."""
    if AppKit.NSThread.isMainThread():
        operacao()
    else:
        AppHelper.callAfter(operacao)


def _notificar_usuario(titulo: str, subtitulo: str, mensagem: str) -> None:
    """Exibe notificação nativa do macOS de forma segura e tolerante a ambientes sem bundle."""
    def _enviar() -> None:
        try:
            rumps.notification(titulo, subtitulo, mensagem)
        except Exception as erro:
            print(f"[BANDEJA] Aviso ao exibir notificação ({subtitulo}): {erro}")

    _despachar_para_thread_principal(_enviar)


class AplicativoBandejaVoz(rumps.App):
    """Aplicativo de barra de menus do Voice Transcription com despacho thread-safe."""

    def __init__(self, servico_ref=None):
        super().__init__(
            "VoiceTranscription",
            title=ICONES_STATUS["idle"],
            quit_button=None,
        )
        self.servico_ref = servico_ref
        self._status_atual = "idle"
        self._ultimo_titulo_enviado = ICONES_STATUS["idle"]
        self._evento_parar_animacao = threading.Event()
        self._thread_animacao: Optional[threading.Thread] = None

        configuracoes = obter_configuracoes()

        # 1. Item informativo de status e sininho de alertas
        self.item_status = rumps.MenuItem("Status: Pronto (Ocioso)")
        self.menu.add(self.item_status)
        nao_lidas_ini = central_notificacoes.contar_nao_lidas()
        self.item_alertas_sino = rumps.MenuItem(
            f"🔔 Alertas ({nao_lidas_ini})" if nao_lidas_ini > 0 else "🔔 Alertas (0)",
            callback=self.ao_abrir_central_notificacoes,
        )
        self.menu.add(self.item_alertas_sino)
        self.menu.add(rumps.separator)

        # 2. Ação rápida de gravação manual e cópia imediata
        self.item_gravar = rumps.MenuItem(
            "Gravar Agora (Clique)",
            callback=self.ao_clicar_gravar,
        )
        self.menu.add(self.item_gravar)
        self.item_copiar_ultimo = rumps.MenuItem(
            "📋 Copiar Última Transcrição (Cmd+V)",
            callback=self.ao_copiar_ultima_transcricao,
        )
        self.menu.add(self.item_copiar_ultimo)
        self.menu.add(rumps.separator)

        # 3. Submenu Modo de Acionamento (3 opções exclusivas)
        self.menu_modo_acionamento = rumps.MenuItem("Modo de Acionamento")
        self._itens_modo_acionamento: dict[str, rumps.MenuItem] = {}
        modo_ativo = configuracoes.modo_acionamento or "hibrido"

        for chave_modo, rotulo_modo in MODOS_ACIONAMENTO:
            item_modo = rumps.MenuItem(
                rotulo_modo,
                callback=self._criar_retorno_modo_acionamento(chave_modo),
            )
            item_modo.state = 1 if chave_modo == modo_ativo else 0
            self._itens_modo_acionamento[chave_modo] = item_modo
            self.menu_modo_acionamento.add(item_modo)

        self.menu.add(self.menu_modo_acionamento)

        # 4. Submenu Tom de Voz (Estilo)
        self.menu_tons = rumps.MenuItem("Tom de Voz (Estilo)")
        self._itens_tons: dict[str, rumps.MenuItem] = {}
        tom_ativo = configuracoes.tom or "verbatim"

        for chave_tom, rotulo_tom in TONS_VOZ:
            item_tom = rumps.MenuItem(
                rotulo_tom,
                callback=self._criar_retorno_tom(chave_tom),
            )
            item_tom.state = 1 if chave_tom == tom_ativo else 0
            self._itens_tons[chave_tom] = item_tom
            self.menu_tons.add(item_tom)

        self.menu.add(self.menu_tons)

        # 5. Tradutor Instantâneo PT -> EN
        self.item_traduzir = rumps.MenuItem(
            "🌐 Traduzir para Inglês (PT ➔ EN)",
            callback=self.ao_alternar_traducao,
        )
        self.item_traduzir.state = 1 if configuracoes.traduzir_para_ingles else 0
        self.menu.add(self.item_traduzir)

        # 5.1 Acesso rápido: Roteamento Groq (BYOK)
        self.menu_roteamento_groq = rumps.MenuItem("🔑 Roteamento Groq (BYOK)")
        self._itens_modo_roteamento_groq: dict[str, rumps.MenuItem] = {}
        modo_rot_ativo = getattr(configuracoes, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
        for chave_rot, rotulo_rot in MODOS_ROTEAMENTO_GROQ:
            item_rot = rumps.MenuItem(
                rotulo_rot,
                callback=self._criar_retorno_modo_roteamento_groq(chave_rot),
            )
            item_rot.state = 1 if chave_rot == modo_rot_ativo else 0
            self._itens_modo_roteamento_groq[chave_rot] = item_rot
            self.menu_roteamento_groq.add(item_rot)

        self.menu_roteamento_groq.add(rumps.separator)
        self.item_resumo_chaves_groq = rumps.MenuItem("Chaves: verificando...")
        self.menu_roteamento_groq.add(self.item_resumo_chaves_groq)
        self.menu_roteamento_groq.add(
            rumps.MenuItem(
                "Liberar Todas do Molho Agora",
                callback=self.ao_liberar_molho_chaves_groq,
            )
        )
        self.menu_roteamento_groq.add(
            rumps.MenuItem(
                "Gerenciar Chaves no Painel Web...",
                callback=self.ao_abrir_painel_chaves_web,
            )
        )
        self.menu.add(self.menu_roteamento_groq)
        self._atualizar_resumo_chaves_menu()

        # 5.2 Acesso rápido: Streaming por Fatias em Tempo Real
        self.menu_streaming_fatias = rumps.MenuItem("⚡ Streaming por Fatias")
        self.item_streaming_transcricao = rumps.MenuItem(
            "Transcrever Fatias Enquanto Fala",
            callback=self.ao_alternar_transcricao_progressiva,
        )
        self.item_streaming_transcricao.state = (
            1 if getattr(configuracoes, "transcricao_progressiva_ativa", True) else 0
        )
        self.menu_streaming_fatias.add(self.item_streaming_transcricao)

        self.item_streaming_insercao = rumps.MenuItem(
            "Inserir Texto no Input a Cada Fatia",
            callback=self.ao_alternar_insercao_progressiva,
        )
        self.item_streaming_insercao.state = (
            1 if getattr(configuracoes, "insercao_progressiva_ativa", True) else 0
        )
        self.menu_streaming_fatias.add(self.item_streaming_insercao)

        self.item_corte_inteligente_pausa = rumps.MenuItem(
            "Corte Inteligente na Pausa (VAD)",
            callback=self.ao_alternar_corte_inteligente_pausa,
        )
        self.item_corte_inteligente_pausa.state = (
            1 if getattr(configuracoes, "corte_inteligente_pausa_ativo", True) else 0
        )
        self.menu_streaming_fatias.add(self.item_corte_inteligente_pausa)
        self.menu_streaming_fatias.add(rumps.separator)

        self._itens_tamanho_fatia: dict[int, rumps.MenuItem] = {}
        fatia_ativa_seg = (
            int(getattr(configuracoes, "duracao_fatia_segundos", 60) or 60)
            if bool(getattr(configuracoes, "backup_fatias_ativo", True))
            else 0
        )
        for seg_opcao, rotulo_seg in TAMANHOS_FATIA_RAPIDOS:
            item_seg = rumps.MenuItem(
                f"Fatia: {rotulo_seg}",
                callback=self._criar_retorno_tamanho_fatia(seg_opcao),
            )
            item_seg.state = 1 if seg_opcao == fatia_ativa_seg else 0
            self._itens_tamanho_fatia[seg_opcao] = item_seg
            self.menu_streaming_fatias.add(item_seg)

        self.menu.add(self.menu_streaming_fatias)

        # 6. Submenu de Recuperação de Áudios Pendentes e Notificação Pós-Fala
        self.menu_recuperacao = rumps.MenuItem("🔄 Recuperação (Não Enviados)")
        self.menu.add(self.menu_recuperacao)
        self._atualizar_menu_recuperacao()

        duracao_rec_menu = int(getattr(configuracoes, "duracao_bolha_recuperacao_segundos", 30) or 30)
        duracao_rec_longa = int(getattr(configuracoes, "duracao_bolha_recuperacao_longa_segundos", 60) or 60)
        self.menu_bolha_recuperacao = rumps.MenuItem(
            f"🫧 Recuperação Pós-Fala ({duracao_rec_menu}s / {duracao_rec_longa}s)"
        )
        self._itens_formato_recuperacao: dict[str, rumps.MenuItem] = {}
        self._itens_modo_bolha: dict[str, rumps.MenuItem] = {}
        self._itens_acao_bolha: dict[str, rumps.MenuItem] = {}
        formato_rec_ativo = getattr(configuracoes, "formato_notificacao_recuperacao", "toast") or "toast"
        modo_bolha_ativo = configuracoes.modo_bolha_recuperacao or "sempre"
        acao_bolha_ativa = configuracoes.acao_clique_bolha or "copiar"

        for chave_fmt, rotulo_fmt in FORMATOS_RECUPERACAO:
            item_fmt = rumps.MenuItem(
                rotulo_fmt,
                callback=self._criar_retorno_formato_recuperacao(chave_fmt),
            )
            item_fmt.state = 1 if chave_fmt == formato_rec_ativo else 0
            self._itens_formato_recuperacao[chave_fmt] = item_fmt
            self.menu_bolha_recuperacao.add(item_fmt)

        self.menu_bolha_recuperacao.add(rumps.separator)

        for chave_modo, rotulo_modo in MODOS_BOLHA_RECUPERACAO:
            item_bolha = rumps.MenuItem(
                rotulo_modo,
                callback=self._criar_retorno_modo_bolha(chave_modo),
            )
            item_bolha.state = 1 if chave_modo == modo_bolha_ativo else 0
            self._itens_modo_bolha[chave_modo] = item_bolha
            self.menu_bolha_recuperacao.add(item_bolha)

        self.menu_bolha_recuperacao.add(rumps.separator)

        for chave_acao, rotulo_acao in ACOES_CLIQUE_BOLHA:
            item_acao = rumps.MenuItem(
                rotulo_acao,
                callback=self._criar_retorno_acao_bolha(chave_acao),
            )
            item_acao.state = 1 if chave_acao == acao_bolha_ativa else 0
            self._itens_acao_bolha[chave_acao] = item_acao
            self.menu_bolha_recuperacao.add(item_acao)

        self.menu.add(self.menu_bolha_recuperacao)

        self.menu_estilo_overlay = rumps.MenuItem("🎨 Estilo das Ondas")
        self._itens_estilo_overlay: dict[str, rumps.MenuItem] = {}
        estilo_overlay_ativo = getattr(configuracoes, "estilo_overlay", "ondas_fluida") or "ondas_fluida"
        for chave_est, rotulo_est in ESTILOS_OVERLAY:
            item_est = rumps.MenuItem(
                rotulo_est,
                callback=self._criar_retorno_estilo_overlay(chave_est),
            )
            item_est.state = 1 if chave_est == estilo_overlay_ativo else 0
            self._itens_estilo_overlay[chave_est] = item_est
            self.menu_estilo_overlay.add(item_est)
        self.menu.add(self.menu_estilo_overlay)

        self.menu_animacao_insercao = rumps.MenuItem("✨ Animação no Cursor")
        self._itens_animacao_insercao: dict[str, rumps.MenuItem] = {}
        self._itens_intensidade_animacao: dict[str, rumps.MenuItem] = {}
        animacao_ativa = getattr(configuracoes, "animacao_insercao_estilo", "raio") or "raio"
        intensidade_ativa = getattr(configuracoes, "animacao_insercao_intensidade", "sutil") or "sutil"

        self.menu_animacao_insercao.add(
            rumps.MenuItem(
                "▶ Testar Animação Agora",
                callback=self.ao_testar_animacao_insercao_menu,
            )
        )
        self.menu_animacao_insercao.add(
            rumps.MenuItem(
                "Abrir Galeria de Animações (Web)...",
                callback=self.ao_abrir_galeria_animacoes_web,
            )
        )
        self.menu_animacao_insercao.add(rumps.separator)

        opcoes_animacao = [
            ("aleatorio", "🎲 Aleatório (Sorteia a cada colagem)"),
            *[(item["id"], item["nome"]) for item in CATALOGO_ANIMACOES_INSERCAO],
            ("desativado", "⊘ Desativado (Sem animação)"),
        ]
        for chave_anim, rotulo_anim in opcoes_animacao:
            item_anim = rumps.MenuItem(
                rotulo_anim,
                callback=self._criar_retorno_animacao_insercao(chave_anim),
            )
            item_anim.state = 1 if chave_anim == animacao_ativa else 0
            self._itens_animacao_insercao[chave_anim] = item_anim
            self.menu_animacao_insercao.add(item_anim)

        self.menu_animacao_insercao.add(rumps.separator)
        for chave_int, rotulo_int in (
            ("sutil", "Intensidade: Sutil"),
            ("normal", "Intensidade: Normal"),
        ):
            item_int = rumps.MenuItem(
                rotulo_int,
                callback=self._criar_retorno_intensidade_animacao(chave_int),
            )
            item_int.state = 1 if chave_int == intensidade_ativa else 0
            self._itens_intensidade_animacao[chave_int] = item_int
            self.menu_animacao_insercao.add(item_int)

        self.menu.add(self.menu_animacao_insercao)

        self.menu_estilo_toast = rumps.MenuItem("🔔 Toasts & Progresso")
        self._itens_estilo_toast: dict[str, rumps.MenuItem] = {}
        self._itens_modo_toasts_fatias: dict[str, rumps.MenuItem] = {}
        self._itens_tema_progresso_toast: dict[str, rumps.MenuItem] = {}

        self.item_toasts_nativos_rapido = rumps.MenuItem(
            "Exibir Toasts Nativos",
            callback=self.ao_alternar_toasts_nativos,
        )
        self.item_toasts_nativos_rapido.state = (
            1 if getattr(configuracoes, "exibir_toasts_nativos", True) else 0
        )
        self.menu_estilo_toast.add(self.item_toasts_nativos_rapido)
        self.menu_estilo_toast.add(rumps.separator)

        estilo_toast_ativo = getattr(configuracoes, "estilo_toast", "escadinha_gaveta") or "escadinha_gaveta"
        for chave_toast, rotulo_toast in ESTILOS_TOAST:
            item_t = rumps.MenuItem(
                rotulo_toast,
                callback=self._criar_retorno_estilo_toast(chave_toast),
            )
            item_t.state = 1 if chave_toast == estilo_toast_ativo else 0
            self._itens_estilo_toast[chave_toast] = item_t
            self.menu_estilo_toast.add(item_t)

        self.menu_estilo_toast.add(rumps.separator)
        modo_fatias_toast_ativo = getattr(configuracoes, "modo_toasts_fatias", "individual") or "individual"
        for chave_tf, rotulo_tf in MODOS_TOASTS_FATIAS:
            item_tf = rumps.MenuItem(
                rotulo_tf,
                callback=self._criar_retorno_modo_toasts_fatias(chave_tf),
            )
            item_tf.state = 1 if chave_tf == modo_fatias_toast_ativo else 0
            self._itens_modo_toasts_fatias[chave_tf] = item_tf
            self.menu_estilo_toast.add(item_tf)

        self.menu_estilo_toast.add(rumps.separator)
        tema_prog_ativo = getattr(configuracoes, "tema_cor_progresso_toast", "semaforo") or "semaforo"
        for chave_tp, rotulo_tp in TEMAS_PROGRESSO_TOAST:
            item_tp = rumps.MenuItem(
                rotulo_tp,
                callback=self._criar_retorno_tema_progresso_toast(chave_tp),
            )
            item_tp.state = 1 if chave_tp == tema_prog_ativo else 0
            self._itens_tema_progresso_toast[chave_tp] = item_tp
            self.menu_estilo_toast.add(item_tp)

        self.menu.add(self.menu_estilo_toast)

        self.menu.add(rumps.separator)

        # 7. Submenu de Preferências
        self.menu_preferencias = rumps.MenuItem("Preferências")

        self.item_gramatica = rumps.MenuItem(
            "Correção Gramatical Automática",
            callback=self.ao_alternar_gramatica,
        )
        self.item_gramatica.state = 1 if configuracoes.correcao_gramatical else 0
        self.menu_preferencias.add(self.item_gramatica)

        self.item_adicionar_cursor = rumps.MenuItem(
            "Adicionar no Cursor (Append)",
            callback=self.ao_alternar_adicionar_cursor,
        )
        self.item_adicionar_cursor.state = 1 if configuracoes.adicionar_no_cursor else 0
        self.menu_preferencias.add(self.item_adicionar_cursor)

        self.item_caca_campo = rumps.MenuItem(
            "Caçar Campo Visível na Aba Ativa",
            callback=self.ao_alternar_caca_campo,
        )
        self.item_caca_campo.state = 1 if configuracoes.cacar_input_automatico else 0
        self.menu_preferencias.add(self.item_caca_campo)

        self.item_clique_foco = rumps.MenuItem(
            "Permitir Clique Suave para Focar Input",
            callback=self.ao_alternar_clique_foco,
        )
        self.item_clique_foco.state = 1 if configuracoes.clicar_para_focar_input else 0
        self.menu_preferencias.add(self.item_clique_foco)

        self.item_autoinicio = rumps.MenuItem(
            "Iniciar Automaticamente no Login",
            callback=self.ao_alternar_autoinicio,
        )
        self.item_autoinicio.state = 1 if autoinicio_esta_instalado() else 0
        self.menu_preferencias.add(self.item_autoinicio)

        self.item_backup_fatias = rumps.MenuItem(
            "Backup Contínuo por Fatias (OGG)",
            callback=self.ao_alternar_backup_fatias,
        )
        self.item_backup_fatias.state = 1 if configuracoes.backup_fatias_ativo else 0
        self.menu_preferencias.add(self.item_backup_fatias)

        self.item_limiar_fatias = rumps.MenuItem(
            f"Iniciar Fatias aos: {configuracoes.inicio_fatias_segundos}s (Alterar...)",
            callback=self.ao_alterar_limiar_fatias,
        )
        self.menu_preferencias.add(self.item_limiar_fatias)

        self.item_parada_silencio = rumps.MenuItem(
            f"Auto-Parar após Silêncio: {configuracoes.parada_silencio_segundos}s (Alterar...)",
            callback=self.ao_alterar_parada_silencio,
        )
        self.menu_preferencias.add(self.item_parada_silencio)

        self.menu.add(self.menu_preferencias)
        self.menu.add(rumps.separator)

        # 8. Diagnóstico e Utilitários
        self.item_autoteste = rumps.MenuItem(
            "🩺 Executar Autoteste de Inicialização",
            callback=self.ao_executar_autoteste,
        )
        self.menu.add(self.item_autoteste)

        self.menu.add(
            rumps.MenuItem(
                "Abrir Painel de Controle (Web)...",
                callback=self.ao_abrir_painel_web,
            )
        )
        self.menu.add(
            rumps.MenuItem(
                "Abrir Pasta do Histórico...",
                callback=self.ao_abrir_pasta_historico,
            )
        )
        self.menu.add(
            rumps.MenuItem(
                "📄 Abrir Logs do Aplicativo...",
                callback=self.ao_abrir_logs_aplicativo,
            )
        )
        self.menu.add(
            rumps.MenuItem(
                "Ver Documentação e Atalhos...",
                callback=self.ao_abrir_documentacao,
            )
        )
        self.menu.add(rumps.separator)

        # 9. Reiniciar e Encerrar
        self.menu.add(
            rumps.MenuItem(
                "🔄 Reiniciar Voice Transcription",
                callback=self.ao_clicar_reiniciar,
            )
        )
        self.menu.add(
            rumps.MenuItem(
                "Encerrar Voice Transcription",
                callback=self.ao_clicar_sair,
            )
        )

        # Conecta callbacks do serviço (recuperação 40s, toasts nativos, auto-reinício e despertar do Mac)
        self._observador_despertar = None
        if self.servico_ref is not None:
            self.servico_ref.ao_concluir_transcricao = self.ao_concluir_transcricao_servico
            self.servico_ref.ao_exibir_toast = self.ao_exibir_toast_servico
            self.servico_ref.ao_ocultar_toast = self.ao_ocultar_toast_servico
            self.servico_ref.ao_ocultar_toasts_por_tipo = overlay_flutuante.ocultar_toasts_por_tipo
            self.servico_ref.ao_solicitar_reinicio = self.ao_solicitar_reinicio_automatico
        registrar_observador_configuracoes(
            lambda _cfg: self.sincronizar_menu_com_configuracoes()
        )
        central_notificacoes.registrar_observador(
            lambda: _despachar_para_thread_principal(self._atualizar_contador_alertas_menu)
        )
        self._registrar_observador_despertar()
        overlay_flutuante.iniciar()
        self._thread_animacao = threading.Thread(
            target=self._laco_animacao,
            name="AnimacaoBandejaThread",
            daemon=True,
        )
        self._thread_animacao.start()

    def sincronizar_menu_com_configuracoes(self) -> None:
        """Sincroniza todos os checkmarks e rótulos da barra de menus quando algo muda pelo Painel Web."""
        def _aplicar_sincronizacao() -> None:
            try:
                cfg = obter_configuracoes()
                for codigo, item in self._itens_modo_acionamento.items():
                    item.state = 1 if codigo == (cfg.modo_acionamento or "hibrido") else 0
                for codigo, item in self._itens_tons.items():
                    item.state = 1 if codigo == (cfg.tom or "verbatim") else 0
                self.item_traduzir.state = 1 if cfg.traduzir_para_ingles else 0

                modo_rot = getattr(cfg, "modo_roteamento_groq", "roteamento_byok") or "roteamento_byok"
                for codigo, item in self._itens_modo_roteamento_groq.items():
                    item.state = 1 if codigo == modo_rot else 0
                self._atualizar_resumo_chaves_menu()

                self.item_streaming_transcricao.state = (
                    1 if getattr(cfg, "transcricao_progressiva_ativa", True) else 0
                )
                self.item_streaming_insercao.state = (
                    1 if getattr(cfg, "insercao_progressiva_ativa", True) else 0
                )
                self.item_corte_inteligente_pausa.state = (
                    1 if getattr(cfg, "corte_inteligente_pausa_ativo", True) else 0
                )
                fatia_seg_atual = (
                    int(getattr(cfg, "duracao_fatia_segundos", 60) or 60)
                    if bool(getattr(cfg, "backup_fatias_ativo", True))
                    else 0
                )
                for seg_opt, item_opt in getattr(self, "_itens_tamanho_fatia", {}).items():
                    item_opt.state = 1 if seg_opt == fatia_seg_atual else 0
                self._atualizar_contador_alertas_menu()

                dur_rec = int(getattr(cfg, "duracao_bolha_recuperacao_segundos", 30) or 30)
                dur_rec_longa = int(getattr(cfg, "duracao_bolha_recuperacao_longa_segundos", 60) or 60)
                self.menu_bolha_recuperacao.title = f"🫧 Recuperação Pós-Fala ({dur_rec}s / {dur_rec_longa}s)"
                fmt_rec = getattr(cfg, "formato_notificacao_recuperacao", "toast") or "toast"
                for codigo, item in self._itens_formato_recuperacao.items():
                    item.state = 1 if codigo == fmt_rec else 0
                for codigo, item in self._itens_modo_bolha.items():
                    item.state = 1 if codigo == (cfg.modo_bolha_recuperacao or "sempre") else 0
                for codigo, item in self._itens_acao_bolha.items():
                    item.state = 1 if codigo == (cfg.acao_clique_bolha or "copiar") else 0

                for codigo, item in self._itens_estilo_overlay.items():
                    item.state = 1 if codigo == (cfg.estilo_overlay or "ondas_fluida") else 0

                anim_ativa = getattr(cfg, "animacao_insercao_estilo", "raio") or "raio"
                for codigo, item in self._itens_animacao_insercao.items():
                    item.state = 1 if codigo == anim_ativa else 0
                int_ativa = getattr(cfg, "animacao_insercao_intensidade", "sutil") or "sutil"
                for codigo, item in self._itens_intensidade_animacao.items():
                    item.state = 1 if codigo == int_ativa else 0

                self.item_toasts_nativos_rapido.state = (
                    1 if getattr(cfg, "exibir_toasts_nativos", True) else 0
                )
                for codigo, item in self._itens_estilo_toast.items():
                    item.state = 1 if codigo == (cfg.estilo_toast or "escadinha_gaveta") else 0
                for codigo, item in self._itens_modo_toasts_fatias.items():
                    item.state = 1 if codigo == (getattr(cfg, "modo_toasts_fatias", "individual") or "individual") else 0
                for codigo, item in self._itens_tema_progresso_toast.items():
                    item.state = 1 if codigo == (getattr(cfg, "tema_cor_progresso_toast", "semaforo") or "semaforo") else 0

                self.item_gramatica.state = 1 if cfg.correcao_gramatical else 0
                self.item_adicionar_cursor.state = 1 if cfg.adicionar_no_cursor else 0
                self.item_caca_campo.state = 1 if cfg.cacar_input_automatico else 0
                self.item_clique_foco.state = 1 if cfg.clicar_para_focar_input else 0
                self.item_backup_fatias.state = 1 if cfg.backup_fatias_ativo else 0
                self.item_limiar_fatias.title = f"Iniciar Fatias aos: {cfg.inicio_fatias_segundos}s (Alterar...)"
                self.item_parada_silencio.title = f"Auto-Parar após Silêncio: {cfg.parada_silencio_segundos}s (Alterar...)"
            except Exception:
                pass

        _despachar_para_thread_principal(_aplicar_sincronizacao)

    def _criar_retorno_modo_acionamento(self, chave_modo: str):
        """Gera callback para selecionar um dos 3 modos de acionamento."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"modo_acionamento": chave_modo})
            for codigo, item in self._itens_modo_acionamento.items():
                item.state = 1 if codigo == chave_modo else 0
            rotulo = dict(MODOS_ACIONAMENTO).get(chave_modo, chave_modo)
            _notificar_usuario(
                "Voice Transcription",
                "Modo de Acionamento Atualizado",
                f"Ativo: {rotulo}",
            )

        return _ao_selecionar

    def _criar_retorno_tom(self, chave_tom: str):
        """Gera callback para selecionar o tom de voz desejado."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"tone": chave_tom})
            for codigo, item in self._itens_tons.items():
                item.state = 1 if codigo == chave_tom else 0
            rotulo = dict(TONS_VOZ).get(chave_tom, chave_tom)
            _notificar_usuario(
                "Voice Transcription",
                "Tom de Voz Atualizado",
                f"Estilo ativo: {rotulo}",
            )

        return _ao_selecionar

    def _atualizar_contador_alertas_menu(self) -> None:
        """Atualiza o contador do item 🔔 Alertas (N) na barra de menus."""
        try:
            nao_lidas = central_notificacoes.contar_nao_lidas()
            self.item_alertas_sino.title = f"🔔 Alertas ({nao_lidas})"
        except Exception:
            pass

    def ao_abrir_central_notificacoes(self, _remetente) -> None:
        configuracoes = obter_configuracoes()
        webbrowser.open(f"http://127.0.0.1:{configuracoes.porta}/#notificacoes")

    def _criar_retorno_tamanho_fatia(self, segundos_opcao: int):
        """Atalho rápido na barra de menus para alterar tamanho da fatia (30s–5min ou Desligado)."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"chunk_seconds": segundos_opcao})
            for seg_opt, item_opt in self._itens_tamanho_fatia.items():
                item_opt.state = 1 if seg_opt == segundos_opcao else 0
            texto = "Desligado (áudio único)" if segundos_opcao == 0 else f"Fatias de {segundos_opcao}s"
            overlay_flutuante.exibir_toast(
                "Tamanho de fatia atualizado",
                texto,
                tipo="info",
                duracao_segundos=2.4,
                chave_grupo="streaming_cfg",
            )

        return _ao_selecionar

    def _atualizar_resumo_chaves_menu(self) -> None:
        """Atualiza o item informativo de chaves Groq no submenu da barra de menus."""
        try:
            resumo = roteador_chaves_groq.obter_resumo(escopo="stt")
            prontas = resumo.get("chaves_disponiveis", 0)
            ativas = resumo.get("chaves_ativas", 0)
            molho = resumo.get("chaves_em_molho", 0)
            perm = resumo.get("chaves_quarentena_permanente", 0)
            if ativas == 0:
                texto = "Status: nenhuma chave Groq ativa"
            elif perm > 0:
                texto = f"STT: {prontas}/{ativas} prontas · {perm} quarentena perm."
            elif molho > 0:
                texto = f"STT: {prontas}/{ativas} prontas · {molho} de molho"
            else:
                texto = f"STT: {prontas}/{ativas} chave(s) pronta(s)"
            self.item_resumo_chaves_groq.title = texto
        except Exception:
            pass

    def _criar_retorno_modo_roteamento_groq(self, chave_modo: str):
        """Alterna rapidamente entre Roteamento Automático BYOK e Conta Única."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"groq_routing_mode": chave_modo})
            for codigo, item in self._itens_modo_roteamento_groq.items():
                item.state = 1 if codigo == chave_modo else 0
            self._atualizar_resumo_chaves_menu()
            rotulo = dict(MODOS_ROTEAMENTO_GROQ).get(chave_modo, chave_modo)
            overlay_flutuante.exibir_toast(
                "Roteamento Groq atualizado",
                rotulo,
                tipo="info",
                duracao_segundos=2.8,
                chave_grupo="roteamento_groq",
            )

        return _ao_selecionar

    def ao_liberar_molho_chaves_groq(self, _remetente) -> None:
        """Libera manualmente todas as chaves Groq em molho e limpa cooldown."""
        liberadas = roteador_chaves_groq.liberar_molho(None)
        transcritor.limpar_cooldown("groq")
        self._atualizar_resumo_chaves_menu()
        overlay_flutuante.exibir_toast(
            "Molho Groq resetado",
            f"{liberadas} chave(s) liberada(s) imediatamente" if liberadas else "Todas as chaves já estavam livres",
            tipo="sucesso",
            duracao_segundos=2.8,
            chave_grupo="roteamento_groq",
        )

    def ao_abrir_painel_chaves_web(self, _remetente) -> None:
        configuracoes = obter_configuracoes()
        webbrowser.open(f"http://127.0.0.1:{configuracoes.porta}/#saude")

    def ao_alternar_transcricao_progressiva(self, remetente) -> None:
        novo = not bool(remetente.state)
        remetente.state = 1 if novo else 0
        atualizar_configuracoes({"progressive_transcription_enabled": novo})
        overlay_flutuante.exibir_toast(
            "Streaming de fatias",
            "Transcrição em tempo real ativada" if novo else "Transcrição apenas ao finalizar fala",
            tipo="info",
            duracao_segundos=2.5,
            chave_grupo="streaming_cfg",
        )

    def ao_alternar_insercao_progressiva(self, remetente) -> None:
        novo = not bool(remetente.state)
        remetente.state = 1 if novo else 0
        atualizar_configuracoes({"progressive_insertion_enabled": novo})
        overlay_flutuante.exibir_toast(
            "Inserção progressiva",
            "Texto inserido no input a cada fatia" if novo else "Texto inserido todo junto ao finalizar",
            tipo="info",
            duracao_segundos=2.5,
            chave_grupo="streaming_cfg",
        )

    def ao_alternar_corte_inteligente_pausa(self, remetente) -> None:
        novo = not bool(remetente.state)
        remetente.state = 1 if novo else 0
        atualizar_configuracoes({"smart_pause_split_enabled": novo})
        overlay_flutuante.exibir_toast(
            "Corte inteligente na pausa (VAD)",
            "Corta entre palavras antes dos 30s" if novo else "Corte fixo com overlap de segurança",
            tipo="info",
            duracao_segundos=2.5,
            chave_grupo="streaming_cfg",
        )

    def _criar_retorno_formato_recuperacao(self, chave_fmt: str):
        """Alterna o formato da recuperação pós-fala (Toast com barra %, Bolha, Ambos ou Desativada)."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"recovery_notification_format": chave_fmt})
            for codigo, item in self._itens_formato_recuperacao.items():
                item.state = 1 if codigo == chave_fmt else 0
            if chave_fmt in ("toast", "desativada"):
                overlay_flutuante.ocultar_bolha_recuperacao(estourar=False)
            rotulo = dict(FORMATOS_RECUPERACAO).get(chave_fmt, chave_fmt)
            overlay_flutuante.exibir_toast(
                "Formato de recuperação",
                rotulo,
                tipo="info",
                duracao_segundos=2.6,
                chave_grupo="formato_rec",
            )

        return _ao_selecionar

    def ao_alternar_toasts_nativos(self, remetente) -> None:
        novo = not bool(remetente.state)
        remetente.state = 1 if novo else 0
        atualizar_configuracoes({"native_toasts_enabled": novo})
        if not novo:
            overlay_flutuante.ocultar_toast(None)

    def _criar_retorno_modo_toasts_fatias(self, chave_modo: str):
        """Alterna entre 1 toast por parte/fatia (prédio) e 1 toast agrupado."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"chunk_toasts_mode": chave_modo})
            for codigo, item in self._itens_modo_toasts_fatias.items():
                item.state = 1 if codigo == chave_modo else 0
            rotulo = dict(MODOS_TOASTS_FATIAS).get(chave_modo, chave_modo)
            overlay_flutuante.exibir_toast(
                "Toasts por fatia",
                rotulo,
                tipo="info",
                duracao_segundos=2.6,
                chave_grupo="estilo_toast",
            )

        return _ao_selecionar

    def _criar_retorno_tema_progresso_toast(self, chave_tema: str):
        """Alterna entre barra semáforo (Verde → Amarelo → Vermelho) e neutra."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"toast_progress_color_theme": chave_tema})
            for codigo, item in self._itens_tema_progresso_toast.items():
                item.state = 1 if codigo == chave_tema else 0
            rotulo = dict(TEMAS_PROGRESSO_TOAST).get(chave_tema, chave_tema)
            overlay_flutuante.exibir_toast(
                "Cor da barra de progresso",
                rotulo,
                tipo="sucesso",
                duracao_segundos=3.0,
                chave_grupo="estilo_toast",
                progresso_automatico_tempo=True,
            )

        return _ao_selecionar

    def _criar_retorno_modo_bolha(self, chave_modo: str):
        """Gera callback para alternar quando a recuperação pós-fala aparece."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"recovery_bubble_mode": chave_modo})
            for codigo, item in self._itens_modo_bolha.items():
                item.state = 1 if codigo == chave_modo else 0
            if chave_modo == "desativada":
                overlay_flutuante.ocultar_bolha_recuperacao(estourar=False)
            dur = int(getattr(obter_configuracoes(), "duracao_bolha_recuperacao_segundos", 60) or 60)
            rotulo = dict(MODOS_BOLHA_RECUPERACAO).get(chave_modo, chave_modo)
            _notificar_usuario(
                "Voice Transcription",
                f"Recuperação Pós-Fala ({dur}s)",
                f"Modo: {rotulo}",
            )

        return _ao_selecionar

    def _criar_retorno_acao_bolha(self, chave_acao: str):
        """Gera callback para escolher entre cópia imediata ou colagem com atraso de 2s."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"recovery_bubble_click_action": chave_acao})
            for codigo, item in self._itens_acao_bolha.items():
                item.state = 1 if codigo == chave_acao else 0
            rotulo = dict(ACOES_CLIQUE_BOLHA).get(chave_acao, chave_acao)
            _notificar_usuario(
                "Voice Transcription",
                "Ação ao Clicar na Bolha",
                rotulo,
            )

        return _ao_selecionar

    def ao_copiar_ultima_transcricao(self, _remetente) -> None:
        """Copia a última transcrição (memória ou histórico recente) para Cmd+V."""
        texto = ""
        if self.servico_ref is not None:
            texto = self.servico_ref.obter_ultimo_texto_transcrito()
        if not texto:
            try:
                recentes = gerenciador_historico.listar_registros(limite=5)
                for reg in recentes:
                    candidato = (reg.get("text_final") or reg.get("text_raw") or "").strip()
                    if candidato:
                        texto = candidato
                        break
            except Exception:
                pass

        if not texto:
            _notificar_usuario(
                "Voice Transcription",
                "Nada para copiar",
                "Ainda não há transcrição recente salva.",
            )
            return

        pyperclip.copy(texto)
        _notificar_usuario(
            "Voice Transcription",
            "Copiado! Só dar Cmd+V",
            texto[:90] + ("..." if len(texto) > 90 else ""),
        )

    def _ao_clicar_bolha_recuperacao(self, texto: str) -> None:
        """Executa a ação configurada quando o usuário clica na bolha circular."""
        texto_limpo = (texto or "").strip()
        if not texto_limpo:
            return
        configuracoes = obter_configuracoes()
        acao = configuracoes.acao_clique_bolha or "copiar"

        if acao == "colar_com_atraso":
            _notificar_usuario(
                "Voice Transcription",
                "Colando em 2 segundos...",
                "Clique no campo onde deseja inserir o texto.",
            )
            if self.servico_ref is not None:
                self.servico_ref.colar_texto_com_atraso(texto_limpo, atraso_segundos=2.0)
            else:
                def _colar_contingencia() -> None:
                    time.sleep(2.0)
                    if not inseridor.inserir_texto(texto_limpo, metodo=configuracoes.metodo_insercao):
                        pyperclip.copy(texto_limpo)

                threading.Thread(target=_colar_contingencia, daemon=True).start()
            return

        pyperclip.copy(texto_limpo)
        _notificar_usuario(
            "Voice Transcription",
            "Copiado! Só dar Cmd+V",
            texto_limpo[:90] + ("..." if len(texto_limpo) > 90 else ""),
        )

    def ao_concluir_transcricao_servico(
        self, texto_final: str, inserido_confirmado: bool
    ) -> None:
        """Exibe a recuperação pós-fala (Toast com barra % ou Bolha) conforme preferência."""
        texto_limpo = (texto_final or "").strip()
        if not texto_limpo:
            return
        configuracoes = obter_configuracoes()
        modo_rec = configuracoes.modo_bolha_recuperacao or "sempre"
        formato_rec = getattr(configuracoes, "formato_notificacao_recuperacao", "toast") or "toast"

        if modo_rec == "desativada" or formato_rec == "desativada":
            return
        if modo_rec == "somente_falha" and inserido_confirmado:
            return

        duracao_audio_ms = (
            self.servico_ref.obter_ultima_duracao_audio_ms()
            if self.servico_ref is not None and hasattr(self.servico_ref, "obter_ultima_duracao_audio_ms")
            else 0
        )
        duracao = float(
            calcular_duracao_recuperacao_segundos(duracao_audio_ms, configuracoes)
        )

        if formato_rec in ("toast", "ambos") and bool(getattr(configuracoes, "exibir_toasts_nativos", True)):
            rotulo_acao = (
                "Clique para colar em 2s"
                if (configuracoes.acao_clique_bolha or "copiar") == "colar_com_atraso"
                else "Clique para copiar (Cmd+V)"
            )
            previa = texto_limpo.replace("\n", " ")[:36]
            titulo_rec = (
                "Sem foco · clique para copiar"
                if not inserido_confirmado
                else rotulo_acao
            )
            sub_rec = f"“{previa}{'...' if len(texto_limpo) > 36 else ''}”"
            overlay_flutuante.exibir_toast(
                titulo=titulo_rec,
                subtitulo=sub_rec,
                tipo="recuperacao",
                duracao_segundos=duracao,
                persistente=False,
                chave_grupo=f"recuperacao_{int(time.time() * 1000)}",
                progresso_automatico_tempo=True,
                ao_clicar=lambda txt=texto_limpo: self._ao_clicar_bolha_recuperacao(txt),
            )

        if formato_rec in ("bolha", "ambos"):
            overlay_flutuante.exibir_bolha_recuperacao(
                texto=texto_limpo,
                falha_foco=not inserido_confirmado,
                duracao_segundos=duracao,
                ao_clicar=self._ao_clicar_bolha_recuperacao,
            )

    def _criar_retorno_estilo_overlay(self, chave_estilo: str):
        """Gera callback para trocar o estilo visual das ondas instantaneamente."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"overlay_style": chave_estilo})
            for codigo, item in self._itens_estilo_overlay.items():
                item.state = 1 if codigo == chave_estilo else 0
            overlay_flutuante.definir_estilo_overlay(chave_estilo)
            rotulo = dict(ESTILOS_OVERLAY).get(chave_estilo, chave_estilo)
            overlay_flutuante.exibir_toast(
                "Estilo das ondas atualizado",
                rotulo,
                tipo="info",
                duracao_segundos=2.6,
                chave_grupo="estilo_overlay",
            )

        return _ao_selecionar

    def _criar_retorno_animacao_insercao(self, chave_animacao: str):
        """Gera callback para trocar a animação de inserção no cursor pela barra de menus."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"insertion_animation_style": chave_animacao})
            for codigo, item in self._itens_animacao_insercao.items():
                item.state = 1 if codigo == chave_animacao else 0
            nomes_mapa = {
                "aleatorio": "Aleatório",
                "desativado": "Desativado",
                **{item["id"]: item["nome"] for item in CATALOGO_ANIMACOES_INSERCAO},
            }
            rotulo = nomes_mapa.get(chave_animacao, chave_animacao)
            overlay_flutuante.exibir_toast(
                "Animação no cursor atualizada",
                rotulo,
                tipo="info",
                duracao_segundos=2.5,
                chave_grupo="animacao_insercao",
            )

        return _ao_selecionar

    def _criar_retorno_intensidade_animacao(self, chave_intensidade: str):
        """Gera callback para alternar a intensidade (Sutil/Normal) da animação de inserção."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"insertion_animation_intensity": chave_intensidade})
            for codigo, item in self._itens_intensidade_animacao.items():
                item.state = 1 if codigo == chave_intensidade else 0
            overlay_flutuante.exibir_toast(
                "Intensidade da animação",
                chave_intensidade.capitalize(),
                tipo="info",
                duracao_segundos=2.2,
                chave_grupo="animacao_insercao",
            )

        return _ao_selecionar

    def ao_testar_animacao_insercao_menu(self, _remetente) -> None:
        """Dispara uma prévia da animação de inserção ativa diretamente pelo menu."""
        cfg = obter_configuracoes()
        coord = obter_coordenada_cursor_ou_campo_focado()
        estilo_disparado = motor_animacoes_insercao.disparar_na_colagem(
            alvo_x=float(coord.get("x", 720.0)),
            alvo_y=float(coord.get("y", 420.0)),
            estilo_forcado=getattr(cfg, "animacao_insercao_estilo", "raio"),
            intensidade_forcada=getattr(cfg, "animacao_insercao_intensidade", "sutil"),
        )
        if estilo_disparado is None:
            overlay_flutuante.exibir_toast(
                "Animação desativada",
                "Escolha um personagem no submenu ✨ Animação no Cursor.",
                tipo="alerta",
                duracao_segundos=2.6,
                chave_grupo="animacao_insercao",
            )

    def ao_abrir_galeria_animacoes_web(self, _remetente) -> None:
        """Abre o Painel Web diretamente na galeria de animações em Preferências."""
        configuracoes = obter_configuracoes()
        webbrowser.open(f"http://127.0.0.1:{configuracoes.porta}/#animacoes")

    def _criar_retorno_estilo_toast(self, chave_estilo: str):
        """Gera callback para trocar o estilo da pilha de toasts."""
        def _ao_selecionar(_remetente) -> None:
            atualizar_configuracoes({"toast_style": chave_estilo})
            for codigo, item in self._itens_estilo_toast.items():
                item.state = 1 if codigo == chave_estilo else 0
            overlay_flutuante.definir_estilo_toast(chave_estilo)
            rotulo = dict(ESTILOS_TOAST).get(chave_estilo, chave_estilo)
            overlay_flutuante.exibir_toast(
                "Estilo de toast atualizado",
                rotulo,
                tipo="sucesso",
                duracao_segundos=2.6,
                chave_grupo="estilo_toast",
            )

        return _ao_selecionar

    def ao_exibir_toast_servico(
        self,
        titulo: str,
        subtitulo: str = "",
        tipo: str = "info",
        duracao_segundos: float = 2.8,
        persistente: bool = False,
        chave_grupo: Optional[str] = None,
        progresso: Optional[float] = None,
        progresso_automatico_tempo: bool = False,
        progresso_estimado_segundos: Optional[float] = None,
        ao_clicar=None,
        rotulo_progresso: Optional[str] = None,
    ) -> None:
        """Encaminha pop-ups toast emitidos pelo serviço para a pilha nativa."""
        overlay_flutuante.exibir_toast(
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

    def ao_ocultar_toast_servico(self, chave_grupo: Optional[str] = None) -> None:
        """Encaminha fechamento suave de um toast específico pela chave de grupo."""
        overlay_flutuante.ocultar_toast(chave_grupo=chave_grupo)

    def ao_solicitar_reinicio_automatico(self, motivo: str) -> None:
        """Executa reinício limpo automático quando falhas consecutivas persistem após auto-reparo."""
        print(f"[BANDEJA] Auto-reinício acionado: {motivo}")
        _despachar_para_thread_principal(lambda: self.ao_clicar_reiniciar(None))

    def _registrar_observador_despertar(self) -> None:
        """Monitora despertar do macOS (Wake) para recarregar áudio e recriar listener do atalho."""
        try:
            import objc

            class ObservadorDespertarMac(AppKit.NSObject):
                def init(self_obs):
                    self_obs = objc.super(ObservadorDespertarMac, self_obs).init()
                    if self_obs is None:
                        return None
                    self_obs._servico = None
                    return self_obs

                def aoAcordarSistema_(self_obs, _notificacao) -> None:
                    if self_obs._servico is not None and hasattr(
                        self_obs._servico, "tratar_despertar_sistema"
                    ):
                        self_obs._servico.tratar_despertar_sistema()

            obs = ObservadorDespertarMac.alloc().init()
            obs._servico = self.servico_ref
            centro = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
            if hasattr(AppKit, "NSWorkspaceDidWakeNotification"):
                centro.addObserver_selector_name_object_(
                    obs,
                    "aoAcordarSistema:",
                    AppKit.NSWorkspaceDidWakeNotification,
                    None,
                )
            self._observador_despertar = obs
        except Exception as erro:
            print(f"[BANDEJA] Aviso ao registrar observador de despertar: {erro}")

    def ao_alternar_traducao(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"translate_to_english": novo_estado})
        mensagem = (
            "Ativada (Fala em PT ➔ Digita em EN)"
            if novo_estado
            else "Desativada (Digita no idioma original)"
        )
        _notificar_usuario("Voice Transcription", "Tradução PT ➔ EN", mensagem)

    def _atualizar_menu_recuperacao(self) -> None:
        """Recarrega os áudios pendentes/recuperáveis do banco SQLite."""
        try:
            if hasattr(self.menu_recuperacao, "_menu") and self.menu_recuperacao._menu is not None:
                self.menu_recuperacao.clear()
            else:
                for chave in list(self.menu_recuperacao.keys()):
                    del self.menu_recuperacao[chave]

            pendentes = gerenciador_historico.listar_recuperaveis(limite=10)
            if not pendentes:
                self.menu_recuperacao.add(
                    rumps.MenuItem("Nenhum áudio pendente (Tudo enviado)")
                )
                return

            for registro in pendentes:
                id_registro = registro["id"]
                previa_bruta = (
                    registro.get("text_final")
                    or registro.get("text_raw")
                    or "Áudio salvo aguardando transcrição"
                )
                texto_curto = (
                    f"{previa_bruta[:30]}..."
                    if len(previa_bruta) > 30
                    else previa_bruta
                )

                prefixo_hora = ""
                criado_em = registro.get("created_at")
                if criado_em:
                    try:
                        instante = datetime.datetime.fromisoformat(
                            criado_em.replace("Z", "+00:00")
                        )
                        instante_local = instante.astimezone()
                        prefixo_hora = f"[{instante_local.strftime('%H:%M:%S')}] "
                    except Exception:
                        pass

                rotulo_item = f'{prefixo_hora}"{texto_curto}"'
                self.menu_recuperacao.add(
                    rumps.MenuItem(
                        rotulo_item,
                        callback=self._criar_retorno_recuperacao(id_registro),
                    )
                )

            self.menu_recuperacao.add(rumps.separator)
            self.menu_recuperacao.add(
                rumps.MenuItem(
                    "Atualizar Lista de Pendências",
                    callback=lambda _s: self._atualizar_menu_recuperacao(),
                )
            )
        except Exception as erro:
            print(f"[BANDEJA] Falha ao atualizar menu de recuperação: {erro}")

    def _criar_retorno_recuperacao(self, id_registro: str):
        """Gera callback assíncrono para recuperar e colar um áudio pendente."""
        def _ao_recuperar(_remetente) -> None:
            if self.servico_ref is None:
                return

            def _executar_recuperacao() -> None:
                async def _rodar_e_fechar() -> None:
                    try:
                        await self.servico_ref.recuperar_e_inserir(id_registro)
                    finally:
                        try:
                            from rewriter import reescritor
                            from transcriber import transcritor

                            if transcritor.provedor_groq is not None and hasattr(
                                transcritor.provedor_groq, "fechar_cliente_loop_atual"
                            ):
                                await transcritor.provedor_groq.fechar_cliente_loop_atual()
                            if hasattr(reescritor, "fechar_cliente_loop_atual"):
                                await reescritor.fechar_cliente_loop_atual()
                        except Exception:
                            pass

                try:
                    asyncio.run(_rodar_e_fechar())
                finally:
                    _despachar_para_thread_principal(self._atualizar_menu_recuperacao)

            threading.Thread(
                target=_executar_recuperacao,
                name="RecuperacaoAudioThread",
                daemon=True,
            ).start()

        return _ao_recuperar

    def ao_clicar_gravar(self, _remetente) -> None:
        """Inicia ou interrompe manualmente a gravação pela barra de menus."""
        if self.servico_ref is None:
            return
        if self._status_atual == "listening":
            self.servico_ref.parar_gravacao_manual()
        else:
            self.servico_ref.iniciar_gravacao_manual()

    def ao_alternar_gramatica(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"grammar_correction": novo_estado})

    def ao_alternar_adicionar_cursor(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"append_at_cursor": novo_estado})

    def ao_alternar_caca_campo(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"auto_hunt_input": novo_estado})
        _notificar_usuario(
            "Voice Transcription",
            "Caça Inteligente de Campo",
            "Ativada" if novo_estado else "Desativada",
        )

    def ao_alternar_clique_foco(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"click_to_focus_input": novo_estado})

    def ao_alternar_autoinicio(self, remetente) -> None:
        deseja_ativar = not bool(remetente.state)
        if deseja_ativar:
            instalar_autoinicio()
        else:
            desinstalar_autoinicio()
        instalado = autoinicio_esta_instalado()
        remetente.state = 1 if instalado else 0
        atualizar_configuracoes({"auto_start_login": instalado})
        _notificar_usuario(
            "Voice Transcription",
            "Inicialização no Login",
            "Ativada no LaunchAgent" if instalado else "Desativada",
        )

    def ao_alternar_backup_fatias(self, remetente) -> None:
        novo_estado = not bool(remetente.state)
        remetente.state = 1 if novo_estado else 0
        atualizar_configuracoes({"chunk_backup_enabled": novo_estado})
        _notificar_usuario(
            "Voice Transcription",
            "Backup Contínuo OGG",
            "Ativado" if novo_estado else "Desativado",
        )

    def ao_alterar_limiar_fatias(self, remetente) -> None:
        """Permite digitar o tempo inicial antes de gravar fatias de 30s."""
        configuracoes = obter_configuracoes()
        janela = rumps.Window(
            message=(
                "Digite o tempo inicial de fala contínua (em segundos) antes de "
                "iniciar o fatiamento preventivo em OGG:\n\n"
                f"Atual: {configuracoes.inicio_fatias_segundos}s (Padrão: 60s)"
            ),
            title="Limiar de Início das Fatias",
            default_text=str(configuracoes.inicio_fatias_segundos),
            ok="Salvar",
            cancel="Cancelar",
            dimensions=(280, 24),
        )
        resposta = janela.run()
        if not resposta.clicked:
            return
        try:
            segundos = int(resposta.text.strip())
            if segundos >= 5:
                atualizar_configuracoes({"chunk_start_seconds": segundos})
                remetente.title = f"Iniciar Fatias aos: {segundos}s (Alterar...)"
                _notificar_usuario(
                    "Voice Transcription",
                    "Limiar Atualizado",
                    f"Fatias preventivas iniciarão após {segundos}s de fala.",
                )
            else:
                rumps.alert("Valor Inválido", "O tempo mínimo deve ser de pelo menos 5 segundos.")
        except ValueError:
            rumps.alert("Valor Inválido", "Digite um número inteiro válido em segundos.")

    def ao_alterar_parada_silencio(self, remetente) -> None:
        """Permite digitar o limite de silêncio contínuo antes da parada automática."""
        configuracoes = obter_configuracoes()
        janela = rumps.Window(
            message=(
                "Digite quantos segundos de silêncio contínuo aguardar antes de "
                "encerrar e transcrever automaticamente:\n\n"
                f"Atual: {configuracoes.parada_silencio_segundos}s (Padrão: 120s)"
            ),
            title="Auto-Parada por Silêncio",
            default_text=str(configuracoes.parada_silencio_segundos),
            ok="Salvar",
            cancel="Cancelar",
            dimensions=(280, 24),
        )
        resposta = janela.run()
        if not resposta.clicked:
            return
        try:
            segundos = int(resposta.text.strip())
            if segundos >= 5:
                atualizar_configuracoes({"silence_auto_stop_seconds": segundos})
                remetente.title = f"Auto-Parar após Silêncio: {segundos}s (Alterar...)"
                _notificar_usuario(
                    "Voice Transcription",
                    "Auto-Parada Atualizada",
                    f"A gravação encerrará após {segundos}s de silêncio.",
                )
            else:
                rumps.alert("Valor Inválido", "O tempo mínimo deve ser de pelo menos 5 segundos.")
        except ValueError:
            rumps.alert("Valor Inválido", "Digite um número inteiro válido em segundos.")

    def ao_executar_autoteste(self, _remetente) -> None:
        """Executa o protocolo completo de autoteste de inicialização e resume o resultado."""
        def _rodar_diagnostico() -> None:
            relatorio = protocolo_inicializacao.executar_autoteste_com_auto_reparo(
                servico_voz_ref=self.servico_ref,
                recarregar_audio=True,
                executar_teste_gravacao=True,
            )
            saudavel = bool(relatorio.get("ok"))
            duracao = relatorio.get("duracao_ms", 0)
            etapas = relatorio.get("etapas") or {}

            falhas = [
                nome_etapa.replace("_", " ")
                for nome_etapa, dados_etapa in etapas.items()
                if isinstance(dados_etapa, dict) and not dados_etapa.get("ok", False)
            ]

            if saudavel and not falhas:
                subtitulo = "Autoteste Concluído: 100% Saudável"
                resumo = f"Todas as {len(etapas) or 10} etapas verificadas em {duracao}ms."
            else:
                subtitulo = "Autoteste: Atenção Necessária"
                lista_falhas = ", ".join(falhas) if falhas else "verifique o Painel Web"
                resumo = f"Pendências detectadas em: {lista_falhas}."

            _notificar_usuario("Voice Transcription", subtitulo, resumo)
            _despachar_para_thread_principal(self._atualizar_menu_recuperacao)

        threading.Thread(
            target=_rodar_diagnostico,
            name="AutotesteBandejaThread",
            daemon=True,
        ).start()

    def ao_abrir_painel_web(self, _remetente) -> None:
        configuracoes = obter_configuracoes()
        url_painel = f"http://127.0.0.1:{configuracoes.porta}/"
        webbrowser.open(url_painel)

    def ao_abrir_pasta_historico(self, _remetente) -> None:
        DIRETORIO_BASE_APP.mkdir(parents=True, exist_ok=True)
        subprocess.run(["open", str(DIRETORIO_BASE_APP)], check=False)

    def ao_abrir_logs_aplicativo(self, _remetente) -> None:
        """Abre o arquivo de log estruturado (`aplicativo.log`) no aplicativo padrão."""
        caminho_log = obter_caminho_arquivo_log()
        caminho_log.parent.mkdir(parents=True, exist_ok=True)
        if not caminho_log.exists():
            registrar_evento("bandeja", "abrir_logs", "Arquivo de log criado sob demanda")
        subprocess.run(["open", str(caminho_log)], check=False)

    def ao_abrir_documentacao(self, _remetente) -> None:
        caminho_readme = Path(__file__).resolve().parent.parent / "README.md"
        if caminho_readme.exists():
            subprocess.run(["open", str(caminho_readme)], check=False)

    def ao_clicar_reiniciar(self, _remetente) -> None:
        """Reinicia o aplicativo de verdade via launchd (`kickstart -k`) ou LaunchServices (`open -n`)."""
        configuracoes = obter_configuracoes()
        porta_ativa = int(configuracoes.porta)

        _notificar_usuario(
            "Voice Transcription",
            "Reiniciando Serviço",
            f"Reiniciando aplicativo e servidor na porta {porta_ativa}...",
        )

        self._evento_parar_animacao.set()
        overlay_flutuante.parar()
        if self.servico_ref is not None:
            self.servico_ref.parar_escuta()

        modo_reinicio = disparar_reinicio_servico(porta_ativa)
        if modo_reinicio == "launchd":
            # Não chama quit_application() (saída 0), pois KeepAlive usa SuccessfulExit=false.
            # Caso o kickstart -k não encerre imediatamente, saída 1 garante relançamento pelo launchd.
            if hasattr(AppHelper, "callLater"):
                AppHelper.callLater(1.5, lambda: os._exit(1))
            return

        rumps.quit_application()

    def ao_clicar_sair(self, _remetente) -> None:
        self._evento_parar_animacao.set()
        overlay_flutuante.parar()
        if self.servico_ref is not None:
            self.servico_ref.parar_escuta()
        rumps.quit_application()

    def _definir_titulo_bandeja_seguro(self, novo_titulo: str) -> None:
        """Atualiza `self.title` na Main Thread apenas quando o texto muda."""
        if novo_titulo == self._ultimo_titulo_enviado:
            return
        self._ultimo_titulo_enviado = novo_titulo

        def _aplicar_titulo() -> None:
            self.title = novo_titulo

        _despachar_para_thread_principal(_aplicar_titulo)

    def _laco_animacao(self) -> None:
        """
        Anima o ícone da barra de menus a cada 0.25s despachando estritamente
        para a Main Thread via AppHelper.callAfter.
        """
        ponto_aceso = True
        indice_quadro = 0
        quadros_reticencias = ("...", " ..", ". .", ".. ")

        while not self._evento_parar_animacao.is_set():
            time.sleep(0.25)
            if self._evento_parar_animacao.is_set():
                break

            if self.servico_ref is not None and bool(getattr(self.servico_ref, "esta_gravando", False)):
                estado = "listening"
            else:
                estado = self._status_atual
            if estado == "listening":
                ponto_aceso = not ponto_aceso
                texto_animado = "🔴 REC" if ponto_aceso else "⚫ REC"
                self._definir_titulo_bandeja_seguro(texto_animado)
                overlay_flutuante.definir_modo("listening")
            elif estado == "processing":
                onda_pontos = quadros_reticencias[indice_quadro % len(quadros_reticencias)]
                indice_quadro += 1
                self._definir_titulo_bandeja_seguro(f"🟡 REC {onda_pontos}")
                overlay_flutuante.definir_modo("processing")
            else:
                icone_repouso = ICONES_STATUS.get(estado, "🟢")
                self._definir_titulo_bandeja_seguro(icone_repouso)
                overlay_flutuante.ocultar()

    def atualizar_status(self, status: str, detalhe: Optional[str] = None) -> None:
        """
        Recebe transições de estado do `ServicoVoz` (de qualquer thread) e sincroniza
        com segurança a barra de menus e o brilho flutuante nativo.
        """
        if self.servico_ref is not None and bool(getattr(self.servico_ref, "esta_gravando", False)) and status != "listening":
            return

        self._status_atual = status
        mensagem_detalhe = detalhe or ROTULOS_STATUS_PADRAO.get(status, status.capitalize())

        if status == "listening":
            rotulo_gravar = "Parar Gravação (Clique)"
            titulo_imediato = "🔴 REC"
            overlay_flutuante.definir_modo("listening")
        elif status == "processing":
            rotulo_gravar = "Processando transcrição..."
            titulo_imediato = "🟡 REC ..."
            overlay_flutuante.definir_modo("processing")
        else:
            rotulo_gravar = "Gravar Agora (Clique)"
            titulo_imediato = ICONES_STATUS.get(status, "🟢")
            overlay_flutuante.ocultar()

        self._ultimo_titulo_enviado = titulo_imediato

        def _atualizar_itens_na_thread_principal() -> None:
            self.title = titulo_imediato
            self.item_status.title = f"Status: {mensagem_detalhe}"
            self.item_gravar.title = rotulo_gravar
            if status in ("idle", "error", "no_focus"):
                self._atualizar_menu_recuperacao()
                self._atualizar_resumo_chaves_menu()
                self._atualizar_contador_alertas_menu()

        _despachar_para_thread_principal(_atualizar_itens_na_thread_principal)


def criar_app_bandeja(servico_ref=None) -> AplicativoBandejaVoz:
    """Fábrica do aplicativo de barra de menus nativo."""
    return AplicativoBandejaVoz(servico_ref=servico_ref)
