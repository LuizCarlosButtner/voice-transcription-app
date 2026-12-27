"""Pacote de provedores de transcrição de fala em texto (STT)."""

from providers.apple_speech import ProvedorAppleSpeech
from providers.base import ProvedorBaseSTT
from providers.groq import ProvedorGroqSTT
from providers.sensevoice import ProvedorSenseVoice
from providers.whisper_local import ProvedorWhisperLocal

__all__ = [
    "ProvedorBaseSTT",
    "ProvedorGroqSTT",
    "ProvedorAppleSpeech",
    "ProvedorWhisperLocal",
    "ProvedorSenseVoice",
]
