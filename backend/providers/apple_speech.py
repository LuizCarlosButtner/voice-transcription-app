"""Provedor local de transcrição offline usando Speech.framework nativo do macOS (SFSpeechRecognizer)."""

import asyncio
import os
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

from providers.base import ProvedorBaseSTT

MAPA_LOCALES_MACOS: dict[str, str] = {
    "pt": "pt-BR",
    "pt-br": "pt-BR",
    "pt_br": "pt-BR",
    "en": "en-US",
    "en-us": "en-US",
    "es": "es-ES",
    "fr": "fr-FR",
}

TEMPO_LIMITE_APPLE_SPEECH_SEGUNDOS = 45.0
EXTENSOES_NATIVAS_COREAUDIO = {".wav", ".m4a", ".mp4", ".caf", ".aiff", ".mp3"}


def _carregar_framework_fala() -> Optional[Any]:
    """Carrega dinamicamente o Speech.framework do macOS e retorna a classe SFSpeechRecognizer."""
    try:
        import objc
        from Foundation import NSBundle

        pacote = NSBundle.bundleWithPath_("/System/Library/Frameworks/Speech.framework")
        if pacote is None or not pacote.load():
            return None
        return objc.lookUpClass("SFSpeechRecognizer")
    except Exception:
        return None


def _resolver_locale_macos(idioma: str = "pt") -> str:
    """Converte o código de idioma curto para o identificador regional aceito pelo macOS."""
    chave = (idioma or "pt").strip().lower()
    return MAPA_LOCALES_MACOS.get(chave, "pt-BR")


def obter_status_reconhecimento_fala_macos() -> str:
    """Consulta o status de autorização de Reconhecimento de Fala no macOS."""
    classe_reconhecedor = _carregar_framework_fala()
    if classe_reconhecedor is None:
        return "Unavailable"
    try:
        codigo = int(classe_reconhecedor.authorizationStatus())
        mapeamento = {
            0: "NotDetermined",
            1: "Denied",
            2: "Restricted",
            3: "Authorized",
        }
        return mapeamento.get(codigo, "Unknown")
    except Exception:
        return "Unavailable"


def solicitar_permissao_reconhecimento_fala_macos() -> None:
    """Dispara de forma segura a solicitação única de permissão de Reconhecimento de Fala."""
    classe_reconhecedor = _carregar_framework_fala()
    if classe_reconhecedor is None:
        return
    try:
        def _ao_responder(_status) -> None:
            pass

        classe_reconhecedor.requestAuthorization_(_ao_responder)
    except Exception:
        pass


def suporta_reconhecimento_offline_macos(idioma: str = "pt") -> bool:
    """Verifica se o macOS possui modelo offline (on-device) disponível para o idioma."""
    classe_reconhecedor = _carregar_framework_fala()
    if classe_reconhecedor is None:
        return False
    try:
        from Foundation import NSLocale

        identificador = _resolver_locale_macos(idioma)
        localidade = NSLocale.alloc().initWithLocaleIdentifier_(identificador)
        reconhecedor = classe_reconhecedor.alloc().initWithLocale_(localidade)
        if reconhecedor is None:
            return False
        disponivel = bool(reconhecedor.isAvailable())
        suporta_local = bool(reconhecedor.supportsOnDeviceRecognition())
        return disponivel and suporta_local
    except Exception:
        return False


def _converter_para_wav_temporario(caminho_audio: Path) -> tuple[Path, bool]:
    """
    Converte arquivos OGG/OPUS (ou outros não nativos) para WAV PCM 16-bit temporário,
    pois o SFSpeechURLRecognitionRequest depende do decodificador CoreAudio.
    """
    extensao = caminho_audio.suffix.lower()
    if extensao in EXTENSOES_NATIVAS_COREAUDIO:
        return caminho_audio, False

    import numpy as np
    import soundfile as sf

    amostras, taxa_amostragem = sf.read(str(caminho_audio), dtype="float32", always_2d=False)
    if getattr(amostras, "ndim", 1) > 1:
        amostras = np.mean(amostras, axis=1)

    pcm16 = (np.clip(amostras, -1.0, 1.0) * 32767.0).astype(np.int16)
    descritor, nome_wav = tempfile.mkstemp(prefix="vt_apple_stt_", suffix=".wav")
    os.close(descritor)
    caminho_wav = Path(nome_wav)

    with wave.open(str(caminho_wav), "wb") as arquivo_wav:
        arquivo_wav.setnchannels(1)
        arquivo_wav.setsampwidth(2)
        arquivo_wav.setframerate(int(taxa_amostragem or 16000))
        arquivo_wav.writeframes(pcm16.tobytes())

    return caminho_wav, True


