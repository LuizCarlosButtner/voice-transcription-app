import datetime
import time
from typing import Optional

import active_app as modulo_app_ativo
import config
import history as modulo_historico
import providers.apple_speech as modulo_apple_speech
import providers.sensevoice as modulo_sensevoice
import providers.whisper_local as modulo_whisper_local
import recorder as modulo_gravador
from active_app import acessibilidade_ativa, monitoramento_entrada_ativo
from config import obter_chave_groq, obter_configuracoes
from history import gerenciador_historico
from providers.apple_speech import (
    ProvedorAppleSpeech,
    obter_status_reconhecimento_fala_macos,
    suporta_reconhecimento_offline_macos,
)
from providers.sensevoice import ProvedorSenseVoice
from providers.whisper_local import (
    ProvedorWhisperLocal,
    listar_modelos_locais_disponiveis,
    verificar_binario_operacional,
)
from recorder import gravador, obter_status_microfone_macos
from roteador_chaves_groq import (
    aplicar_permissao_restrita,
    roteador_chaves_groq,
    verificar_permissao_restrita,
)

_REF_INICIAL_CHAVE_GROQ = obter_chave_groq
_REF_INICIAL_OBTER_CONFIGURACOES = obter_configuracoes
_REF_INICIAL_STATUS_MIC = obter_status_microfone_macos
_REF_INICIAL_ACESSIBILIDADE = acessibilidade_ativa
_REF_INICIAL_MONITORAMENTO = monitoramento_entrada_ativo
_REF_INICIAL_SENSEVOICE = ProvedorSenseVoice
_REF_INICIAL_APPLE_SPEECH = ProvedorAppleSpeech
_REF_INICIAL_WHISPER_LOCAL = ProvedorWhisperLocal
_REF_INICIAL_GRAVADOR = gravador
_REF_INICIAL_HISTORICO = gerenciador_historico


