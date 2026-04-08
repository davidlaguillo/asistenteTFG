# core/tts_async.py
import os
import io
import wave
import time
import logging
import requests
import numpy as np

from common.costes import record_tts_chars

log = logging.getLogger("DeepgramARI-RT")

ASYNC_API_KEY = os.getenv("ASYNC_API_KEY", "")
ASYNC_VOICE_ID = os.getenv("ASYNC_VOICE_ID", "")
ASYNC_MODEL_ID = os.getenv("ASYNC_MODEL_ID", "async_flash_v1.0")
ASYNC_API_VERSION = os.getenv("ASYNC_API_VERSION", "v1")
ASYNC_TIMEOUT_S = float(os.getenv("ASYNC_TIMEOUT_S", "20"))
ASYNC_BASE_URL = os.getenv("ASYNC_BASE_URL", "https://api.async.com")
ASYNC_LANGUAGE = os.getenv("ASYNC_LANGUAGE", "").strip()


def _resample_linear_float32_mono(
    audio: np.ndarray,
    in_sample_rate: int,
    out_sample_rate: int,
) -> np.ndarray:
    """
    Re-muestrea audio mono float32 usando interpolación lineal.
    """
    if audio.size == 0 or in_sample_rate == out_sample_rate:
        return audio.astype(np.float32, copy=False)

    in_len = audio.shape[0]
    out_len = max(1, int(round(in_len * out_sample_rate / in_sample_rate)))

    x_old = np.arange(in_len, dtype=np.float64)
    x_new = np.linspace(0, in_len - 1, num=out_len, dtype=np.float64)

    out = np.interp(x_new, x_old, audio.astype(np.float64, copy=False))
    return out.astype(np.float32, copy=False)


def _float32_mono_to_wav_bytes(audio: np.ndarray, sample_rate: int = 16000) -> bytes:
    """
    Convierte float32 mono [-1, 1] a WAV PCM 16-bit mono.
    """
    if audio.size == 0:
        return b""

    audio = np.nan_to_num(audio, nan=0.0, posinf=1.0, neginf=-1.0)
    audio = np.clip(audio, -1.0, 1.0)

    pcm16 = (audio * 32767.0).astype("<i2")

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)   # int16
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())

    return buf.getvalue()


def _raw_f32le_to_wav_bytes(
    raw_audio_bytes: bytes,
    in_sample_rate: int = 44100,
    out_sample_rate: int = 16000,
) -> bytes:
    """
    Convierte RAW PCM float32 little-endian mono a WAV PCM 16-bit mono.
    """
    if not raw_audio_bytes:
        return b""

    audio = np.frombuffer(raw_audio_bytes, dtype="<f4")
    if audio.size == 0:
        return b""

    audio = _resample_linear_float32_mono(
        audio,
        in_sample_rate=in_sample_rate,
        out_sample_rate=out_sample_rate,
    )

    return _float32_mono_to_wav_bytes(audio, sample_rate=out_sample_rate)


def synthesize_text_async(text: str) -> bytes:
    """
    Genera audio con Async y devuelve WAV bytes (16 kHz mono PCM).
    """
    if not ASYNC_API_KEY:
        raise RuntimeError("Falta ASYNC_API_KEY en el entorno")
    if not ASYNC_VOICE_ID:
        raise RuntimeError("Falta ASYNC_VOICE_ID en el entorno")

    text = (text or "").strip()
    if not text:
        return b""

    url = f"{ASYNC_BASE_URL}/text_to_speech"
    headers = {
        "x-api-key": ASYNC_API_KEY,
        "version": ASYNC_API_VERSION,
        "Content-Type": "application/json",
    }

    payload = {
        "model_id": ASYNC_MODEL_ID,
        "transcript": text,
        "voice": {
            "mode": "id",
            "id": ASYNC_VOICE_ID,
        },
        "output_format": {
            "container": "raw",
            "encoding": "pcm_f32le",
            "sample_rate": 44100,
        },
    }

    if ASYNC_LANGUAGE:
        payload["language"] = ASYNC_LANGUAGE

    t0 = time.perf_counter()

    r = requests.post(
        url,
        headers=headers,
        json=payload,
        timeout=ASYNC_TIMEOUT_S,
    )

    t1 = time.perf_counter()

    if r.status_code == 401:
        raise RuntimeError(f"Async TTS 401: API key no válida. Respuesta: {r.text}")
    if r.status_code == 404:
        raise RuntimeError(
            f"Async TTS 404: voice no encontrada o versión inválida. Respuesta: {r.text}"
        )
    if r.status_code == 429:
        raise RuntimeError(
            f"Async TTS 429: límite de uso o concurrencia alcanzado. Respuesta: {r.text}"
        )
    if r.status_code >= 300:
        raise RuntimeError(f"Async TTS {r.status_code}: {r.text}")

    content_type = (r.headers.get("Content-Type") or "").lower()
    if "application/json" in content_type:
        raise RuntimeError(f"Async devolvió JSON en vez de audio: {r.text[:1000]}")

    t2 = time.perf_counter()
    wav_bytes = _raw_f32le_to_wav_bytes(
        r.content,
        in_sample_rate=44100,
        out_sample_rate=16000,
    )
    t3 = time.perf_counter()

    record_tts_chars(text)

    http_ms = (t1 - t0) * 1000
    prep_ms = (t2 - t1) * 1000
    conv_ms = (t3 - t2) * 1000
    total_ms = (t3 - t0) * 1000

    log.info(
        "[TTS_ASYNC] http_ms=%.0f prep_ms=%.0f convert_ms=%.0f total_ms=%.0f "
        "text_len=%d raw_bytes=%d wav_bytes=%d content_type=%s",
        http_ms,
        prep_ms,
        conv_ms,
        total_ms,
        len(text),
        len(r.content),
        len(wav_bytes),
        content_type or "-",
    )

    return wav_bytes