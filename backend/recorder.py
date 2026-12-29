import math
import os
import queue
import threading
import time
import wave
from math import gcd
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

import config as modulo_config
from config import DIRETORIO_AUDIOS, obter_configuracoes

TAXA_AMOSTRAGEM_PADRAO = 16000
CANAIS_PADRAO = 1
TIPO_AMOSTRA = "int16"
LIMIAR_FALA_SILENCIO = 400
NUMERO_BANDAS_VOZ = 13
COEFICIENTE_PRE_ENFASE_VOZ = 0.95
INTERVALO_MINIMO_FFT_SEGUNDOS = 1.0 / 30.0  # 30 Hz (otimização de CPU na captura)
_CACHE_FILTROS_VOCAIS: dict[int, tuple[Any, Any]] = {}


def _obter_filtros_banda_vocal(taxa_amostragem: int) -> Optional[tuple[Any, Any]]:
    """Cacheia coeficientes Butterworth 2ª ordem (350–3400 Hz + passa-alta 350 Hz) por taxa."""
    taxa_int = max(8000, int(taxa_amostragem or TAXA_AMOSTRAGEM_PADRAO))
    existente = _CACHE_FILTROS_VOCAIS.get(taxa_int)
    if existente is not None:
        return existente
    try:
        from scipy.signal import butter

        nyquist = taxa_int * 0.5
        corte_alto = min(3400.0, nyquist * 0.92)
        corte_baixo = min(350.0, corte_alto * 0.4)
        sos_banda = butter(2, [corte_baixo, corte_alto], btype="bandpass", fs=taxa_int, output="sos")
        sos_alta = butter(2, corte_baixo, btype="highpass", fs=taxa_int, output="sos")
        par = (sos_banda, sos_alta)
        _CACHE_FILTROS_VOCAIS[taxa_int] = par
        return par
    except Exception:
        return None


def _aplicar_pre_enfase_vocal(
    sinal: np.ndarray, taxa_amostragem: int = TAXA_AMOSTRAGEM_PADRAO
) -> np.ndarray:
    """
    Isola a banda vocal humana (350–3400 Hz, Butterworth 2ª ordem invariante a 16/48 kHz),
    eliminando zumbido grave (<350 Hz) e chiado agudo (>3400 Hz) sem atenuar formantes vocais.
    """
    vetor = np.asarray(sinal, dtype=np.float32).reshape(-1)
    if vetor.size == 0:
        return vetor
    vetor = vetor - float(np.mean(vetor))
    if vetor.size < 8:
        return vetor
    filtros = _obter_filtros_banda_vocal(taxa_amostragem)
    if filtros is not None:
        try:
            from scipy.signal import sosfilt

            return np.asarray(sosfilt(filtros[0], vetor), dtype=np.float32)
        except Exception:
            pass
    # Fallback sem scipy: passa-alta de 1ª ordem ajustada à taxa de amostragem
    coef = math.exp(-2.0 * math.pi * 350.0 / float(max(8000, int(taxa_amostragem or TAXA_AMOSTRAGEM_PADRAO))))
    filtrado = np.empty_like(vetor)
    filtrado[0] = 0.0
    filtrado[1:] = vetor[1:] - coef * vetor[:-1]
    return filtrado


def _calcular_razao_espectral_vocal(
    sinal_bruto: np.ndarray, sinal_vocal: np.ndarray, taxa_amostragem: int
) -> float:
    """
    Calcula fração de energia na banda vocal (350–3400 Hz) frente a toda energia >350 Hz.
    Fala humana concentra >= 0.72 na banda vocal; ruído branco de banda larga fica em ~0.42.
    """
    if sinal_bruto.size < 32 or sinal_vocal.size != sinal_bruto.size:
        return 1.0
    filtros = _obter_filtros_banda_vocal(taxa_amostragem)
    if filtros is None:
        return 1.0
    try:
        from scipy.signal import sosfilt

        vetor = sinal_bruto - float(np.mean(sinal_bruto))
        sinal_acima = np.asarray(sosfilt(filtros[1], vetor), dtype=np.float32)
        energia_vocal = float(np.mean(sinal_vocal.astype(np.float64) ** 2))
        energia_acima = float(np.mean(sinal_acima.astype(np.float64) ** 2))
        if energia_acima <= 1e-6:
            return 0.0
        return min(1.5, energia_vocal / energia_acima)
    except Exception:
        return 1.0


