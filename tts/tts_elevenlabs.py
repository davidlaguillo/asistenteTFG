# core/tts_elevenlabs.py
import os
import io
import wave
import requests

from common.utils import timed_block
from common.costes import record_tts_chars

ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID_1", "")
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")  # pon el tuyo si quieres
ELEVENLABS_TIMEOUT_S = float(os.getenv("ELEVENLABS_TIMEOUT_S", "15"))

# Puedes ajustar esto por env también si te interesa
DEFAULT_VOICE_SETTINGS = {
    "stability": float(os.getenv("ELEVENLABS_STABILITY", "0.5")),
    "similarity_boost": float(os.getenv("ELEVENLABS_SIMILARITY_BOOST", "0.75")),
    "style": float(os.getenv("ELEVENLABS_STYLE", "0.0")),
    "use_speaker_boost": os.getenv("ELEVENLABS_SPEAKER_BOOST", "1") == "1",
}

def _pcm16_to_wav_bytes(pcm_s16le: bytes, sample_rate: int = 16000) -> bytes:
    """Encapsula PCM S16LE mono en un WAV (PCM)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)      # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_s16le)
    return buf.getvalue()

def synthesize_text_elevenlabs(text: str) -> bytes:
    """
    Genera audio con ElevenLabs y devuelve WAV bytes (16 kHz mono PCM),
    para que tu pipeline actual (sox -> 8k) siga igual.
    """
    if not ELEVENLABS_API_KEY:
        raise RuntimeError("Falta ELEVENLABS_API_KEY en el entorno")
    if not ELEVENLABS_VOICE_ID:
        raise RuntimeError("Falta ELEVENLABS_VOICE_ID en el entorno")

    text = (text or "").strip()
    if not text:
        return b""

    url = f"https://api.elevenlabs.io/v1/text-to-speech/{ELEVENLABS_VOICE_ID}"
    params = {
        "output_format": "pcm_16000",  # formato soportado por el endpoint :contentReference[oaicite:1]{index=1}
    }
    headers = {
        "xi-api-key": ELEVENLABS_API_KEY,  # header requerido :contentReference[oaicite:2]{index=2}
        "Accept": "audio/pcm",
        "Content-Type": "application/json",
    }
    payload = {
        "text": text,
        "model_id": ELEVENLABS_MODEL_ID,    # model_id va en el body :contentReference[oaicite:3]{index=3}
        "voice_settings": dict(DEFAULT_VOICE_SETTINGS),
    }

    with timed_block("TTS_ELEVENLABS"):
        r = requests.post(url, params=params, headers=headers, json=payload, timeout=ELEVENLABS_TIMEOUT_S)
        if r.status_code >= 300:
            # Ayuda mucho loguear r.text cuando falle
            raise RuntimeError(f"ElevenLabs TTS {r.status_code}: {r.text}")

        record_tts_chars(text)

        pcm = r.content
        return _pcm16_to_wav_bytes(pcm, sample_rate=16000)