class ProtocoloInicializacao:
    """
    Executa a bateria rigorosa de diagnóstico (10 etapas) na inicialização e após
    auto-reinícios, incluindo gravação real curta (1–2s), validação de STT local,
    roteador BYOK Groq, streaming/toasts, segurança local e auto-reparo automático.
    """

    def __init__(self) -> None:
        self._ultimo_relatorio: Optional[dict] = None

    def _verificar_armazenamento_banco(self) -> dict:
        try:
            config.DIRETORIO_BASE_APP.mkdir(parents=True, exist_ok=True)
            config.DIRETORIO_AUDIOS.mkdir(parents=True, exist_ok=True)

            instancia_historico = (
                gerenciador_historico
                if gerenciador_historico is not _REF_INICIAL_HISTORICO
                else modulo_historico.gerenciador_historico
            )

            integridade_ok, mensagem_integridade = (
                instancia_historico.verificar_integridade()
            )
            sessoes_recuperadas = int(instancia_historico.recuperar_fatias_orfas() or 0)

            detalhe = (
                f"SQLite íntegro ({mensagem_integridade}); {sessoes_recuperadas} sessão(ões) órfã(s) recuperada(s)"
                if integridade_ok
                else f"Falha na integridade do banco: {mensagem_integridade}"
            )
            return {
                "ok": bool(integridade_ok),
                "diretorio_base": str(config.DIRETORIO_BASE_APP),
                "diretorio_audios": str(config.DIRETORIO_AUDIOS),
                "banco_historico": str(config.ARQUIVO_BANCO_HISTORICO),
                "integridade_banco": mensagem_integridade,
                "sessoes_orfas_recuperadas": sessoes_recuperadas,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "sessoes_orfas_recuperadas": 0,
                "detalhe": f"Erro ao validar armazenamento e banco: {erro}",
            }

    def _verificar_chaves_provedores(self) -> dict:
        try:
            funcao_config = (
                obter_configuracoes
                if obter_configuracoes is not _REF_INICIAL_OBTER_CONFIGURACOES
                else config.obter_configuracoes
            )
            funcao_chave = (
                obter_chave_groq
                if obter_chave_groq is not _REF_INICIAL_CHAVE_GROQ
                else config.obter_chave_groq
            )
            classe_sensevoice = (
                ProvedorSenseVoice
                if ProvedorSenseVoice is not _REF_INICIAL_SENSEVOICE
                else modulo_sensevoice.ProvedorSenseVoice
            )
            classe_apple = (
                ProvedorAppleSpeech
                if ProvedorAppleSpeech is not _REF_INICIAL_APPLE_SPEECH
                else modulo_apple_speech.ProvedorAppleSpeech
            )
            classe_whisper = (
                ProvedorWhisperLocal
                if ProvedorWhisperLocal is not _REF_INICIAL_WHISPER_LOCAL
                else modulo_whisper_local.ProvedorWhisperLocal
            )

            configuracoes = funcao_config()
            resumo_byok = roteador_chaves_groq.obter_resumo()
            chaves_groq_ativas = int(resumo_byok.get("chaves_ativas", 0))
            chaves_groq_disponiveis = int(resumo_byok.get("chaves_disponiveis", 0))
            chaves_groq_molho = int(resumo_byok.get("chaves_em_molho", 0))
            chave_groq_presente = bool(funcao_chave()) or (chaves_groq_ativas > 0)

            ogg_disponivel = False
            try:
                import soundfile as sf

                formatos = sf.available_formats()
                ogg_disponivel = "OGG" in formatos if isinstance(formatos, dict) else True
            except Exception:
                ogg_disponivel = False

            sensevoice_disponivel = False
            try:
                sensevoice_disponivel = bool(classe_sensevoice().esta_disponivel())
            except Exception:
                sensevoice_disponivel = False

            apple_speech_disponivel = False
            try:
                apple_speech_disponivel = bool(classe_apple().esta_disponivel())
            except Exception:
                apple_speech_disponivel = False

            whisper_local_disponivel = False
            modelos_locais: list[str] = []
            try:
                whisper_local_disponivel = bool(classe_whisper().esta_disponivel())
                modelos_locais = [
                    nome
                    for nome, _caminho in listar_modelos_locais_disponiveis(
                        configuracoes.modelo_whisper_local
                    )
                ]
            except Exception:
                whisper_local_disponivel = False

            tem_contingencia_local = (
                apple_speech_disponivel or whisper_local_disponivel or sensevoice_disponivel
            )
            if configuracoes.provedor == "sensevoice":
                provedor_ok = sensevoice_disponivel
            elif configuracoes.provedor == "apple_speech":
                provedor_ok = apple_speech_disponivel
            elif configuracoes.provedor == "whisper_local":
                provedor_ok = whisper_local_disponivel
            else:
                provedor_ok = chave_groq_presente or tem_contingencia_local

            resumo_groq_txt = (
                f"Groq={chaves_groq_disponiveis}/{chaves_groq_ativas} OK"
                + (f" ({chaves_groq_molho} molho)" if chaves_groq_molho > 0 else "")
                if chaves_groq_ativas > 0
                else ("Groq=OK" if chave_groq_presente else "Groq=Ausente")
            )
            partes_detalhe = [
                resumo_groq_txt,
                f"AppleSpeech={'OK' if apple_speech_disponivel else 'Off/Pendente'}",
                f"WhisperLocal={'OK (' + str(len(modelos_locais)) + ')' if whisper_local_disponivel else 'Ausente'}",
                f"OGG={'OK' if ogg_disponivel else 'Fallback WAV'}",
            ]
            return {
                "ok": bool(provedor_ok),
                "provedor_primario": configuracoes.provedor,
                "groq_configurado": chave_groq_presente,
                "groq_chaves_ativas": chaves_groq_ativas,
                "groq_chaves_disponiveis": chaves_groq_disponiveis,
                "groq_chaves_em_molho": chaves_groq_molho,
                "ogg_disponivel": ogg_disponivel,
                "sensevoice_disponivel": sensevoice_disponivel,
                "apple_speech_disponivel": apple_speech_disponivel,
                "whisper_local_disponivel": whisper_local_disponivel,
                "modelos_locais_encontrados": modelos_locais,
                "detalhe": " | ".join(partes_detalhe),
            }
        except Exception as erro:
            return {
                "ok": False,
                "groq_configurado": False,
                "ogg_disponivel": False,
                "sensevoice_disponivel": False,
                "apple_speech_disponivel": False,
                "whisper_local_disponivel": False,
                "modelos_locais_encontrados": [],
                "detalhe": f"Erro ao verificar chaves e provedores: {erro}",
            }

    def _verificar_permissoes_macos(self) -> dict:
        try:
            funcao_mic = (
                obter_status_microfone_macos
                if obter_status_microfone_macos is not _REF_INICIAL_STATUS_MIC
                else modulo_gravador.obter_status_microfone_macos
            )
            funcao_acessibilidade = (
                acessibilidade_ativa
                if acessibilidade_ativa is not _REF_INICIAL_ACESSIBILIDADE
                else modulo_app_ativo.acessibilidade_ativa
            )
            funcao_monitoramento = (
                monitoramento_entrada_ativo
                if monitoramento_entrada_ativo is not _REF_INICIAL_MONITORAMENTO
                else modulo_app_ativo.monitoramento_entrada_ativo
            )

            status_microfone = str(funcao_mic())
            acessibilidade_ok = bool(funcao_acessibilidade(exibir_prompt=False))
            monitoramento_ok = bool(funcao_monitoramento())
            status_fala = obter_status_reconhecimento_fala_macos()
            microfone_ok = status_microfone not in ("Denied", "Restricted")

            # Reconhecimento de fala é informativo: se pendente, whisper.cpp cobre localmente
            tudo_ok = microfone_ok and acessibilidade_ok and monitoramento_ok
            detalhe = (
                f"Microfone={status_microfone} | "
                f"Acessibilidade={'OK' if acessibilidade_ok else 'Pendente'} | "
                f"Entrada={'OK' if monitoramento_ok else 'Pendente'} | "
                f"FalaNativa={status_fala}"
            )
            return {
                "ok": bool(tudo_ok),
                "microfone_status": status_microfone,
                "microfone_ok": microfone_ok,
                "acessibilidade_ativa": acessibilidade_ok,
                "monitoramento_entrada_ativo": monitoramento_ok,
                "reconhecimento_fala_status": status_fala,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "microfone_status": "Unknown",
                "microfone_ok": False,
                "acessibilidade_ativa": False,
                "monitoramento_entrada_ativo": False,
                "reconhecimento_fala_status": "Unknown",
                "detalhe": f"Erro ao consultar permissões do macOS: {erro}",
            }

    def _verificar_subsistema_audio(self, recarregar_audio: bool) -> dict:
        try:
            instancia_gravador = (
                gravador
                if gravador is not _REF_INICIAL_GRAVADOR
                else modulo_gravador.gravador
            )

            dispositivos_recarregados = False
            if recarregar_audio and not bool(instancia_gravador.esta_gravando):
                dispositivos_recarregados = bool(
                    instancia_gravador.recarregar_dispositivos()
                )

            resultado_sondagem = instancia_gravador.sondar_microfone() or {}
            audio_ok = bool(resultado_sondagem.get("ok", False))

            return {
                "ok": audio_ok,
                "dispositivos_recarregados": dispositivos_recarregados,
                "dispositivo_indice": resultado_sondagem.get("dispositivo_indice"),
                "dispositivo_nome": resultado_sondagem.get("dispositivo_nome"),
                "taxa_amostragem": resultado_sondagem.get("taxa_amostragem"),
                "detalhe": resultado_sondagem.get("detalhe", ""),
            }
        except Exception as erro:
            return {
                "ok": False,
                "dispositivos_recarregados": False,
                "dispositivo_indice": None,
                "dispositivo_nome": None,
                "taxa_amostragem": None,
                "detalhe": f"Erro ao sondar subsistema de áudio: {erro}",
            }

    def _verificar_escutador_atalho(self, servico_voz_ref=None) -> dict:
        try:
            funcao_config = (
                obter_configuracoes
                if obter_configuracoes is not _REF_INICIAL_OBTER_CONFIGURACOES
                else config.obter_configuracoes
            )
            configuracoes = funcao_config()

            if servico_voz_ref is None:
                return {
                    "ok": True,
                    "escuta_ativa": False,
                    "atalho": configuracoes.atalho,
                    "modo_acionamento": configuracoes.modo_acionamento,
                    "detalhe": "Serviço de voz não informado na verificação isolada",
                }

            if not bool(servico_voz_ref.escuta_ativa):
                servico_voz_ref.iniciar_escuta()

            ativa = bool(servico_voz_ref.escuta_ativa)
            detalhe = (
                f"Escutador global ativo ({configuracoes.atalho} / {configuracoes.modo_acionamento})"
                if ativa
                else f"Escutador global inativo ({configuracoes.atalho} / {configuracoes.modo_acionamento})"
            )
            return {
                "ok": ativa,
                "escuta_ativa": ativa,
                "atalho": configuracoes.atalho,
                "modo_acionamento": configuracoes.modo_acionamento,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "escuta_ativa": False,
                "atalho": "Alt",
                "modo_acionamento": "hibrido",
                "detalhe": f"Erro ao validar escutador de atalho: {erro}",
            }

    def _verificar_gravacao_real_teste(self, executar_teste_gravacao: bool = True) -> dict:
        """Executa uma captura real curta (1.2s) pelo microfone para provar funcionamento ponta a ponta."""
        if not executar_teste_gravacao:
            return {
                "ok": True,
                "pulado": True,
                "detalhe": "Teste de gravação curta ignorado nesta chamada",
            }
        try:
            instancia_gravador = (
                gravador
                if gravador is not _REF_INICIAL_GRAVADOR
                else modulo_gravador.gravador
            )
            if not hasattr(instancia_gravador, "executar_gravacao_teste_curta"):
                return {
                    "ok": True,
                    "pulado": True,
                    "detalhe": "Método de captura de teste indisponível no gravador simulado",
                }
            resultado = instancia_gravador.executar_gravacao_teste_curta(duracao_segundos=1.2) or {}
            return {
                "ok": bool(resultado.get("ok", False)),
                "quadros_capturados": int(resultado.get("quadros_capturados", 0) or 0),
                "duracao_ms": int(resultado.get("duracao_ms", 0) or 0),
                "amplitude_max": int(resultado.get("amplitude_max", 0) or 0),
                "detalhe": resultado.get("detalhe", ""),
            }
        except Exception as erro:
            return {
                "ok": False,
                "quadros_capturados": 0,
                "duracao_ms": 0,
                "detalhe": f"Erro no teste real de gravação curta: {erro}",
            }

    def _verificar_contingencia_stt_local(self) -> dict:
        """Garante que ao menos um motor STT 100% local esteja operacional para emergências de cota."""
        try:
            classe_apple = (
                ProvedorAppleSpeech
                if ProvedorAppleSpeech is not _REF_INICIAL_APPLE_SPEECH
                else modulo_apple_speech.ProvedorAppleSpeech
            )
            classe_whisper = (
                ProvedorWhisperLocal
                if ProvedorWhisperLocal is not _REF_INICIAL_WHISPER_LOCAL
                else modulo_whisper_local.ProvedorWhisperLocal
            )
            classe_sensevoice = (
                ProvedorSenseVoice
                if ProvedorSenseVoice is not _REF_INICIAL_SENSEVOICE
                else modulo_sensevoice.ProvedorSenseVoice
            )

            apple_pronto = False
            apple_suporte_hw = False
            try:
                apple_pronto = bool(classe_apple().esta_disponivel())
                apple_suporte_hw = bool(suporta_reconhecimento_offline_macos("pt"))
            except Exception:
                pass

            whisper_pronto = False
            binario_ok = False
            binario_detalhe = ""
            modelos_encontrados: list[str] = []
            try:
                whisper_inst = classe_whisper()
                whisper_pronto = bool(whisper_inst.esta_disponivel())
                if whisper_pronto:
                    binario_ok, binario_detalhe = verificar_binario_operacional()
                    modelos_encontrados = [n for n, _p in listar_modelos_locais_disponiveis()]
                    if not binario_ok:
                        whisper_pronto = False
            except Exception as erro_wh:
                binario_detalhe = str(erro_wh)

            sensevoice_pronto = False
            try:
                sensevoice_pronto = bool(classe_sensevoice().esta_disponivel())
            except Exception:
                pass

            local_ok = apple_pronto or whisper_pronto or sensevoice_pronto
            partes: list[str] = []
            if whisper_pronto:
                nomes_curtos = ", ".join(
                    m.removeprefix("ggml-").removesuffix(".bin") for m in modelos_encontrados
                )
                partes.append(f"whisper.cpp OK [{nomes_curtos}]")
            if apple_pronto:
                partes.append("Apple Speech offline OK")
            elif apple_suporte_hw:
                partes.append("Apple Speech suportado (aguardando permissão)")
            if sensevoice_pronto:
                partes.append("SenseVoice OK")
            if not partes:
                partes.append(binario_detalhe or "Nenhum transcritor local operacional")

            return {
                "ok": bool(local_ok),
                "apple_speech_pronto": apple_pronto,
                "apple_speech_suporte_offline": apple_suporte_hw,
                "whisper_local_pronto": whisper_pronto,
                "whisper_binario_ok": binario_ok,
                "modelos_locais": modelos_encontrados,
                "sensevoice_pronto": sensevoice_pronto,
                "detalhe": " | ".join(partes),
            }
        except Exception as erro:
            return {
                "ok": False,
                "apple_speech_pronto": False,
                "whisper_local_pronto": False,
                "modelos_locais": [],
                "detalhe": f"Erro ao validar contingência STT local: {erro}",
            }

    def _verificar_roteador_byok_e_molho(self) -> dict:
        """Valida integridade do roteador BYOK nos escopos `stt` e `llm`, escada e quarentena permanente."""
        try:
            resumo = roteador_chaves_groq.obter_resumo(escopo="stt")
            resumo_llm = resumo.get("resumo_llm") or {}
            degraus = list(resumo.get("degraus_molho_minutos") or [])
            degraus_validos = len(degraus) >= 1 and all(int(d) >= 1 for d in degraus)
            chaves_lista = resumo.get("chaves") or []
            # Garante que nenhuma chave expõe valor bruto no resumo e que escopos STT/LLM existem
            mascaramento_ok = all(
                "••••" in str(c.get("chave_mascarada", ""))
                and "chave_api" not in c
                and isinstance(c.get("escopos"), dict)
                and "stt" in c["escopos"]
                and "llm" in c["escopos"]
                for c in chaves_lista
            )
            escopos_isolados_ok = isinstance(resumo.get("resumo_stt"), dict) and isinstance(resumo_llm, dict)
            modo = resumo.get("modo_roteamento", "roteamento_byok")
            ativas = int(resumo.get("chaves_ativas", 0))
            prontas_stt = int(resumo.get("chaves_disponiveis", 0))
            molho_stt = int(resumo.get("chaves_em_molho", 0))
            perm_stt = int(resumo.get("chaves_quarentena_permanente", 0))
            prontas_llm = int(resumo_llm.get("chaves_disponiveis", 0))
            molho_llm = int(resumo_llm.get("chaves_em_molho", 0))
            persistentes = int(resumo.get("chaves_falha_persistente", 0))

            ok = degraus_validos and mascaramento_ok and escopos_isolados_ok
            detalhe = (
                f"Modo={'BYOK' if modo == 'roteamento_byok' else 'Conta Única'} | "
                f"STT {prontas_stt}/{ativas} pronta(s) ({molho_stt} molho, {perm_stt} perm.) | "
                f"LLM {prontas_llm}/{ativas} pronta(s) ({molho_llm} molho) | "
                f"Escada={'/'.join(str(d) + 'm' for d in degraus)}→Perm"
                + (f" | {persistentes} alerta(s)" if persistentes > 0 else "")
            )
            return {
                "ok": bool(ok),
                "modo_roteamento": modo,
                "chaves_ativas": ativas,
                "chaves_disponiveis": prontas_stt,
                "chaves_em_molho": molho_stt,
                "chaves_quarentena_permanente": perm_stt,
                "llm_chaves_disponiveis": prontas_llm,
                "llm_chaves_em_molho": molho_llm,
                "chaves_falha_persistente": persistentes,
                "degraus_molho_minutos": degraus,
                "escopos_isolados_ok": escopos_isolados_ok,
                "mascaramento_ok": mascaramento_ok,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "detalhe": f"Erro ao validar roteador BYOK Groq: {erro}",
            }

    def _verificar_pipeline_streaming_e_toasts(self) -> dict:
        """Executa autoteste leve em memória do overlap ±1s de streaming e da paleta semáforo dos toasts."""
        try:
            from floating_overlay import calcular_cor_progresso_toast
            from transcriber import extrair_delta_sobreposto

            funcao_config = (
                obter_configuracoes
                if obter_configuracoes is not _REF_INICIAL_OBTER_CONFIGURACOES
                else config.obter_configuracoes
            )
            cfg = funcao_config()

            mesclado, delta = extrair_delta_sobreposto(
                "Estamos testando a primeira fatia de trinta segundos",
                "de trinta segundos e agora vem a segunda parte.",
            )
            sobreposicao_ok = (
                delta == "e agora vem a segunda parte."
                and mesclado.count("trinta segundos") == 1
            )

            cor_verde = calcular_cor_progresso_toast(0.15, "semaforo")
            cor_amarela = calcular_cor_progresso_toast(0.50, "semaforo")
            cor_vermelha = calcular_cor_progresso_toast(0.85, "semaforo")
            semaforo_ok = (
                cor_verde[1] > cor_verde[0]
                and cor_amarela[0] > 0.8 and cor_amarela[1] > 0.5
                and cor_vermelha[0] > cor_vermelha[1] * 2.0
            )

            fatias_coerentes = (
                cfg.duracao_fatia_segundos is not None
                and int(cfg.duracao_fatia_segundos) >= 5
                and cfg.inicio_fatias_segundos is not None
                and int(cfg.inicio_fatias_segundos) >= 5
                and cfg.sobreposicao_fatia_segundos is not None
                and float(cfg.sobreposicao_fatia_segundos) >= 0.0
            )

            tudo_ok = sobreposicao_ok and semaforo_ok and fatias_coerentes
            detalhe = (
                f"Streaming={'Ativo' if cfg.transcricao_progressiva_ativa else 'Desligado'} | "
                f"Inserção={'Progressiva' if cfg.insercao_progressiva_ativa else 'Final'} | "
                f"Recuperação={cfg.formato_notificacao_recuperacao} | "
                f"Sobreposição={'OK' if sobreposicao_ok else 'Falha'} | "
                f"Semáforo={'OK' if semaforo_ok else 'Falha'}"
            )
            return {
                "ok": bool(tudo_ok),
                "overlap_ok": sobreposicao_ok,
                "semaforo_ok": semaforo_ok,
                "fatias_coerentes": fatias_coerentes,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "detalhe": f"Erro no autoteste de streaming e toasts: {erro}",
            }

    def _verificar_seguranca_local_e_segredos(self) -> dict:
        """Verifica postura de segurança local no boot: bind loopback, porta, chmod 0600 e zero segredos."""
        try:
            funcao_config = (
                obter_configuracoes
                if obter_configuracoes is not _REF_INICIAL_OBTER_CONFIGURACOES
                else config.obter_configuracoes
            )
            cfg = funcao_config()

            host_atual = str(cfg.endereco_host or "127.0.0.1").strip().lower()
            vinculo_local_ok = host_atual in ("127.0.0.1", "localhost", "::1")
            porta_valida_ok = 1024 <= int(cfg.porta or 0) <= 65535

            caminho_cofre = roteador_chaves_groq._caminho_cofre()
            caminho_estado = roteador_chaves_groq._caminho_estado()
            caminho_cofre_decisao = config.DIRETORIO_BASE_APP / "cofre_decisao.json"
            caminho_notificacoes = config.DIRETORIO_BASE_APP / "notificacoes.json"
            try:
                from registrador_logs import obter_caminho_arquivo_log

                caminho_log = obter_caminho_arquivo_log()
            except Exception:
                caminho_log = config.DIRETORIO_BASE_APP / "logs" / "aplicativo.log"

            permissao_cofre_ok = verificar_permissao_restrita(caminho_cofre)
            permissao_estado_ok = verificar_permissao_restrita(caminho_estado)
            permissao_decisao_ok = verificar_permissao_restrita(caminho_cofre_decisao)
            permissao_notif_ok = verificar_permissao_restrita(caminho_notificacoes)
            permissao_log_ok = verificar_permissao_restrita(caminho_log)
            permissao_config_ok = verificar_permissao_restrita(config.ARQUIVO_CONFIGURACOES)
            permissao_banco_ok = verificar_permissao_restrita(config.ARQUIVO_BANCO_HISTORICO)

            # Garante que settings.json não armazena nenhuma chave Groq ou Gemini em texto plano
            configuracoes_sem_segredo = True
            caminho_configuracoes = config.ARQUIVO_CONFIGURACOES
            if caminho_configuracoes.exists():
                try:
                    texto_configuracoes = caminho_configuracoes.read_text(encoding="utf-8", errors="ignore")
                    if "gsk_" in texto_configuracoes or "AIza" in texto_configuracoes or "AQ." in texto_configuracoes:
                        configuracoes_sem_segredo = False
                except Exception:
                    pass

            todas_permissoes_ok = (
                permissao_cofre_ok
                and permissao_estado_ok
                and permissao_decisao_ok
                and permissao_notif_ok
                and permissao_log_ok
                and permissao_config_ok
                and permissao_banco_ok
            )
            ok_seg = (
                vinculo_local_ok
                and porta_valida_ok
                and todas_permissoes_ok
                and configuracoes_sem_segredo
            )
            detalhe = (
                f"Host={host_atual}:{cfg.porta} ({'Loopback OK' if (vinculo_local_ok and porta_valida_ok) else 'Inválido!'}) | "
                f"Cofre0600={'OK' if todas_permissoes_ok else 'Permissivo'} | "
                f"ConfigLimpa={'OK' if configuracoes_sem_segredo else 'Chave detectada!'}"
            )
            return {
                "ok": bool(ok_seg),
                "bind_loopback_ok": vinculo_local_ok,
                "porta_valida_ok": porta_valida_ok,
                "permissao_cofre_ok": permissao_cofre_ok,
                "permissao_estado_ok": permissao_estado_ok,
                "permissao_decisao_ok": permissao_decisao_ok,
                "permissao_notif_ok": permissao_notif_ok,
                "permissao_log_ok": permissao_log_ok,
                "permissao_config_ok": permissao_config_ok,
                "permissao_banco_ok": permissao_banco_ok,
                "settings_sem_segredo": configuracoes_sem_segredo,
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": False,
                "detalhe": f"Erro ao verificar segurança local: {erro}",
            }

    def _verificar_guarda_costas_laya_e_decisao(self) -> dict:
        """Verifica o consumo em repouso do `laya-worker` (:8323) e o estado do cofre de decisão."""
        try:
            from trabalhador_laya_local import verificar_saude_laya_repouso
            from verificador_continuidade import obter_status_cofre_decisao

            saude_laya = verificar_saude_laya_repouso(timeout_segundos=0.5)
            status_dec = obter_status_cofre_decisao()
            # Alerta de consumo ocioso do serviço externo :8323 vai para o sininho sem reprovar o boot do app
            detalhe = (
                f"Modo={status_dec.get('modo_ativo')} "
                f"({status_dec.get('modelo_primario')}, chave={'OK' if status_dec.get('chave_configurada') else 'Ausente'}) | "
                f"{saude_laya.get('detalhe', '')}"
            )
            return {
                "ok": True,
                "laya": saude_laya,
                "decisao": status_dec,
                "alerta_consumo_ocioso": bool(saude_laya.get("alerta_consumo_ocioso", False)),
                "detalhe": detalhe,
            }
        except Exception as erro:
            return {
                "ok": True,
                "alerta_consumo_ocioso": False,
                "detalhe": f"Verificação auxiliar Laya/Decisão ignorada: {erro}",
            }

    def executar_autoteste(
        self,
        servico_voz_ref=None,
        recarregar_audio: bool = True,
        executar_teste_gravacao: bool = True,
    ) -> dict:
        """Executa as etapas rigorosas de diagnóstico de inicialização sem propagar exceções."""
        inicio = time.perf_counter()

        etapas = {
            "armazenamento_banco": self._verificar_armazenamento_banco(),
            "chaves_provedores": self._verificar_chaves_provedores(),
            "permissoes_macos": self._verificar_permissoes_macos(),
            "subsistema_audio": self._verificar_subsistema_audio(recarregar_audio),
            "escutador_atalho": self._verificar_escutador_atalho(servico_voz_ref),
            "gravacao_real_teste": self._verificar_gravacao_real_teste(executar_teste_gravacao),
            "contingencia_stt_local": self._verificar_contingencia_stt_local(),
            "roteador_byok_e_molho": self._verificar_roteador_byok_e_molho(),
            "pipeline_streaming_e_toasts": self._verificar_pipeline_streaming_e_toasts(),
            "seguranca_local_e_segredos": self._verificar_seguranca_local_e_segredos(),
            "verificador_continuidade_e_laya": self._verificar_guarda_costas_laya_e_decisao(),
        }

        duracao_ms = max(0, int((time.perf_counter() - inicio) * 1000))
        ok_geral = all(bool(dados_etapa.get("ok", False)) for dados_etapa in etapas.values())

        relatorio = {
            "ok": ok_geral,
            "executado_em": datetime.datetime.now().astimezone().isoformat(),
            "duracao_ms": duracao_ms,
            "tentativas_bateria": 1,
            "reparo_aplicado": False,
            "etapas": etapas,
        }
        try:
            from registrador_logs import registrar_evento

            falhas = [nome for nome, info in etapas.items() if not info.get("ok")]
            registrar_evento(
                "autoteste",
                "bateria_11_etapas",
                "Bateria de inicialização executada",
                nivel="INFO" if ok_geral else "WARNING",
                ok=ok_geral,
                duracao_ms=duracao_ms,
                falhas=",".join(falhas) if falhas else "nenhuma",
            )
        except Exception:
            pass
        self._ultimo_relatorio = relatorio
        return relatorio

    def executar_autoteste_com_auto_reparo(
        self,
        servico_voz_ref=None,
        recarregar_audio: bool = True,
        executar_teste_gravacao: bool = True,
    ) -> dict:
        """
        Executa a bateria completa de 10 testes; se houver falha reparável (áudio, captura
        real, escutador global ou permissão relaxada no cofre), aplica auto-reparo e roda novamente.
        """
        try:
            relatorio = self.executar_autoteste(
                servico_voz_ref=servico_voz_ref,
                recarregar_audio=recarregar_audio,
                executar_teste_gravacao=executar_teste_gravacao,
            )
        except TypeError:
            relatorio = self.executar_autoteste(
                servico_voz_ref=servico_voz_ref,
                recarregar_audio=recarregar_audio,
            )
        if relatorio.get("ok"):
            return relatorio

        etapas = relatorio.get("etapas") or {}
        falha_reparavel = any(
            not bool((etapas.get(chave) or {}).get("ok", True))
            for chave in (
                "subsistema_audio",
                "gravacao_real_teste",
                "escutador_atalho",
                "seguranca_local_e_segredos",
            )
        )
        if not falha_reparavel:
            return relatorio

        # Auto-reparo de segurança: força loopback e permissões 0600 em cofres/estado/config/notificações/log
        try:
            cfg_atual = config.obter_configuracoes()
            if str(cfg_atual.endereco_host or "").strip().lower() not in ("127.0.0.1", "localhost", "::1"):
                config.atualizar_configuracoes({"host": "127.0.0.1"})
            aplicar_permissao_restrita(roteador_chaves_groq._caminho_cofre())
            aplicar_permissao_restrita(roteador_chaves_groq._caminho_estado())
            aplicar_permissao_restrita(config.DIRETORIO_BASE_APP / "cofre_decisao.json")
            aplicar_permissao_restrita(config.DIRETORIO_BASE_APP / "notificacoes.json")
            try:
                from registrador_logs import obter_caminho_arquivo_log

                aplicar_permissao_restrita(obter_caminho_arquivo_log())
            except Exception:
                pass
            aplicar_permissao_restrita(config.ARQUIVO_CONFIGURACOES)
            aplicar_permissao_restrita(config.ARQUIVO_BANCO_HISTORICO)
        except Exception:
            pass

        # Aplica auto-reparo em quente: recarrega PortAudio e recria o listener global
        try:
            instancia_gravador = (
                gravador
                if gravador is not _REF_INICIAL_GRAVADOR
                else modulo_gravador.gravador
            )
            if not bool(instancia_gravador.esta_gravando):
                instancia_gravador.recarregar_dispositivos()
        except Exception:
            pass

        if servico_voz_ref is not None:
            try:
                if hasattr(servico_voz_ref, "forcar_recriacao_escutador"):
                    servico_voz_ref.forcar_recriacao_escutador()
                else:
                    servico_voz_ref.iniciar_escuta()
            except Exception:
                pass

        time.sleep(0.25)
        relatorio_retentativa = self.executar_autoteste(
            servico_voz_ref=servico_voz_ref,
            recarregar_audio=True,
            executar_teste_gravacao=executar_teste_gravacao,
        )
        relatorio_retentativa["tentativas_bateria"] = 2
        relatorio_retentativa["reparo_aplicado"] = True
        self._ultimo_relatorio = relatorio_retentativa
        return relatorio_retentativa

    def obter_ultimo_relatorio(self) -> Optional[dict]:
        """Retorna o relatório do último autoteste executado, ou `None` se ainda não rodou."""
        return self._ultimo_relatorio


protocolo_inicializacao = ProtocoloInicializacao()
