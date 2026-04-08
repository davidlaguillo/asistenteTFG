import asyncio
import base64
import io
import json
import logging
import os
import wave
from typing import AsyncIterator

import aiohttp
import audioop
import requests

from common.costes import record_tts_chars
from common.utils import timed_block

log = logging.getLogger("DeepgramARI-RT")

INWORLD_TIMEOUT_S = float(os.getenv("INWORLD_TIMEOUT_S", "15"))
INWORLD_STREAM_TIMEOUT_S = float(os.getenv("INWORLD_STREAM_TIMEOUT_S", str(INWORLD_TIMEOUT_S)))

INWORLD_RUNTIME_BASE64_CREDENTIAL = os.getenv("INWORLD_BASE64", "").strip()

INWORLD_VOICE_ID = os.getenv("INWORLD_VOICE_ID", "Miguel")
INWORLD_MODEL_ID = os.getenv("INWORLD_MODEL_ID", "inworld-tts-1.5-mini")

INWORLD_AUDIO_ENCODING = os.getenv("INWORLD_AUDIO_ENCODING", "LINEAR16")
INWORLD_SAMPLE_RATE = int(os.getenv("INWORLD_SAMPLE_RATE", "16000"))
INWORLD_TEMPERATURE = float(os.getenv("INWORLD_TEMPERATURE", "1.1"))

INWORLD_URL = os.getenv("INWORLD_URL", "https://api.inworld.ai/tts/v1/voice").strip() or "https://api.inworld.ai/tts/v1/voice"
INWORLD_STREAM_URL = os.getenv("INWORLD_STREAM_URL", "https://api.inworld.ai/tts/v1/voice:stream").strip() or "https://api.inworld.ai/tts/v1/voice:stream"


def _build_headers() -> dict[str, str]:
    if not INWORLD_RUNTIME_BASE64_CREDENTIAL:
        raise RuntimeError("Falta INWORLD_BASE64 en el entorno")
    return {
        "Authorization": f"Basic {INWORLD_RUNTIME_BASE64_CREDENTIAL}",
        "Content-Type": "application/json",
    }


def _build_payload(text: str) -> dict:
    return {
        "text": text,
        "voiceId": INWORLD_VOICE_ID,
        "modelId": INWORLD_MODEL_ID,
        "audioConfig": {
            "audioEncoding": INWORLD_AUDIO_ENCODING,
            "sampleRateHertz": INWORLD_SAMPLE_RATE,
            "speakingRate": 1.1,
        },
        "temperature": INWORLD_TEMPERATURE,
    }


def synthesize_text_inworld(text: str) -> bytes:
    """POST /tts/v1/voice y devuelve bytes de audio decodificados (WAV si LINEAR16)."""
    text = (text or "").strip()
    if not text:
        return b""

    with timed_block("TTS_INWORLD"):
        r = requests.post(
            INWORLD_URL,
            headers=_build_headers(),
            json=_build_payload(text),
            timeout=INWORLD_TIMEOUT_S,
        )
        if r.status_code >= 300:
            raise RuntimeError(f"Inworld TTS {r.status_code}: {r.text}")

        data = r.json()
        audio_b64 = data.get("audioContent")
        if not audio_b64:
            raise RuntimeError(f"Respuesta sin audioContent: {data}")

        record_tts_chars(text)
        return base64.b64decode(audio_b64)


def _wav_bytes_to_pcm16_mono(audio_bytes: bytes) -> tuple[int, bytes]:
    if not audio_bytes:
        return (0, b"")

    with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
        nchannels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        pcm = wf.readframes(wf.getnframes())

    if nchannels == 2:
        pcm = audioop.tomono(pcm, sampwidth, 0.5, 0.5)
    elif nchannels != 1:
        raise RuntimeError(f"WAV con canales no soportados: {nchannels}")

    if sampwidth != 2:
        pcm = audioop.lin2lin(pcm, sampwidth, 2)

    return (framerate, pcm)


def _extract_chunk_audio(obj: dict) -> tuple[int, bytes]:
    if not isinstance(obj, dict):
        return (0, b"")

    err = obj.get("error")
    if isinstance(err, dict) and err:
        message = err.get("message") or err.get("details") or str(err)
        raise RuntimeError(f"Inworld TTS stream error: {message}")

    result = obj.get("result") or {}
    if not isinstance(result, dict):
        return (0, b"")

    status = result.get("status") or {}
    if isinstance(status, dict):
        code = int(status.get("code") or 0)
        if code != 0:
            raise RuntimeError(f"Inworld TTS stream status={code}: {status.get('message') or status}")

    audio_b64 = result.get("audioContent")
    if not audio_b64 and isinstance(result.get("audioChunk"), dict):
        audio_b64 = result["audioChunk"].get("audioContent")

    if not audio_b64:
        return (0, b"")

    wav_bytes = base64.b64decode(audio_b64)
    return _wav_bytes_to_pcm16_mono(wav_bytes)


def _extract_json_objects(data: bytes) -> tuple[list[dict], int]:
    decoder = json.JSONDecoder()
    text = data.decode("utf-8", errors="ignore")
    idx = 0
    consumed_chars = 0
    objs: list[dict] = []
    n = len(text)

    while idx < n:
        while idx < n and text[idx].isspace():
            idx += 1
        if idx >= n:
            consumed_chars = idx
            break
        try:
            obj, next_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            break
        objs.append(obj)
        idx = next_idx
        consumed_chars = idx

    consumed_bytes = len(text[:consumed_chars].encode("utf-8"))
    return objs, consumed_bytes


async def stream_tts_inworld(text: str) -> AsyncIterator[tuple[bytes, int]]:
    text = (text or "").strip()
    if not text:
        return

    headers = _build_headers()
    payload = _build_payload(text)
    timeout = aiohttp.ClientTimeout(total=INWORLD_STREAM_TIMEOUT_S)
    recorded_chars = False

    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(INWORLD_STREAM_URL, headers=headers, json=payload) as resp:
            if resp.status >= 300:
                body = await resp.text()
                raise RuntimeError(f"Inworld TTS stream {resp.status}: {body}")

            pending = bytearray()
            async for chunk in resp.content.iter_any():
                if not chunk:
                    continue
                pending.extend(chunk)

                objs, consumed = _extract_json_objects(bytes(pending))
                for obj in objs:
                    sample_rate, pcm = _extract_chunk_audio(obj)
                    if not pcm or sample_rate <= 0:
                        continue
                    if not recorded_chars:
                        record_tts_chars(text)
                        recorded_chars = True
                    yield (pcm, sample_rate)

                if consumed:
                    del pending[:consumed]

            if pending:
                objs, _ = _extract_json_objects(bytes(pending))
                for obj in objs:
                    sample_rate, pcm = _extract_chunk_audio(obj)
                    if not pcm or sample_rate <= 0:
                        continue
                    if not recorded_chars:
                        record_tts_chars(text)
                        recorded_chars = True
                    yield (pcm, sample_rate)
