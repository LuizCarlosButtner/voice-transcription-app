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
    Executa a bateria rigorosa de diagnóstico (7 etapas) na inicialização e após
    auto-reinícios, incluindo gravação real curta (1–2s), validação de STT local
    e auto-reparo com re-execução completa da mesma bateria.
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
            chave_groq_presente = bool(funcao_chave())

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

            partes_detalhe = [
                f"Groq={'OK' if chave_groq_presente else 'Ausente'}",
                f"AppleSpeech={'OK' if apple_speech_disponivel else 'Off/Pendente'}",
                f"WhisperLocal={'OK (' + str(len(modelos_locais)) + ')' if whisper_local_disponivel else 'Ausente'}",
                f"OGG={'OK' if ogg_disponivel else 'Fallback WAV'}",
            ]
            return {
                "ok": bool(provedor_ok),
                "provedor_primario": configuracoes.provedor,
                "groq_configurado": chave_groq_presente,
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

    def executar_autoteste(
        self,
        servico_voz_ref=None,
        recarregar_audio: bool = True,
        executar_teste_gravacao: bool = True,
    ) -> dict:
        """Executa as 7 etapas rigorosas de diagnóstico de inicialização sem propagar exceções."""
        inicio = time.perf_counter()

        etapas = {
            "armazenamento_banco": self._verificar_armazenamento_banco(),
            "chaves_provedores": self._verificar_chaves_provedores(),
            "permissoes_macos": self._verificar_permissoes_macos(),
            "subsistema_audio": self._verificar_subsistema_audio(recarregar_audio),
            "escutador_atalho": self._verificar_escutador_atalho(servico_voz_ref),
            "gravacao_real_teste": self._verificar_gravacao_real_teste(executar_teste_gravacao),
            "contingencia_stt_local": self._verificar_contingencia_stt_local(),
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
        self._ultimo_relatorio = relatorio
        return relatorio

    def executar_autoteste_com_auto_reparo(
        self,
        servico_voz_ref=None,
        recarregar_audio: bool = True,
        executar_teste_gravacao: bool = True,
    ) -> dict:
        """
        Executa a bateria completa de 7 testes; se houver falha reparável (áudio, captura
        real ou escutador global), aplica auto-reparo e roda a mesma bateria novamente.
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
            for chave in ("subsistema_audio", "gravacao_real_teste", "escutador_atalho")
        )
        if not falha_reparavel:
            return relatorio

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
        relatorio_retry = self.executar_autoteste(
            servico_voz_ref=servico_voz_ref,
            recarregar_audio=True,
            executar_teste_gravacao=executar_teste_gravacao,
        )
        relatorio_retry["tentativas_bateria"] = 2
        relatorio_retry["reparo_aplicado"] = True
        self._ultimo_relatorio = relatorio_retry
        return relatorio_retry

    def obter_ultimo_relatorio(self) -> Optional[dict]:
        """Retorna o relatório do último autoteste executado, ou `None` se ainda não rodou."""
        return self._ultimo_relatorio


protocolo_inicializacao = ProtocoloInicializacao()