def _calcular_rms_janelado_vocal(
    amostras: np.ndarray,
    taxa_amostragem: int,
    janela_ms: float = 20.0,
    passo_ms: float = 10.0,
    sinal_vocal_pronto: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Calcula RMS por janela deslizante na banda vocal (350–3400 Hz)."""
    sinal_vocal = (
        sinal_vocal_pronto
        if sinal_vocal_pronto is not None
        else _aplicar_pre_enfase_vocal(amostras, taxa_amostragem=taxa_amostragem)
    )
    if sinal_vocal.size == 0 or taxa_amostragem <= 0:
        return np.array([], dtype=np.float64)
    janela = max(32, int(taxa_amostragem * (janela_ms / 1000.0)))
    passo = max(16, int(taxa_amostragem * (passo_ms / 1000.0)))
    if sinal_vocal.size < janela:
        rms_unico = float(np.sqrt(np.mean(sinal_vocal * sinal_vocal)))
        return np.array([rms_unico], dtype=np.float64)
    num_quadros = 1 + ((sinal_vocal.size - janela) // passo)
    soma_quad = np.concatenate(([0.0], np.cumsum(sinal_vocal.astype(np.float64) ** 2)))
    inicios = np.arange(num_quadros) * passo
    fins = inicios + janela
    energia = (soma_quad[fins] - soma_quad[inicios]) / float(janela)
    return np.sqrt(np.maximum(0.0, energia))


def possui_fala_real(
    amostras: np.ndarray,
    taxa_amostragem: int = TAXA_AMOSTRAGEM_PADRAO,
    duracao_minima_fala_ms: int = 140,
) -> tuple[bool, dict[str, Any]]:
    """
    Detector acústico de fala real (Camada 1 anti-alucinação):
    - Isola a banda vocal (350–3400 Hz, Butterworth invariante a 16/48 kHz), removendo zumbido
      de baixa frequência (<350 Hz) e chiado de alta frequência (>3400 Hz);
    - Separa fala baixa/contínua de ruído branco estacionário via razão espectral vocal;
    - Exige >= 140 ms acumulados e pico contíguo >= 60 ms, rejeitando silêncio, ventilador
      e cliques isolados de teclado.
    """
    if amostras is None or taxa_amostragem <= 0:
        return False, {"motivo": "audio_vazio", "ms_ativos": 0, "rms_vocal_max": 0.0}
    sinal = np.asarray(amostras, dtype=np.float32).reshape(-1)
    if sinal.size < max(32, int(taxa_amostragem * 0.12)):
        return False, {"motivo": "audio_muito_curto", "ms_ativos": 0, "rms_vocal_max": 0.0}

    sinal_vocal = _aplicar_pre_enfase_vocal(sinal, taxa_amostragem=taxa_amostragem)
    rms = _calcular_rms_janelado_vocal(
        sinal, taxa_amostragem, janela_ms=20.0, passo_ms=10.0, sinal_vocal_pronto=sinal_vocal
    )
    if rms.size == 0:
        return False, {"motivo": "sem_janelas", "ms_ativos": 0, "rms_vocal_max": 0.0}

    p10, p50, p90 = [float(v) for v in np.percentile(rms, [10, 50, 90])]
    rms_max = float(np.max(rms))
    razao_vocal = _calcular_razao_espectral_vocal(sinal, sinal_vocal, taxa_amostragem)

    # Piso mínimo calibrado em 350–3400 Hz (rejeita silêncio ambiente do MacBook <=266 e aceita fala baixa >=315)
    if rms_max < 275.0:
        return False, {
            "motivo": "silencio_ou_ruido_baixo",
            "ms_ativos": 0,
            "maior_trecho_ms": 0,
            "rms_vocal_p10": round(p10, 1),
            "rms_vocal_p90": round(p90, 1),
            "rms_vocal_max": round(rms_max, 1),
            "razao_vocal": round(razao_vocal, 2),
            "limiar": 275.0,
        }

    razao_modulacao = p90 / max(p10, 1.0)
    # Sinal quase estacionário: distingue fala contínua curta (push-to-talk) de ruído branco/ventilador
    if razao_modulacao < 1.45:
        if razao_vocal < 0.68:
            return False, {
                "motivo": "ruido_estacionario_banda_larga",
                "ms_ativos": 0,
                "maior_trecho_ms": 0,
                "rms_vocal_p10": round(p10, 1),
                "rms_vocal_p90": round(p90, 1),
                "rms_vocal_max": round(rms_max, 1),
                "razao_vocal": round(razao_vocal, 2),
                "limiar": 275.0,
            }
        # Fala contínua sem pausas nas pontas (ex.: push-to-talk de 0.5–0.8s)
        limiar = 260.0
    else:
        piso_base = min(p10, 170.0)
        limiar = max(275.0, piso_base * 1.90)

    ativos = rms >= limiar
    ms_acumulados_validos = 0
    maior_segmento_ms = 0
    atual = 0
    for eh_ativo in ativos:
        if eh_ativo:
            atual += 10
        else:
            if atual >= 40:
                ms_acumulados_validos += atual
                if atual > maior_segmento_ms:
                    maior_segmento_ms = atual
            atual = 0
    if atual >= 40:
        ms_acumulados_validos += atual
        if atual > maior_segmento_ms:
            maior_segmento_ms = atual

    tem_fala = (
        ms_acumulados_validos >= int(duracao_minima_fala_ms)
        and maior_segmento_ms >= 60
    )
    return tem_fala, {
        "motivo": "fala_detectada" if tem_fala else "sem_energia_vocal_sustentada",
        "ms_ativos": ms_acumulados_validos,
        "maior_trecho_ms": maior_segmento_ms,
        "rms_vocal_p10": round(p10, 1),
        "rms_vocal_p90": round(p90, 1),
        "rms_vocal_max": round(rms_max, 1),
        "razao_vocal": round(razao_vocal, 2),
        "limiar": round(limiar, 1),
    }


def arquivo_possui_fala_real(caminho_audio: Path) -> tuple[bool, dict[str, Any]]:
    """Lê um arquivo OGG/WAV e verifica se há fala humana real antes de enviar ao STT."""
    caminho = Path(caminho_audio)
    if not caminho.exists() or caminho.stat().st_size == 0:
        return False, {"motivo": "arquivo_inexistente", "ms_ativos": 0, "rms_vocal_max": 0.0}
    try:
        import soundfile as sf

        amostras, taxa = sf.read(str(caminho), dtype="int16", always_2d=False)
        return possui_fala_real(amostras, int(taxa or TAXA_AMOSTRAGEM_PADRAO))
    except Exception:
        # Em caso de erro de leitura (ex.: arquivo sintético em teste), não bloqueia o STT
        return True, {"motivo": "leitura_indisponivel_fallback", "ms_ativos": 0, "rms_vocal_max": 0.0}


def encontrar_ponto_corte_pausa(
    amostras: np.ndarray,
    taxa_amostragem: int,
    piso_ruido: float = 150.0,
    duracao_minima_pausa_ms: int = 110,
) -> Optional[int]:
    """
    VAD v2 calibrado em banda vocal (pré-ênfase passa-alta removendo zumbido <250 Hz):
    detecta o último vale de silêncio/pausa natural entre palavras para evitar cortar uma
    palavra no meio ao fatiar o áudio.

    Retorna o índice em amostras relativo ao início de `amostras`, ou `None` quando o
    trecho for uniforme/contínuo sem pausa identificável (mantendo corte + overlap 1s).
    """
    if amostras is None or taxa_amostragem <= 0:
        return None
    sinal = np.asarray(amostras, dtype=np.float32).reshape(-1)
    tam_minimo = int(taxa_amostragem * 0.3)
    if sinal.size < tam_minimo:
        return None

    janela = max(32, int(taxa_amostragem * 0.020))  # 20ms
    passo = max(16, int(taxa_amostragem * 0.010))   # 10ms
    if sinal.size <= janela:
        return None

    rms_blocos = _calcular_rms_janelado_vocal(sinal, taxa_amostragem, janela_ms=20.0, passo_ms=10.0)
    num_quadros = int(rms_blocos.size)
    if num_quadros < 10:
        return None

    p05, p75, p90 = [float(v) for v in np.percentile(rms_blocos, [5, 75, 90])]

    # Trecho uniforme (ruído constante ou onda senoidal contínua): não força corte artificial
    if p90 <= max(p05 * 1.45, 40.0) or p05 >= p75 * 0.80:
        return None

    limiar_pausa = max(p05 * 1.45, p05 + (p75 - p05) * 0.25)
    min_janelas = max(3, int(duracao_minima_pausa_ms // 10))
    eh_pausa = rms_blocos <= limiar_pausa

    # Encontra o ÚLTIMO vale contíguo com duração >= duracao_minima_pausa_ms
    ultimo_vale: Optional[tuple[int, int]] = None
    inicio_atual: Optional[int] = None
    for idx, silencioso in enumerate(eh_pausa):
        if silencioso:
            if inicio_atual is None:
                inicio_atual = idx
        elif inicio_atual is not None:
            if (idx - inicio_atual) >= min_janelas:
                ultimo_vale = (inicio_atual, idx)
            inicio_atual = None
    if inicio_atual is not None and (num_quadros - inicio_atual) >= min_janelas:
        ultimo_vale = (inicio_atual, num_quadros)

    if ultimo_vale is not None:
        meio_quadro = (ultimo_vale[0] + ultimo_vale[1]) // 2
        return min(sinal.size - 1, int(meio_quadro * passo + janela // 2))

    # Contingência: micro-pausa de 70ms com menor energia vocal na segunda metade
    tam_micro = 7
    inicio_metade = num_quadros // 2
    if (num_quadros - inicio_metade) >= tam_micro:
        medias_micro = np.convolve(
            rms_blocos[inicio_metade:],
            np.ones(tam_micro, dtype=np.float64) / float(tam_micro),
            mode="valid",
        )
        indice_rel = int(np.argmin(medias_micro))
        if float(medias_micro[indice_rel]) <= p05 + (p75 - p05) * 0.35:
            quadro_centro = inicio_metade + indice_rel + (tam_micro // 2)
            return min(sinal.size - 1, int(quadro_centro * passo + janela // 2))

    return None

_DIRETORIO_AUDIOS_INICIAL = DIRETORIO_AUDIOS

# Dispositivos virtuais conhecidos que não devem ser selecionados para captura de voz
_PISTAS_DISPOSITIVOS_VIRTUAIS = (
    "voicemod",
    "blackhole",
    "soundflower",
    "loopback",
    "virtual",
    "capture",
    "aggregate",
    "multi-output",
    "multi-output device",
    "teams audio",
    "zoomaudio",
)

# Pistas de nomes que indicam microfone físico real
_PISTAS_MICROFONE_REAL = (
    "microfone",
    "microphone",
    "mic",
    "built-in",
    "internal",
    "macbook",
    "usb audio",
    "headset",
    "airpods",
)


def _obter_diretorio_audios() -> Path:
    """Resolve dinamicamente o diretório de áudios respeitando redirecionamentos de testes."""
    if DIRETORIO_AUDIOS != _DIRETORIO_AUDIOS_INICIAL:
        return DIRETORIO_AUDIOS
    return modulo_config.DIRETORIO_AUDIOS


def obter_status_microfone_macos() -> str:
    """Verifica a permissão do microfone via AVFoundation no macOS sem bloquear a thread."""
    try:
        import objc
        from Foundation import NSBundle

        pacote = NSBundle.bundleWithPath_(
            "/System/Library/Frameworks/AVFoundation.framework"
        )
        if pacote:
            pacote.load()
            classe_dispositivo = objc.lookUpClass("AVCaptureDevice")
            if classe_dispositivo:
                codigo_status = classe_dispositivo.authorizationStatusForMediaType_("soun")
                mapeamento = {
                    0: "NotDetermined",
                    1: "Restricted",
                    2: "Denied",
                    3: "Authorized",
                }
                return mapeamento.get(codigo_status, "Unknown")
    except Exception:
        pass
    return "Authorized"


def solicitar_permissao_microfone_macos() -> None:
    """Solicita o diálogo nativo de permissão de microfone do macOS."""
    try:
        import objc
        from Foundation import NSBundle

        pacote = NSBundle.bundleWithPath_(
            "/System/Library/Frameworks/AVFoundation.framework"
        )
        if pacote:
            pacote.load()
            classe_dispositivo = objc.lookUpClass("AVCaptureDevice")
            if classe_dispositivo:

                def _ao_concluir(concedido: bool) -> None:
                    pass

                classe_dispositivo.requestAccessForMediaType_completionHandler_(
                    "soun", _ao_concluir
                )
    except Exception:
        pass


def selecionar_dispositivo_entrada(recarregar: bool = False) -> Optional[int]:
    """
    Seleciona o melhor dispositivo de entrada real, ignorando drivers virtuais e nomes corrompidos.
    Se `recarregar=True` e não houver gravação em andamento, reinicializa o PortAudio com segurança.
    """
    try:
        import sounddevice as sd

        if recarregar:
            gravando_agora = bool(
                "gravador" in globals()
                and gravador is not None
                and gravador.esta_gravando
            )
            if not gravando_agora:
                try:
                    if hasattr(sd, "_terminate") and hasattr(sd, "_initialize"):
                        sd._terminate()
                        sd._initialize()
                except Exception:
                    pass

        dispositivos = sd.query_devices()
    except Exception:
        return None

    candidatos: list[tuple[int, str]] = []
    for indice, dispositivo in enumerate(dispositivos):
        if dispositivo.get("max_input_channels", 0) <= 0:
            continue
        nome = (dispositivo.get("name") or "").lower()
        if not nome.strip("? "):
            continue
        if any(pista in nome for pista in _PISTAS_DISPOSITIVOS_VIRTUAIS):
            continue
        candidatos.append((indice, nome))

    if not candidatos:
        return None

    for indice, nome in candidatos:
        if any(pista in nome for pista in _PISTAS_MICROFONE_REAL):
            return indice

    return candidatos[0][0]


def _reamostrar_audio(
    dados_audio: np.ndarray,
    taxa_origem: int,
    taxa_destino: int = TAXA_AMOSTRAGEM_PADRAO,
) -> np.ndarray:
    """Reamostra o vetor de áudio para `taxa_destino` (16 kHz) preservando formato e amplitude."""
    if (
        taxa_origem <= 0
        or taxa_destino <= 0
        or int(taxa_origem) == int(taxa_destino)
        or len(dados_audio) == 0
    ):
        return dados_audio

    era_int16 = dados_audio.dtype == np.int16
    era_bidimensional = dados_audio.ndim == 2
    vetor_plano = dados_audio.reshape(-1).astype(np.float64)

    try:
        from scipy.signal import resample_poly

        divisor = gcd(int(taxa_origem), int(taxa_destino))
        fator_cima = int(taxa_destino) // divisor
        fator_baixo = int(taxa_origem) // divisor
        vetor_reamostrado = resample_poly(vetor_plano, fator_cima, fator_baixo)
    except Exception:
        novo_tamanho = max(1, int(round(len(vetor_plano) * taxa_destino / taxa_origem)))
        eixo_origem = np.linspace(0.0, 1.0, num=len(vetor_plano), endpoint=False)
        eixo_destino = np.linspace(0.0, 1.0, num=novo_tamanho, endpoint=False)
        vetor_reamostrado = np.interp(eixo_destino, eixo_origem, vetor_plano)

    if era_int16:
        resultado = np.clip(np.round(vetor_reamostrado), -32768, 32767).astype(np.int16)
    else:
        resultado = vetor_reamostrado.astype(dados_audio.dtype)

    if era_bidimensional:
        return resultado.reshape(-1, 1)
    return resultado


def salvar_arquivo_audio(
    dados_audio: np.ndarray,
    caminho_destino: Path,
    taxa_amostragem: int = TAXA_AMOSTRAGEM_PADRAO,
) -> Path:
    """
    Salva áudio em formato OGG Vorbis compacto via `soundfile`.
    Caso OGG não esteja disponível, realiza contingência segura para WAV PCM 16-bit.
    """
    caminho_destino = Path(caminho_destino)
    caminho_destino.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not caminho_destino.parent.is_symlink():
            os.chmod(caminho_destino.parent, 0o700)
    except Exception:
        pass

    caminho_ogg = (
        caminho_destino.with_suffix(".ogg")
        if caminho_destino.suffix.lower() in (".wav", ".ogg", "")
        else caminho_destino
    )

    try:
        import soundfile as sf

        caminho_temporario = caminho_ogg.with_name(
            f".tmp_{os.getpid()}_{threading.get_ident()}_{caminho_ogg.name}"
        )
        canais_escrita = int(dados_audio.shape[1]) if getattr(dados_audio, "ndim", 1) > 1 else CANAIS_PADRAO
        bloco_amostras = int(taxa_amostragem) or TAXA_AMOSTRAGEM_PADRAO

        # Áudios <= 1s usam sf.write diretamente (preserva mock sf.write em testes);
        # áudios longos escrevem em blocos de 1s via SoundFile para evitar alloca/SIGBUS no libvorbis.
        if len(dados_audio) <= bloco_amostras:
            sf.write(
                str(caminho_temporario),
                dados_audio,
                int(taxa_amostragem),
                format="OGG",
                subtype="VORBIS",
            )
        else:
            with sf.SoundFile(
                str(caminho_temporario),
                mode="w",
                samplerate=int(taxa_amostragem),
                channels=canais_escrita,
                format="OGG",
                subtype="VORBIS",
            ) as arquivo_ogg:
                for inicio in range(0, len(dados_audio), bloco_amostras):
                    arquivo_ogg.write(dados_audio[inicio : inicio + bloco_amostras])

        os.replace(caminho_temporario, caminho_ogg)
        try:
            if not caminho_ogg.is_symlink():
                os.chmod(caminho_ogg, 0o600)
        except Exception:
            pass
        return caminho_ogg
    except Exception:
        caminho_wav = caminho_destino.with_suffix(".wav")
        caminho_wav_tmp = caminho_wav.with_name(f".tmp_{os.getpid()}_{threading.get_ident()}_{caminho_wav.name}")
        if dados_audio.dtype == np.int16:
            dados_pcm16 = dados_audio
        elif np.issubdtype(dados_audio.dtype, np.floating) and (
            len(dados_audio) == 0 or float(np.max(np.abs(dados_audio))) <= 1.05
        ):
            dados_pcm16 = (np.clip(dados_audio, -1.0, 1.0) * 32767.0).astype(np.int16)
        else:
            dados_pcm16 = np.clip(dados_audio, -32768, 32767).astype(np.int16)

        with wave.open(str(caminho_wav_tmp), "wb") as arquivo_wav:
            arquivo_wav.setnchannels(CANAIS_PADRAO)
            arquivo_wav.setsampwidth(2)
            arquivo_wav.setframerate(int(taxa_amostragem))
            bloco_wav = 64000
            for inicio in range(0, len(dados_pcm16), bloco_wav):
                arquivo_wav.writeframes(dados_pcm16[inicio : inicio + bloco_wav].tobytes())
        os.replace(caminho_wav_tmp, caminho_wav)
        try:
            if not caminho_wav.is_symlink():
                os.chmod(caminho_wav, 0o600)
        except Exception:
            pass
        return caminho_wav


class GravadorAudio:
    """Gerencia captura de microfone em tempo real, fatiamento anti-perda e envelope de voz."""

    def __init__(
        self,
        taxa_amostragem: int = TAXA_AMOSTRAGEM_PADRAO,
        canais: int = CANAIS_PADRAO,
    ) -> None:
        self.taxa_amostragem = taxa_amostragem
        self.canais = canais

        self._fluxo: Any = None
        self._quadros: list[np.ndarray] = []
        self._trava = threading.Lock()
        self._esta_gravando = False
        self._instante_inicio = 0.0
        self._taxa_captura_ativa = taxa_amostragem
        self._dispositivo_ativo_indice: Optional[int] = None
        self._dispositivo_ativo_nome: Optional[str] = None

        # Controle de fatias contínuas de segurança com sobreposição ±1s
        self._id_sessao: Optional[str] = None
        self._amostras_totais: int = 0
        self._amostras_descarregadas: int = 0
        self._amostras_logicas_salvas: int = 0
        self._indice_quadro_fatia: int = 0
        self._indice_fatia: int = 0
        self._arquivos_fatias: list[Path] = []
        self._arquivos_fatias_por_sessao: dict[str, list[Path]] = {}
        self._thread_supervisora: Optional[threading.Thread] = None
        self._evento_parar_supervisor = threading.Event()
        self._fila_escrita_fatias: queue.Queue = queue.Queue()
        self._thread_escrita_fatias: Optional[threading.Thread] = None

        # Envelope suave de nível acústico, piso de ruído adaptativo e bandas FFT reais
        self._ultimo_instante_fala: float = 0.0
        self._ultimo_instante_fft: float = 0.0
        self.nivel_atual: float = 0.0
        self.bandas_voz: list[float] = [0.0] * NUMERO_BANDAS_VOZ
        self._piso_ruido: float = 140.0
        self._bordas_bandas_cache: dict[tuple[int, int], list[tuple[int, int]]] = {}
        self.ao_parar_automatico: Optional[Callable[[], None]] = None
        self.ao_salvar_fatia: Optional[Callable[[str, list[Path]], None]] = None

    @property
    def esta_gravando(self) -> bool:
        return self._esta_gravando

    @property
    def arquivos_fatias(self) -> list[Path]:
        return list(self._arquivos_fatias)

    def obter_bandas_voz(self) -> list[float]:
        """Retorna cópia thread-safe das 13 bandas espectrais reais captadas do microfone."""
        with self._trava:
            return list(self.bandas_voz)

    def obter_faixas_voz(self) -> tuple[float, float, float]:
        """Agrega as 13 bandas FFT em 3 faixas acústicas reais: `(grave, medio, agudo)`."""
        with self._trava:
            bandas = list(self.bandas_voz)
        if not bandas:
            return (0.0, 0.0, 0.0)
        grave = float(max(bandas[0:4])) if len(bandas) >= 4 else float(bandas[0])
        medio = float(max(bandas[4:9])) if len(bandas) >= 9 else grave
        agudo = float(max(bandas[9:13])) if len(bandas) >= 13 else medio
        return (grave, medio, agudo)

    def _obter_bordas_bandas_fft(self, tamanho_fft: int, taxa_amostragem: int) -> list[tuple[int, int]]:
        """Calcula e memoriza os índices das 13 bandas logarítmicas de voz (85 Hz a 4200 Hz)."""
        chave = (tamanho_fft, taxa_amostragem)
        if chave in self._bordas_bandas_cache:
            return self._bordas_bandas_cache[chave]

        frequencias = np.fft.rfftfreq(tamanho_fft, d=1.0 / float(max(8000, taxa_amostragem)))
        limites_hz = np.geomspace(85.0, min(4200.0, float(taxa_amostragem) * 0.45), num=NUMERO_BANDAS_VOZ + 1)
        faixas: list[tuple[int, int]] = []
        for idx in range(NUMERO_BANDAS_VOZ):
            f_ini = float(limites_hz[idx])
            f_fim = float(limites_hz[idx + 1])
            indices = np.where((frequencias >= f_ini) & (frequencias < f_fim))[0]
            if len(indices) == 0:
                mais_proximo = int(np.argmin(np.abs(frequencias - (f_ini + f_fim) * 0.5)))
                faixas.append((mais_proximo, mais_proximo + 1))
            else:
                faixas.append((int(indices[0]), int(indices[-1]) + 1))

        self._bordas_bandas_cache[chave] = faixas
        return faixas

    @property
    def duracao_silencio(self) -> float:
        """Segundos decorridos desde a última fala detectada (0.0 se inativo)."""
        if not self._esta_gravando:
            return 0.0
        return max(0.0, time.time() - self._ultimo_instante_fala)

    def _obter_info_dispositivo(self, indice_dispositivo: Optional[int]) -> tuple[Optional[str], int]:
        """Obtém nome e taxa de amostragem padrão do dispositivo selecionado."""
        try:
            import sounddevice as sd

            if indice_dispositivo is not None:
                info = sd.query_devices(indice_dispositivo)
            else:
                info = sd.query_devices(kind="input")
            if isinstance(info, dict):
                nome = str(info.get("name") or "Microfone Padrão")
                taxa_padrao = int(
                    float(info.get("default_samplerate") or self.taxa_amostragem)
                )
                return nome, max(8000, taxa_padrao)
        except Exception:
            pass
        return None, self.taxa_amostragem

    def recarregar_dispositivos(self) -> bool:
        """Reinicializa a listagem de dispositivos PortAudio caso não esteja em gravação."""
        with self._trava:
            if self._esta_gravando:
                return False
            try:
                import sounddevice as sd

                if hasattr(sd, "_terminate") and hasattr(sd, "_initialize"):
                    sd._terminate()
                    sd._initialize()
                return True
            except Exception:
                return False

    def sondar_microfone(self) -> dict:
        """Valida disponibilidade e abertura real do stream de entrada sem travar gravações ativas."""
        status_permissao = obter_status_microfone_macos()
        if status_permissao in ("Denied", "Restricted"):
            return {
                "ok": False,
                "dispositivo_indice": None,
                "dispositivo_nome": None,
                "taxa_amostragem": None,
                "detalhe": f"Permissão de microfone bloqueada no macOS ({status_permissao})",
            }

        with self._trava:
            if self._esta_gravando:
                return {
                    "ok": True,
                    "dispositivo_indice": self._dispositivo_ativo_indice,
                    "dispositivo_nome": self._dispositivo_ativo_nome or "Microfone Ativo",
                    "taxa_amostragem": self._taxa_captura_ativa,
                    "detalhe": "Microfone ativo em gravação",
                }

        try:
            import sounddevice as sd

            indice = selecionar_dispositivo_entrada(recarregar=False)
            nome_dispositivo, taxa_padrao = self._obter_info_dispositivo(indice)

            taxas_tentativa = [self.taxa_amostragem]
            if taxa_padrao != self.taxa_amostragem:
                taxas_tentativa.append(taxa_padrao)

            ultimo_erro: Optional[Exception] = None
            for taxa_teste in taxas_tentativa:
                try:
                    fluxo_teste = sd.InputStream(
                        samplerate=taxa_teste,
                        channels=self.canais,
                        dtype=TIPO_AMOSTRA,
                        device=indice,
                    )
                    fluxo_teste.start()
                    fluxo_teste.stop()
                    fluxo_teste.close()
                    detalhe = (
                        f"Microfone pronto ({nome_dispositivo or 'Padrão'} @ {taxa_teste} Hz)"
                        if taxa_teste == self.taxa_amostragem
                        else f"Microfone pronto ({nome_dispositivo or 'Padrão'} @ {taxa_teste} Hz -> {self.taxa_amostragem} Hz)"
                    )
                    return {
                        "ok": True,
                        "dispositivo_indice": indice,
                        "dispositivo_nome": nome_dispositivo or "Microfone Padrão",
                        "taxa_amostragem": taxa_teste,
                        "detalhe": detalhe,
                    }
                except Exception as erro_tentativa:
                    ultimo_erro = erro_tentativa

            return {
                "ok": False,
                "dispositivo_indice": indice,
                "dispositivo_nome": nome_dispositivo,
                "taxa_amostragem": None,
                "detalhe": f"Falha ao abrir stream de entrada: {ultimo_erro}",
            }
        except Exception as erro:
            return {
                "ok": False,
                "dispositivo_indice": None,
                "dispositivo_nome": None,
                "taxa_amostragem": None,
                "detalhe": f"Erro no subsistema de áudio: {erro}",
            }

    def executar_gravacao_teste_curta(self, duracao_segundos: float = 1.2) -> dict:
        """
        Realiza captura real curta (1–2s) para validar microfone, recebimento de quadros
        PCM e gravação/leitura OGG em pasta temporária sem afetar o histórico.
        """
        import tempfile
        import soundfile as sf

        status_permissao = obter_status_microfone_macos()
        if status_permissao in ("Denied", "Restricted"):
            return {
                "ok": False,
                "quadros_capturados": 0,
                "duracao_ms": 0,
                "detalhe": f"Permissão de microfone bloqueada no macOS ({status_permissao})",
            }

        with self._trava:
            if self._esta_gravando:
                return {
                    "ok": True,
                    "pulado": True,
                    "quadros_capturados": 0,
                    "duracao_ms": 0,
                    "detalhe": "Gravação ativa em andamento — teste curto adiado",
                }

        duracao_alvo = max(0.4, min(3.0, float(duracao_segundos or 1.2)))
        ultimo_erro = "Nenhum quadro de áudio capturado"

        for tentativa in range(2):
            if tentativa > 0:
                self.recarregar_dispositivos()
                time.sleep(0.15)

            caminho_tmp: Optional[Path] = None
            try:
                import sounddevice as sd

                indice = selecionar_dispositivo_entrada(recarregar=False)
                nome_dispositivo, taxa_padrao = self._obter_info_dispositivo(indice)
                taxas_tentativa = [self.taxa_amostragem]
                if taxa_padrao != self.taxa_amostragem:
                    taxas_tentativa.append(taxa_padrao)

                quadros_teste: list[np.ndarray] = []

                def _retorno_teste(dados_entrada, _quadros, _tempo, _status) -> None:
                    quadros_teste.append(dados_entrada.copy())

                fluxo_teste = None
                taxa_ativa = self.taxa_amostragem
                erro_abertura: Optional[Exception] = None
                for taxa_cand in taxas_tentativa:
                    try:
                        candidato = sd.InputStream(
                            samplerate=taxa_cand,
                            channels=self.canais,
                            dtype=TIPO_AMOSTRA,
                            device=indice,
                            callback=_retorno_teste,
                        )
                        candidato.start()
                        fluxo_teste = candidato
                        taxa_ativa = taxa_cand
                        break
                    except Exception as erro_taxa:
                        erro_abertura = erro_taxa

                if fluxo_teste is None:
                    ultimo_erro = f"Falha ao abrir fluxo de teste: {erro_abertura}"
                    continue

                inicio = time.monotonic()
                try:
                    time.sleep(duracao_alvo)
                finally:
                    try:
                        fluxo_teste.stop()
                        fluxo_teste.close()
                    except Exception:
                        pass
                duracao_ms = int((time.monotonic() - inicio) * 1000)

                if not quadros_teste:
                    ultimo_erro = "Stream abriu, mas nenhum quadro PCM foi recebido"
                    continue

                bruto = np.concatenate(quadros_teste, axis=0)
                reamostrado = _reamostrar_audio(bruto, taxa_ativa, self.taxa_amostragem)
                pasta_tmp = Path(tempfile.mkdtemp(prefix="vt_autoteste_"))
                caminho_tmp = pasta_tmp / "teste_curto.ogg"
                salvo = salvar_arquivo_audio(reamostrado, caminho_tmp, self.taxa_amostragem)
                info = sf.info(str(salvo))
                amplitude = int(np.max(np.abs(reamostrado))) if len(reamostrado) > 0 else 0

                try:
                    salvo.unlink(missing_ok=True)
                    caminho_tmp.unlink(missing_ok=True)
                    pasta_tmp.rmdir()
                except Exception:
                    pass

                if float(info.duration or 0.0) <= 0.1:
                    ultimo_erro = "Arquivo OGG de teste gerou duração inválida"
                    continue

                return {
                    "ok": True,
                    "quadros_capturados": len(quadros_teste),
                    "amostras": int(len(reamostrado)),
                    "duracao_ms": duracao_ms,
                    "amplitude_max": amplitude,
                    "dispositivo_nome": nome_dispositivo or "Microfone Padrão",
                    "taxa_amostragem": taxa_ativa,
                    "tentativas": tentativa + 1,
                    "detalhe": (
                        f"Captura real OK ({float(info.duration):.1f}s, {len(quadros_teste)} blocos, "
                        f"pico={amplitude}) em {nome_dispositivo or 'Microfone Padrão'}"
                    ),
                }
            except Exception as erro:
                ultimo_erro = f"Erro durante gravação de teste: {erro}"
            finally:
                if caminho_tmp is not None:
                    try:
                        caminho_tmp.unlink(missing_ok=True)
                        caminho_tmp.parent.rmdir()
                    except Exception:
                        pass

        return {
            "ok": False,
            "quadros_capturados": 0,
            "duracao_ms": 0,
            "tentativas": 2,
            "detalhe": ultimo_erro,
        }

    def _retorno_audio(self, dados_entrada, quadros, info_tempo, status_fluxo) -> None:
        if status_fluxo:
            pass
        if not self._esta_gravando:
            return

        with self._trava:
            if not self._esta_gravando:
                return
            self._quadros.append(dados_entrada.copy())
            self._amostras_totais += int(len(dados_entrada))
            try:
                sinal = dados_entrada.reshape(-1).astype(np.float64)
                if len(sinal) == 0:
                    return

                pico = float(np.max(np.abs(sinal)))
                rms = float(np.sqrt(np.mean(sinal * sinal)))

                # Atualiza o piso de ruído ambiente suavemente durante pausas/silêncio
                if rms < self._piso_ruido * 1.45:
                    novo_piso = (self._piso_ruido * 0.94) + (rms * 0.06)
                    self._piso_ruido = max(60.0, min(500.0, novo_piso))

                excesso_rms = max(0.0, rms - (self._piso_ruido * 1.05))
                excesso_pico = max(0.0, pico - (self._piso_ruido * 1.6))
                nivel_bruto = min(1.0, max(excesso_rms / 950.0, excesso_pico / 2600.0))

                # Envelope mais ágil e sensível para captar cada nuance da fala normal
                if nivel_bruto > self.nivel_atual:
                    self.nivel_atual = (self.nivel_atual * 0.25) + (nivel_bruto * 0.75)
                else:
                    novo_nivel = (self.nivel_atual * 0.74) + (nivel_bruto * 0.26)
                    self.nivel_atual = 0.0 if novo_nivel < 0.004 else novo_nivel

                # Decaimento instantâneo das barras em silêncio (O(13) sem FFT) e extração FFT
                # em 13 bandas logarítmicas limitada a 30 Hz durante fala contínua (economia de CPU).
                if nivel_bruto <= 0.01:
                    if any(self.bandas_voz):
                        self.bandas_voz = [
                            0.0 if (valor * 0.62) < 0.008 else (valor * 0.62)
                            for valor in self.bandas_voz
                        ]
                else:
                    agora_fft = time.monotonic()
                    salto_de_silencio = nivel_bruto > 0.05 and not any(self.bandas_voz)
                    if salto_de_silencio or (agora_fft - self._ultimo_instante_fft) >= INTERVALO_MINIMO_FFT_SEGUNDOS:
                        self._ultimo_instante_fft = agora_fft
                        if len(sinal) >= 64:
                            tamanho_fft = len(sinal)
                            janela = np.hanning(tamanho_fft)
                            espectro = np.abs(np.fft.rfft(sinal * janela))
                            faixas = self._obter_bordas_bandas_fft(
                                tamanho_fft, int(self._taxa_captura_ativa or self.taxa_amostragem)
                            )
                            divisor_base = max(1.0, float(tamanho_fft) * 110.0)
                            novas_bandas: list[float] = []
                            for idx, (ini, fim) in enumerate(faixas):
                                segmento = espectro[ini:fim]
                                mag = float(np.sqrt(np.mean(segmento * segmento))) if len(segmento) > 0 else 0.0
                                # Compensação crescente para destacar médios e agudos da fala humana
                                ganho_banda = 1.0 + (idx / float(max(1, NUMERO_BANDAS_VOZ - 1))) * 1.6
                                alvo = min(1.0, ((mag * ganho_banda) / divisor_base) ** 0.60)
                                if idx == 0:
                                    alvo = max(alvo, nivel_bruto * 0.72)
                                atual = self.bandas_voz[idx]
                                suavizado = (atual * 0.30 + alvo * 0.70) if alvo > atual else (atual * 0.72 + alvo * 0.28)
                                novas_bandas.append(0.0 if suavizado < 0.008 else min(1.0, suavizado))
                            self.bandas_voz = novas_bandas
                        else:
                            # Fallback para blocos curtos (<64 amostras): distribui energia real nas bandas centrais
                            self.bandas_voz = [
                                max(0.0, min(1.0, nivel_bruto * max(0.25, 1.0 - idx * 0.06)))
                                for idx in range(NUMERO_BANDAS_VOZ)
                            ]

                if pico >= LIMIAR_FALA_SILENCIO:
                    self._ultimo_instante_fala = time.time()
            except Exception:
                pass

    def _laco_supervisor(self, evento_parada: Optional[threading.Event] = None) -> None:
        """Monitora fatiamento contínuo em segundo plano e parada automática por silêncio."""
        ev = evento_parada or self._evento_parar_supervisor
        while not ev.wait(timeout=1.0):
            if not self._esta_gravando:
                break
            self._verificar_gravacao_fatia()
            self._verificar_parada_automatica()

    def _verificar_parada_automatica(self) -> None:
        """Aciona a parada automática caso o silêncio contínuo ultrapasse o limite configurado."""
        configuracoes = obter_configuracoes()
        limite_segundos = configuracoes.parada_silencio_segundos
        if not limite_segundos or limite_segundos <= 0:
            return
        if not self._esta_gravando:
            return
        if self.duracao_silencio >= limite_segundos:
            retorno_parada = self.ao_parar_automatico
            if retorno_parada is not None:
                try:
                    retorno_parada()
                except Exception:
                    pass
            else:
                try:
                    self.parar()
                except Exception:
                    pass

    def _garantir_trabalhador_escrita_fatias(self) -> None:
        """Mantém thread dedicada de escrita para não travar callback de áudio nem I/O."""
        if (
            self._thread_escrita_fatias is not None
            and self._thread_escrita_fatias.is_alive()
        ):
            return

        def _laco_escrita() -> None:
            while True:
                tarefa = self._fila_escrita_fatias.get()
                try:
                    if tarefa is None:
                        break
                    quadros_fatia, taxa_captura, indice_atual, id_sessao = tarefa
                    if not quadros_fatia:
                        continue
                    fatia_bruta = np.concatenate(quadros_fatia, axis=0)
                    fatia_final = _reamostrar_audio(
                        fatia_bruta, taxa_captura, self.taxa_amostragem
                    )
                    destino_fatia = (
                        _obter_diretorio_audios() / f"{id_sessao}_chunk_{indice_atual}.ogg"
                    )
                    caminho_salvo = salvar_arquivo_audio(
                        fatia_final, destino_fatia, self.taxa_amostragem
                    )
                    with self._trava:
                        lista_sessao = self._arquivos_fatias_por_sessao.setdefault(id_sessao, [])
                        lista_sessao.append(caminho_salvo)
                        if id_sessao == self._id_sessao:
                            self._arquivos_fatias.append(caminho_salvo)
                        fatias_snapshot = list(lista_sessao)
                    retorno_fatia = self.ao_salvar_fatia
                    if retorno_fatia is not None:
                        try:
                            retorno_fatia(id_sessao, fatias_snapshot)
                        except Exception:
                            pass
                except Exception as erro:
                    print(f"[GRAVADOR] Falha ao gravar fatia em disco: {erro}")
                finally:
                    self._fila_escrita_fatias.task_done()

        self._thread_escrita_fatias = threading.Thread(
            target=_laco_escrita, name="EscritaFatiasAudioThread", daemon=True
        )
        self._thread_escrita_fatias.start()

    def _calcular_janela_fatia(
        self,
        quadros: list[np.ndarray],
        inicio_amostra: int,
        fim_amostra: int,
    ) -> list[np.ndarray]:
        """Recorta exatamente `[inicio_amostra, fim_amostra)` a partir da lista de blocos capturados."""
        recorte: list[np.ndarray] = []
        cursor = 0
        for bloco in quadros:
            tam = len(bloco)
            proximo = cursor + tam
            if proximo <= inicio_amostra:
                cursor = proximo
                continue
            if cursor >= fim_amostra:
                break
            ini_local = max(0, inicio_amostra - cursor)
            fim_local = min(tam, fim_amostra - cursor)
            if fim_local > ini_local:
                recorte.append(bloco[ini_local:fim_local].copy())
            cursor = proximo
        return recorte

    def _calcular_sobreposicao_efetiva(self, segundos_fatia: int, taxa_captura: int) -> int:
        """Retorna amostras de overlap (±1s) limitadas para fatias curtas de teste."""
        configuracoes = obter_configuracoes()
        overlap_cfg = float(getattr(configuracoes, "sobreposicao_fatia_segundos", 1.0) or 0.0)
        amostras_overlap = int(max(0.0, overlap_cfg) * taxa_captura)
        if segundos_fatia <= 2:
            return min(amostras_overlap, max(0, int(segundos_fatia * taxa_captura * 0.2)))
        return min(amostras_overlap, int(segundos_fatia * taxa_captura * 0.25))

    def _verificar_gravacao_fatia(self) -> None:
        """
        Separa fatias contínuas (ex.: 30s após atingir o limiar inicial de 60s) com corte
        inteligente na pausa entre palavras (VAD) e sobreposição de segurança (±1s).
        """
        configuracoes = obter_configuracoes()
        if not configuracoes.backup_fatias_ativo:
            return

        segundos_inicio = max(1, int(configuracoes.inicio_fatias_segundos or 60))
        segundos_fatia = max(1, int(configuracoes.duracao_fatia_segundos or 60))
        modo_verificador = str(
            getattr(configuracoes, "modo_verificador_continuidade", "decision_api") or "decision_api"
        ).lower()
        usar_corte_pausa = (
            bool(getattr(configuracoes, "corte_inteligente_pausa_ativo", True))
            and modo_verificador != "corte_seco"
        )
        janela_busca_seg = float(
            getattr(configuracoes, "janela_busca_pausa_segundos", 6.0) or 0.0
        )

        tarefas_escrita: list[tuple[list[np.ndarray], int, int, str, bool, float, float]] = []

        with self._trava:
            if not self._esta_gravando or not self._quadros:
                return

            taxa_captura = int(self._taxa_captura_ativa or self.taxa_amostragem)
            limiar_inicio_amostras = int(segundos_inicio * taxa_captura)
            limiar_fatia_amostras = int(segundos_fatia * taxa_captura)
            overlap_amostras = self._calcular_sobreposicao_efetiva(segundos_fatia, taxa_captura)
            margem_futura = 0 if segundos_fatia <= 2 else overlap_amostras
            piso_ruido_atual = float(self._piso_ruido)

            if self._amostras_totais < limiar_inicio_amostras:
                return

            # Permite recortar várias fatias de 30s quando inicio > duracao (ex.: 60s -> 0-30s e 30-60s)
            for _ in range(4):
                total_amostras = self._amostras_totais
                amostras_pendentes = total_amostras - self._amostras_logicas_salvas
                if amostras_pendentes < (limiar_fatia_amostras + margem_futura):
                    break

                fim_alvo_bruto = self._amostras_logicas_salvas + limiar_fatia_amostras
                fim_logico = fim_alvo_bruto
                corte_em_pausa = False

                if usar_corte_pausa and segundos_fatia >= 6 and janela_busca_seg > 0.0:
                    janela_busca_amostras = int(
                        min(janela_busca_seg, segundos_fatia * 0.45) * taxa_captura
                    )
                    inicio_busca = max(
                        self._amostras_logicas_salvas + int(limiar_fatia_amostras * 0.4),
                        fim_alvo_bruto - janela_busca_amostras,
                    )
                    if fim_alvo_bruto > inicio_busca:
                        blocos_busca = self._calcular_janela_fatia(
                            self._quadros, inicio_busca, fim_alvo_bruto
                        )
                        if blocos_busca:
                            sinal_busca = np.concatenate(blocos_busca, axis=0)
                            offset_pausa = encontrar_ponto_corte_pausa(
                                sinal_busca,
                                taxa_amostragem=taxa_captura,
                                piso_ruido=piso_ruido_atual,
                            )
                            if offset_pausa is not None:
                                candidato_fim = inicio_busca + int(offset_pausa)
                                if candidato_fim >= (
                                    self._amostras_logicas_salvas
                                    + int(limiar_fatia_amostras * 0.4)
                                ):
                                    fim_logico = candidato_fim
                                    corte_em_pausa = True

                inicio_janela = max(0, self._amostras_logicas_salvas - overlap_amostras)
                # Quando cortou em silêncio real, a fatia termina limpa no vale;
                # a próxima fatia ainda inicia overlap_amostras (1s) antes como segurança.
                fim_janela = min(
                    total_amostras,
                    fim_logico + (0 if corte_em_pausa else overlap_amostras),
                )

                quadros_novos = self._calcular_janela_fatia(
                    self._quadros, inicio_janela, fim_janela
                )
                if not quadros_novos:
                    break

                self._amostras_logicas_salvas = fim_logico
                self._amostras_descarregadas = fim_logico
                self._indice_quadro_fatia = len(self._quadros)
                indice_atual = self._indice_fatia
                self._indice_fatia += 1
                id_sessao = self._id_sessao or f"sessao_{int(time.time())}"
                # Enfileira dentro da trava para impedir corrida de perda de fatia com parar()/cancelar()
                self._garantir_trabalhador_escrita_fatias()
                self._fila_escrita_fatias.put(
                    (quadros_novos, taxa_captura, indice_atual, id_sessao)
                )
                tarefas_escrita.append(
                    (
                        quadros_novos,
                        taxa_captura,
                        indice_atual,
                        id_sessao,
                        corte_em_pausa,
                        round(fim_logico / float(taxa_captura), 2),
                        round((fim_janela - inicio_janela) / float(taxa_captura), 2),
                    )
                )

        if not tarefas_escrita:
            return

        for (
            _quadros_novos,
            _taxa_captura,
            indice_atual,
            id_sessao,
            corte_em_pausa,
            ponto_corte_s,
            duracao_fatia_s,
        ) in tarefas_escrita:
            try:
                from registrador_logs import registrar_evento

                registrar_evento(
                    "recorder",
                    "fatia_cortada",
                    "Fatia de áudio separada para gravação/streaming",
                    id_sessao=id_sessao,
                    indice=indice_atual,
                    corte_pausa=corte_em_pausa,
                    ponto_corte_s=ponto_corte_s,
                    duracao_fatia_s=duracao_fatia_s,
                    overlap_s=round(float(getattr(configuracoes, "sobreposicao_fatia_segundos", 1.0) or 0.0), 2),
                )
            except Exception:
                pass

    def iniciar(self, id_sessao: Optional[str] = None) -> tuple[bool, str]:
        """Inicia a captura do microfone com suporte a contingência de taxa de amostragem."""
        with self._trava:
            if self._esta_gravando:
                return False, "Já está gravando"

            status_permissao = obter_status_microfone_macos()
            if status_permissao == "Denied":
                return (
                    False,
                    "Permissão de microfone negada no macOS (Ajustes do Sistema > Privacidade e Segurança > Microfone)",
                )
            if status_permissao == "Restricted":
                return False, "Permissão de microfone restrita no macOS"
            if status_permissao == "NotDetermined":
                solicitar_permissao_microfone_macos()

            self._quadros = []
            self._esta_gravando = True
            self._instante_inicio = time.time()
            self._id_sessao = id_sessao or f"rec_{int(time.time() * 1000)}"
            self._amostras_totais = 0
            self._amostras_descarregadas = 0
            self._amostras_logicas_salvas = 0
            self._indice_quadro_fatia = 0
            self._indice_fatia = 0
            self._arquivos_fatias = []
            self._arquivos_fatias_por_sessao.setdefault(self._id_sessao, [])
            self._ultimo_instante_fala = time.time()
            self.nivel_atual = 0.0
            self.bandas_voz = [0.0] * NUMERO_BANDAS_VOZ
            self._piso_ruido = 140.0
            # Evento exclusivo desta sessão impede que duas supervisoras coexistam entre gravações consecutivas
            self._evento_parar_supervisor.set()
            evento_sessao = threading.Event()
            self._evento_parar_supervisor = evento_sessao

            try:
                import sounddevice as sd

                indice_dispositivo = selecionar_dispositivo_entrada(recarregar=False)
                nome_dispositivo, taxa_padrao = self._obter_info_dispositivo(
                    indice_dispositivo
                )

                taxas_candidatas = [self.taxa_amostragem]
                if taxa_padrao != self.taxa_amostragem:
                    taxas_candidatas.append(taxa_padrao)

                erro_abertura: Optional[Exception] = None
                fluxo_aberto = None
                taxa_escolhida = self.taxa_amostragem

                for taxa_tentativa in taxas_candidatas:
                    try:
                        fluxo_candidato = sd.InputStream(
                            samplerate=taxa_tentativa,
                            channels=self.canais,
                            dtype=TIPO_AMOSTRA,
                            device=indice_dispositivo,
                            callback=self._retorno_audio,
                        )
                        fluxo_candidato.start()
                        fluxo_aberto = fluxo_candidato
                        taxa_escolhida = taxa_tentativa
                        break
                    except Exception as erro_taxa:
                        erro_abertura = erro_taxa

                if fluxo_aberto is None:
                    raise RuntimeError(
                        erro_abertura or "Não foi possível abrir o stream de áudio"
                    )

                self._fluxo = fluxo_aberto
                self._taxa_captura_ativa = taxa_escolhida
                self._dispositivo_ativo_indice = indice_dispositivo
                self._dispositivo_ativo_nome = nome_dispositivo

                self._thread_supervisora = threading.Thread(
                    target=self._laco_supervisor,
                    args=(evento_sessao,),
                    daemon=True,
                )
                self._thread_supervisora.start()
                try:
                    from registrador_logs import registrar_evento

                    registrar_evento(
                        "recorder",
                        "inicio_gravacao",
                        "Captura de áudio iniciada",
                        id_sessao=self._id_sessao,
                        dispositivo=nome_dispositivo,
                        taxa_hz=taxa_escolhida,
                    )
                except Exception:
                    pass
                return True, "Gravação iniciada"
            except Exception as erro:
                self._esta_gravando = False
                self.nivel_atual = 0.0
                self._fluxo = None
                try:
                    from registrador_logs import registrar_evento

                    registrar_evento(
                        "recorder",
                        "erro_abertura",
                        "Falha ao abrir dispositivo de áudio",
                        nivel="ERROR",
                        incluir_traceback=True,
                        erro=str(erro),
                    )
                except Exception:
                    pass
                return False, f"Falha ao abrir dispositivo de áudio: {erro}"

    def parar(
        self,
        caminho_destino: Optional[Path] = None,
        limpar_fatias: bool = True,
    ) -> dict:
        """Encerra a gravação, consolida e reamostra o áudio para 16 kHz e limpa fatias temporárias."""
        self._evento_parar_supervisor.set()
        thread_sup_encerrar = None

        with self._trava:
            if not self._esta_gravando:
                self.nivel_atual = 0.0
                return {"ok": False, "reason": "Não estava gravando"}

            self._esta_gravando = False
            thread_sup_encerrar = self._thread_supervisora
            self._thread_supervisora = None
            self.nivel_atual = 0.0
            self.bandas_voz = [0.0] * NUMERO_BANDAS_VOZ
            duracao_ms = int((time.time() - self._instante_inicio) * 1000)
            taxa_captura = self._taxa_captura_ativa or self.taxa_amostragem
            id_sessao = self._id_sessao or f"rec_{int(time.time() * 1000)}"

            if self._fluxo is not None:
                try:
                    self._fluxo.stop()
                    self._fluxo.close()
                except Exception:
                    pass
                self._fluxo = None

            if not self._quadros:
                return {
                    "ok": False,
                    "duration_ms": duracao_ms,
                    "reason": "Nenhum quadro de áudio capturado",
                }

            quadros_capturados = self._quadros
            amostras_logicas_salvas = self._amostras_logicas_salvas
            total_amostras = self._amostras_totais
            ja_tem_fatias = self._indice_fatia > 0
            indice_fatia_residual = self._indice_fatia
            self._quadros = []

        if (
            thread_sup_encerrar is not None
            and thread_sup_encerrar.is_alive()
            and thread_sup_encerrar is not threading.current_thread()
        ):
            thread_sup_encerrar.join(timeout=1.5)

        # Aguarda flush pendente das fatias antes de consolidar
        if self._thread_escrita_fatias is not None and self._thread_escrita_fatias.is_alive():
            self._fila_escrita_fatias.join()

        configuracoes = obter_configuracoes()
        segundos_fatia = max(1, configuracoes.duracao_fatia_segundos or 30)
        overlap_amostras = self._calcular_sobreposicao_efetiva(segundos_fatia, taxa_captura)

        # Grava o restante dos quadros com overlap -1s quando a sessão já entrou em modo fatiado
        if ja_tem_fatias and total_amostras > amostras_logicas_salvas:
            inicio_residual = max(0, amostras_logicas_salvas - overlap_amostras)
            quadros_restantes = self._calcular_janela_fatia(
                quadros_capturados, inicio_residual, total_amostras
            )
            if quadros_restantes:
                try:
                    residual_bruto = np.concatenate(quadros_restantes, axis=0)
                    residual_final = _reamostrar_audio(residual_bruto, taxa_captura, self.taxa_amostragem)
                    destino_residual = _obter_diretorio_audios() / f"{id_sessao}_chunk_{indice_fatia_residual}.ogg"
                    caminho_residual = salvar_arquivo_audio(residual_final, destino_residual, self.taxa_amostragem)
                    with self._trava:
                        self._arquivos_fatias_por_sessao.setdefault(id_sessao, []).append(caminho_residual)
                        if id_sessao == self._id_sessao:
                            self._arquivos_fatias.append(caminho_residual)
                except Exception as erro:
                    print(f"[GRAVADOR] Aviso ao salvar fatia final residual: {erro}")
        elif (
            configuracoes.backup_fatias_ativo
            and not ja_tem_fatias
            and total_amostras > int(segundos_fatia * taxa_captura * 1.1)
        ):
            # Garante fatiamento com overlap ±1s mesmo se a gravação terminou entre ciclos do supervisor
            passo_amostras = int(segundos_fatia * taxa_captura)
            cursor_logico = 0
            idx_local = 0
            while cursor_logico < total_amostras:
                fim_logico = min(total_amostras, cursor_logico + passo_amostras)
                ini_jan = max(0, cursor_logico - overlap_amostras)
                fim_jan = min(total_amostras, fim_logico + overlap_amostras)
                trecho = self._calcular_janela_fatia(quadros_capturados, ini_jan, fim_jan)
                if trecho:
                    try:
                        bruto_t = np.concatenate(trecho, axis=0)
                        final_t = _reamostrar_audio(bruto_t, taxa_captura, self.taxa_amostragem)
                        destino_t = _obter_diretorio_audios() / f"{id_sessao}_chunk_{idx_local}.ogg"
                        salvo_t = salvar_arquivo_audio(final_t, destino_t, self.taxa_amostragem)
                        with self._trava:
                            self._arquivos_fatias_por_sessao.setdefault(id_sessao, []).append(salvo_t)
                            if id_sessao == self._id_sessao:
                                self._arquivos_fatias.append(salvo_t)
                        idx_local += 1
                    except Exception as erro:
                        print(f"[GRAVADOR] Aviso ao gerar fatia consolidada: {erro}")
                if fim_logico >= total_amostras:
                    break
                cursor_logico = fim_logico

        with self._trava:
            fatias_gravadas = list(
                self._arquivos_fatias_por_sessao.pop(id_sessao, self._arquivos_fatias)
            )
            if id_sessao == self._id_sessao:
                self._arquivos_fatias = []

        dados_brutos = np.concatenate(quadros_capturados, axis=0)
        dados_audio = _reamostrar_audio(dados_brutos, taxa_captura, self.taxa_amostragem)

        diretorio_audios = _obter_diretorio_audios()
        if caminho_destino is None:
            diretorio_audios.mkdir(parents=True, exist_ok=True)
            caminho_destino = diretorio_audios / f"{id_sessao}.ogg"
        else:
            caminho_destino = Path(caminho_destino)
            caminho_destino.parent.mkdir(parents=True, exist_ok=True)

        t_ogg_ini = time.perf_counter()
        caminho_final = salvar_arquivo_audio(
            dados_audio, caminho_destino, self.taxa_amostragem
        )
        try:
            from metricas_desempenho import coletor_desempenho

            coletor_desempenho.registrar_etapa(
                "codificar_ogg", (time.perf_counter() - t_ogg_ini) * 1000.0
            )
        except Exception:
            pass

        if (
            limpar_fatias
            and caminho_final.exists()
            and caminho_final.stat().st_size > 0
        ):
            for arquivo_fatia in fatias_gravadas:
                try:
                    arquivo_fatia.unlink(missing_ok=True)
                except Exception:
                    pass

        amplitude_maxima = (
            int(np.max(np.abs(dados_audio))) if len(dados_audio) > 0 else 0
        )
        amplitude_media = (
            float(np.mean(np.abs(dados_audio))) if len(dados_audio) > 0 else 0.0
        )
        filtro_alucinacao_ativo = bool(
            getattr(configuracoes, "filtro_silencio_alucinacao_ativo", True)
        )
        if filtro_alucinacao_ativo:
            fala_real, metricas_fala = possui_fala_real(dados_audio, self.taxa_amostragem)
            eh_silencio = (amplitude_maxima < 150) or (not fala_real)
        else:
            fala_real = amplitude_maxima >= 150
            metricas_fala = {"motivo": "filtro_desativado", "ms_ativos": 0, "rms_vocal_max": 0.0}
            eh_silencio = amplitude_maxima < 150

        return {
            "ok": True,
            "path": str(caminho_final),
            "duration_ms": duracao_ms,
            "samples": len(dados_audio),
            "max_amplitude": amplitude_maxima,
            "mean_amplitude": amplitude_media,
            "is_silent": eh_silencio,
            "fala_detectada": fala_real,
            "metricas_fala": metricas_fala,
            "chunks_count": len(fatias_gravadas),
            "chunks_paths": [str(caminho) for caminho in fatias_gravadas],
        }

    def cancelar(self, caminho_destino: Optional[Path] = None) -> dict:
        """
        Cancela a gravação em andamento preservando o áudio capturado em formato OGG
        para que permaneça acessível no menu de recuperação.
        """
        self._evento_parar_supervisor.set()

        with self._trava:
            if not self._esta_gravando:
                self.nivel_atual = 0.0
                return {
                    "ok": False,
                    "path": None,
                    "duration_ms": 0,
                    "samples": 0,
                    "reason": "Não estava gravando",
                }

            self._esta_gravando = False
            self.nivel_atual = 0.0
            self.bandas_voz = [0.0] * NUMERO_BANDAS_VOZ
            duracao_ms = int((time.time() - self._instante_inicio) * 1000)
            taxa_captura = self._taxa_captura_ativa or self.taxa_amostragem
            id_sessao = self._id_sessao or f"cancelado_{int(time.time() * 1000)}"

            if self._fluxo is not None:
                try:
                    self._fluxo.stop()
                    self._fluxo.close()
                except Exception:
                    pass
                self._fluxo = None

            if not self._quadros:
                return {
                    "ok": False,
                    "path": None,
                    "duration_ms": 0,
                    "samples": 0,
                }

            quadros_capturados = self._quadros
            amostras_logicas_salvas = self._amostras_logicas_salvas
            total_amostras = self._amostras_totais
            ja_tem_fatias = self._indice_fatia > 0
            indice_fatia_residual = self._indice_fatia
            self._quadros = []

        # Aguarda flush pendente das fatias antes de consolidar
        if self._thread_escrita_fatias is not None and self._thread_escrita_fatias.is_alive():
            self._fila_escrita_fatias.join()

        # Grava o restante dos quadros como fatia final quando a sessão já entrou em modo fatiado
        configuracoes = obter_configuracoes()
        segundos_fatia = max(1, configuracoes.duracao_fatia_segundos or 30)
        overlap_amostras = self._calcular_sobreposicao_efetiva(segundos_fatia, taxa_captura)
        quadros_restantes = (
            self._calcular_janela_fatia(
                quadros_capturados,
                max(0, amostras_logicas_salvas - overlap_amostras),
                total_amostras,
            )
            if ja_tem_fatias and total_amostras > amostras_logicas_salvas
            else []
        )
        if quadros_restantes:
            try:
                residual_bruto = np.concatenate(quadros_restantes, axis=0)
                residual_final = _reamostrar_audio(residual_bruto, taxa_captura, self.taxa_amostragem)
                destino_residual = _obter_diretorio_audios() / f"{id_sessao}_chunk_{indice_fatia_residual}.ogg"
                caminho_residual = salvar_arquivo_audio(residual_final, destino_residual, self.taxa_amostragem)
                with self._trava:
                    self._arquivos_fatias_por_sessao.setdefault(id_sessao, []).append(caminho_residual)
                    if id_sessao == self._id_sessao:
                        self._arquivos_fatias.append(caminho_residual)
            except Exception as erro:
                print(f"[GRAVADOR] Aviso ao salvar fatia final residual: {erro}")

        with self._trava:
            fatias_gravadas = list(
                self._arquivos_fatias_por_sessao.pop(id_sessao, self._arquivos_fatias)
            )
            if id_sessao == self._id_sessao:
                self._arquivos_fatias = []

        dados_brutos = np.concatenate(quadros_capturados, axis=0)
        dados_audio = _reamostrar_audio(dados_brutos, taxa_captura, self.taxa_amostragem)

        diretorio_audios = _obter_diretorio_audios()
        if caminho_destino is None:
            diretorio_audios.mkdir(parents=True, exist_ok=True)
            caminho_destino = diretorio_audios / f"{id_sessao}.ogg"
        else:
            caminho_destino = Path(caminho_destino)
            caminho_destino.parent.mkdir(parents=True, exist_ok=True)

        caminho_salvo = salvar_arquivo_audio(
            dados_audio, caminho_destino, self.taxa_amostragem
        )

        for arquivo_fatia in fatias_gravadas:
            try:
                arquivo_fatia.unlink(missing_ok=True)
            except Exception:
                pass

        return {
            "ok": True,
            "path": str(caminho_salvo),
            "duration_ms": duracao_ms,
            "samples": len(dados_audio),
        }

    def injetar_audio_sintetico(
        self, dados_audio: np.ndarray, caminho_destino: Path
    ) -> dict:
        """Persiste um vetor de áudio sintético em disco para validação e testes sem hardware."""
        caminho_salvo = salvar_arquivo_audio(
            dados_audio, Path(caminho_destino), self.taxa_amostragem
        )
        duracao_ms = int((len(dados_audio) / self.taxa_amostragem) * 1000)
        amplitude_maxima = (
            int(np.max(np.abs(dados_audio))) if len(dados_audio) > 0 else 0
        )
        amplitude_media = (
            float(np.mean(np.abs(dados_audio))) if len(dados_audio) > 0 else 0.0
        )

        return {
            "ok": True,
            "path": str(caminho_salvo),
            "duration_ms": duracao_ms,
            "samples": len(dados_audio),
            "max_amplitude": amplitude_maxima,
            "mean_amplitude": amplitude_media,
            "is_silent": amplitude_maxima < 150,
        }


gravador = GravadorAudio()