class ProvedorAppleSpeech(ProvedorBaseSTT):
    """Executa transcrição 100% offline no dispositivo via SFSpeechRecognizer do macOS."""

    def __init__(self, tempo_limite_segundos: float = TEMPO_LIMITE_APPLE_SPEECH_SEGUNDOS) -> None:
        self._tempo_limite_segundos = float(tempo_limite_segundos)

    @property
    def nome(self) -> str:
        return "apple_speech"

    def esta_disponivel(self, idioma: str = "pt") -> bool:
        """Retorna True apenas quando autorizado e com suporte on-device ativo no macOS."""
        status = obter_status_reconhecimento_fala_macos()
        if status != "Authorized":
            return False
        return suporta_reconhecimento_offline_macos(idioma=idioma)

    def _executar_reconhecimento_sincrono(self, caminho_audio: Path, idioma: str) -> dict[str, Any]:
        """Executa a tarefa nativa SFSpeechURLRecognitionRequest com timeout controlado."""
        inicio = time.time()
        classe_reconhecedor = _carregar_framework_fala()
        if classe_reconhecedor is None:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": int((time.time() - inicio) * 1000),
                "error": "Speech.framework indisponível neste macOS",
            }

        caminho_processamento: Optional[Path] = None
        precisa_apagar_tmp = False

        try:
            import objc
            from Foundation import NSLocale, NSURL

            classe_requisicao = objc.lookUpClass("SFSpeechURLRecognitionRequest")
            identificador = _resolver_locale_macos(idioma)
            localidade = NSLocale.alloc().initWithLocaleIdentifier_(identificador)
            reconhecedor = classe_reconhecedor.alloc().initWithLocale_(localidade)
            if reconhecedor is None or not bool(reconhecedor.isAvailable()):
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": int((time.time() - inicio) * 1000),
                    "error": f"SFSpeechRecognizer indisponível para {identificador}",
                }
            if not bool(reconhecedor.supportsOnDeviceRecognition()):
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": int((time.time() - inicio) * 1000),
                    "error": f"Reconhecimento offline indisponível para {identificador}",
                }

            caminho_processamento, precisa_apagar_tmp = _converter_para_wav_temporario(caminho_audio)
            url_arquivo = NSURL.fileURLWithPath_(str(caminho_processamento))
            requisicao = classe_requisicao.alloc().initWithURL_(url_arquivo)
            requisicao.setRequiresOnDeviceRecognition_(True)
            requisicao.setShouldReportPartialResults_(False)
            if hasattr(requisicao, "setAddsPunctuation_"):
                requisicao.setAddsPunctuation_(True)

            evento_concluido = threading.Event()
            estado_resultado: dict[str, Any] = {
                "texto": "",
                "erro": None,
                "finalizado": False,
            }

            def _ao_finalizar_reconhecimento(resultado, erro) -> None:
                if erro is not None:
                    estado_resultado["erro"] = str(erro)
                    estado_resultado["finalizado"] = True
                    evento_concluido.set()
                    return
                if resultado is not None:
                    melhor = resultado.bestTranscription()
                    if melhor is not None:
                        estado_resultado["texto"] = str(melhor.formattedString() or "").strip()
                    if bool(resultado.isFinal()):
                        estado_resultado["finalizado"] = True
                        evento_concluido.set()

            tarefa = reconhecedor.recognitionTaskWithRequest_resultHandler_(
                requisicao,
                _ao_finalizar_reconhecimento,
            )

            concluiu = evento_concluido.wait(timeout=self._tempo_limite_segundos)
            if not concluiu:
                try:
                    if tarefa is not None:
                        tarefa.cancel()
                except Exception:
                    pass
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": int((time.time() - inicio) * 1000),
                    "error": f"Tempo limite excedido no Apple Speech offline ({int(self._tempo_limite_segundos)}s)",
                }

            tempo_ms = int((time.time() - inicio) * 1000)
            if estado_resultado["erro"]:
                return {
                    "ok": False,
                    "text": "",
                    "provider": self.nome,
                    "took_ms": tempo_ms,
                    "error": f"Erro no Apple Speech offline: {estado_resultado['erro']}",
                }

            return {
                "ok": True,
                "text": estado_resultado["texto"],
                "provider": self.nome,
                "took_ms": tempo_ms,
                "error": None,
            }
        except Exception as erro:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": int((time.time() - inicio) * 1000),
                "error": f"Exceção no Apple Speech offline: {erro}",
            }
        finally:
            if precisa_apagar_tmp and caminho_processamento is not None:
                try:
                    caminho_processamento.unlink(missing_ok=True)
                except Exception:
                    pass

    async def transcrever(self, caminho_audio: Path, idioma: str = "pt") -> dict[str, Any]:
        """Transcreve localmente via Speech.framework ou retorna erro claro se não autorizado."""
        caminho = Path(caminho_audio)
        status = obter_status_reconhecimento_fala_macos()
        if status != "Authorized":
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "indisponivel": True,
                "error": f"Permissão de Reconhecimento de Fala no macOS: {status}",
            }

        if not caminho.exists() or caminho.stat().st_size == 0:
            return {
                "ok": False,
                "text": "",
                "provider": self.nome,
                "took_ms": 0,
                "error": f"Arquivo de áudio inexistente ou vazio: {caminho}",
            }

        return await asyncio.to_thread(self._executar_reconhecimento_sincrono, caminho, idioma)
