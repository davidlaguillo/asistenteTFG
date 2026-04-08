import asyncio
import io
import logging
import os
import wave
from dataclasses import dataclass
from typing import AsyncIterator

import audioop

from .tts_async import synthesize_text_async
from .tts_cartesia import synthesize_text_cartesia
from .tts_chatterbox import synthesize_text_chatterbox
from .tts_elevenlabs import synthesize_text_elevenlabs
from .tts_inworld import stream_tts_inworld, synthesize_text_inworld
from .tts_qwen3tts import stream_tts_qwen3tts, synthesize_text_qwen3tts
from .tts_vocu import synthesize_text_vocu

log = logging.getLogger("DeepgramARI-RT")

TTS_PROVIDER = os.getenv("TTS_PROVIDER", "piper").lower()
TTS_PROVIDER_MODE = os.getenv("TTS_PROVIDER_MODE", "auto").strip().lower()
TTS_STREAM_PCM_CHUNK_MS = int(os.getenv("TTS_STREAM_PCM_CHUNK_MS", "40"))


@dataclass(slots=True)
class TTSChunk:
    audio_bytes: bytes
    sample_rate: int
    encoding: str = "pcm_s16le"
    is_final: bool = False
    error: str | None = None


def synthesize_piper(text: str) -> bytes | None:
    return None


def _get_provider_name() -> str:
    return (os.getenv("TTS_PROVIDER", TTS_PROVIDER) or "piper").strip().lower()


def synthesize_text(text: str) -> bytes:
    provider = _get_provider_name()

    if provider == "chatterbox":
        return synthesize_text_chatterbox(text)
    if provider == "elevenlabs":
        return synthesize_text_elevenlabs(text)
    if provider == "inworld":
        return synthesize_text_inworld(text)
    if provider == "vocu":
        return synthesize_text_vocu(text)
    if provider == "async":
        return synthesize_text_async(text)
    if provider == "qwen3tts":
        return synthesize_text_qwen3tts(text)
    if provider == "cartesia":
        return synthesize_text_cartesia(text)
    return synthesize_piper(text) or b""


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
        nchannels = 1
    elif nchannels != 1:
        raise RuntimeError(f"WAV con canales no soportados: {nchannels}")

    if sampwidth != 2:
        pcm = audioop.lin2lin(pcm, sampwidth, 2)

    return (framerate, pcm)


def _iter_pcm_chunks(pcm: bytes, sample_rate: int):
    chunk_ms = max(20, min(TTS_STREAM_PCM_CHUNK_MS, 200))
    bytes_per_ms = max(2, int(sample_rate * 2 / 1000))
    chunk_size = max(320, bytes_per_ms * chunk_ms)
    if chunk_size % 2:
        chunk_size += 1

    for offset in range(0, len(pcm), chunk_size):
        yield pcm[offset: offset + chunk_size]


async def _buffered_to_stream(text: str) -> AsyncIterator[TTSChunk]:
    try:
        audio_bytes = await asyncio.to_thread(synthesize_text, text)
        if not audio_bytes:
            yield TTSChunk(audio_bytes=b"", sample_rate=0, is_final=True, error="empty_tts_audio")
            return

        sample_rate, pcm = _wav_bytes_to_pcm16_mono(audio_bytes)
        if not pcm or sample_rate <= 0:
            yield TTSChunk(audio_bytes=b"", sample_rate=sample_rate, is_final=True, error="invalid_tts_audio")
            return

        for part in _iter_pcm_chunks(pcm, sample_rate):
            if part:
                yield TTSChunk(audio_bytes=part, sample_rate=sample_rate)

        yield TTSChunk(audio_bytes=b"", sample_rate=sample_rate, is_final=True)
    except Exception as exc:
        log.exception("[TTS_STREAM] buffered_to_stream error")
        yield TTSChunk(audio_bytes=b"", sample_rate=0, is_final=True, error=repr(exc))


async def stream_tts(text: str) -> AsyncIterator[TTSChunk]:
    mode = (os.getenv("TTS_PROVIDER_MODE", TTS_PROVIDER_MODE) or "auto").strip().lower()
    provider = _get_provider_name()

    if mode not in {"auto", "streaming", "buffered"}:
        mode = "auto"

    if provider == "qwen3tts" and mode in {"auto", "streaming"}:
        last_sample_rate = 0
        try:
            async for audio_bytes, sample_rate in stream_tts_qwen3tts(text):
                last_sample_rate = sample_rate
                yield TTSChunk(audio_bytes=audio_bytes, sample_rate=sample_rate)

            yield TTSChunk(audio_bytes=b"", sample_rate=last_sample_rate, is_final=True)
            return
        except Exception as exc:
            log.warning(
                "[TTS_STREAM] provider=%s native streaming failed; falling back to buffered path: %s",
                provider,
                exc,
            )

    if provider == "inworld" and mode == "streaming":
        last_sample_rate = 0
        try:
            async for audio_bytes, sample_rate in stream_tts_inworld(text):
                last_sample_rate = sample_rate
                yield TTSChunk(audio_bytes=audio_bytes, sample_rate=sample_rate)

            yield TTSChunk(audio_bytes=b"", sample_rate=last_sample_rate, is_final=True)
            return
        except Exception as exc:
            log.warning(
                "[TTS_STREAM] provider=%s native realtime streaming failed; falling back to buffered path: %s",
                provider,
                exc,
            )

    elif mode == "streaming":
        log.warning(
            "[TTS_STREAM] provider=%s requested streaming mode but no native streaming provider is implemented yet; using buffered adapter",
            provider,
        )

    async for chunk in _buffered_to_stream(text):
        yield chunk
