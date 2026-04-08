import asyncio
import io
import json
import logging
import os
import struct
import wave
from typing import AsyncIterator
from urllib.parse import urlparse, urlunparse

import numpy as np
import requests
import websockets

from common.costes import record_tts_chars

log = logging.getLogger("DeepgramARI-RT")

DEFAULT_QWEN3TTS_URL = "http://10.0.7.4:8880/api/tts"
DEFAULT_QWEN3TTS_WS_URL = "ws://10.0.7.4:8880/ws/tts"
QWEN3TTS_URL = os.getenv("QWEN3TTS_URL", "").strip() or DEFAULT_QWEN3TTS_URL
QWEN3TTS_WS_URL = os.getenv("QWEN3TTS_WS_URL", "").strip() or DEFAULT_QWEN3TTS_WS_URL
QWEN3TTS_TIMEOUT_S = float(os.getenv("QWEN3TTS_TIMEOUT_S", "20"))
QWEN3TTS_WS_TIMEOUT_S = float(os.getenv("QWEN3TTS_WS_TIMEOUT_S", str(QWEN3TTS_TIMEOUT_S)))
QWEN3TTS_API_KEY = os.getenv("QWEN3TTS_API_KEY", "").strip()
QWEN3TTS_LANGUAGE = os.getenv("QWEN3TTS_LANGUAGE", "Spanish").strip() or "Spanish"


def _resolve_qwen3tts_ws_url() -> str:
    if QWEN3TTS_WS_URL:
        return QWEN3TTS_WS_URL

    parsed = urlparse(QWEN3TTS_URL)
    if not parsed.netloc:
        return DEFAULT_QWEN3TTS_WS_URL

    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunparse((scheme, parsed.netloc, "/ws/tts", "", "", ""))


def _is_valid_wav_bytes(audio_bytes: bytes) -> bool:
    if not audio_bytes:
        return False

    try:
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            return wf.getnframes() >= 0
    except wave.Error:
        return False


def _fallback_to_piper(text: str, reason: str) -> bytes:
    from .tts import synthesize_piper

    log.warning("[TTS_QWEN3TTS] fallback_to_piper reason=%s", reason)
    return synthesize_piper(text)


def _decode_ws_audio_frame(message: bytes) -> tuple[int, bytes]:
    if len(message) < 8:
        raise RuntimeError(f"Qwen3TTS WS frame demasiado corto: {len(message)} bytes")

    sample_rate = struct.unpack_from("<I", message, 0)[0]
    pcm_len = struct.unpack_from("<I", message, 4)[0]
    payload = memoryview(message)[8 : 8 + pcm_len]

    if pcm_len <= 0:
        return (sample_rate, b"")
    if len(payload) != pcm_len:
        raise RuntimeError(
            f"Qwen3TTS WS frame incompleto: esperado={pcm_len} recibido={len(payload)}"
        )
    if pcm_len % 4 != 0:
        raise RuntimeError(f"Qwen3TTS WS pcm_len invalido: {pcm_len}")

    pcm_f32 = np.frombuffer(payload, dtype="<f4")
    if pcm_f32.size == 0:
        return (sample_rate, b"")

    pcm_f32 = np.nan_to_num(pcm_f32, nan=0.0, posinf=1.0, neginf=-1.0)
    pcm_f32 = np.clip(pcm_f32, -1.0, 1.0)
    pcm_i16 = (pcm_f32 * 32767.0).astype("<i2")
    return (sample_rate, pcm_i16.tobytes())


def synthesize_text_qwen3tts(text: str) -> bytes:
    text = (text or "").strip()
    if not text:
        return b""

    headers = {
        "Content-Type": "application/json",
    }

    try:
        response = requests.post(
            QWEN3TTS_URL,
            headers=headers,
            json={"text": text},
            timeout=QWEN3TTS_TIMEOUT_S,
        )
    except requests.RequestException as exc:
        return _fallback_to_piper(text, f"request_error:{exc.__class__.__name__}")

    if response.status_code >= 300:
        return _fallback_to_piper(text, f"http_{response.status_code}")

    audio_bytes = response.content
    if not _is_valid_wav_bytes(audio_bytes):
        return _fallback_to_piper(text, "invalid_wav_response")

    record_tts_chars(text)
    return audio_bytes


async def stream_tts_qwen3tts(
    text: str,
    language: str | None = None,
) -> AsyncIterator[tuple[bytes, int]]:
    text = (text or "").strip()
    if not text:
        return

    ws_url = _resolve_qwen3tts_ws_url()
    payload = {
        "text": text,
        "language": (language or QWEN3TTS_LANGUAGE or "Spanish").strip() or "Spanish",
    }

    headers = None
    if QWEN3TTS_API_KEY:
        headers = {"Authorization": f"Bearer {QWEN3TTS_API_KEY}"}

    recorded_chars = False

    try:
        async with websockets.connect(
            ws_url,
            additional_headers=headers,
            open_timeout=QWEN3TTS_WS_TIMEOUT_S,
            ping_interval=20,
            ping_timeout=20,
            max_size=None,
        ) as ws:
            await asyncio.wait_for(ws.send(json.dumps(payload)), timeout=QWEN3TTS_WS_TIMEOUT_S)

            while True:
                message = await asyncio.wait_for(ws.recv(), timeout=QWEN3TTS_WS_TIMEOUT_S)

                if isinstance(message, str):
                    if message == "DONE":
                        return
                    raise RuntimeError(f"Qwen3TTS WS server error: {message}")

                sample_rate, pcm_i16 = _decode_ws_audio_frame(message)
                if not pcm_i16:
                    continue

                if not recorded_chars:
                    record_tts_chars(text)
                    recorded_chars = True

                yield (pcm_i16, sample_rate)
    except asyncio.CancelledError:
        raise
