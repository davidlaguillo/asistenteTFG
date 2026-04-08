import argparse
import time
import logging
import base64
import os
import requests
from pathlib import Path

from common.costes import record_tts_chars

log = logging.getLogger("DeepgramARI-RT")

CHATTERBOX_API_KEY = os.getenv("CHATTERBOX_API_KEY", "").strip()
CHATTERBOX_PROJECT_UUID = os.getenv("CHATTERBOX_PROJECT_UUID", "").strip()
CHATTERBOX_VOICE_UUID = os.getenv("CHATTERBOX_VOICE_UUID", "43aa2f9b").strip()
CHATTERBOX_URL = os.getenv("CHATTERBOX_URL", "https://f.cluster.resemble.ai/synthesize").strip()
CHATTERBOX_TIMEOUT_S = float(os.getenv("CHATTERBOX_TIMEOUT_S", "20"))
CHATTERBOX_SAMPLE_RATE = int(os.getenv("CHATTERBOX_SAMPLE_RATE", "16000"))
CHATTERBOX_OUTPUT_FORMAT = os.getenv("CHATTERBOX_OUTPUT_FORMAT", "wav").strip().lower()
CHATTERBOX_PRECISION = os.getenv("CHATTERBOX_PRECISION", "PCM_16").strip()

def synthesize_text_chatterbox(text: str) -> bytes:
    if not CHATTERBOX_API_KEY:
        raise RuntimeError("Falta CHATTERBOX_API_KEY en el entorno")
    if not CHATTERBOX_VOICE_UUID:
        raise RuntimeError("Falta CHATTERBOX_VOICE_UUID en el entorno")

    text = (text or "").strip()
    if not text:
        return b""

    headers = {
        "Authorization": f"Bearer {CHATTERBOX_API_KEY}",
        "Content-Type": "application/json",
    }

    payload = {
        "voice_uuid": CHATTERBOX_VOICE_UUID,
        "data": text,
        "sample_rate": CHATTERBOX_SAMPLE_RATE,
        "output_format": CHATTERBOX_OUTPUT_FORMAT,
        "precision": CHATTERBOX_PRECISION,
    }
    if CHATTERBOX_PROJECT_UUID:
        payload["project_uuid"] = CHATTERBOX_PROJECT_UUID

    t0 = time.perf_counter()
    response = requests.post(
        CHATTERBOX_URL,
        headers=headers,
        json=payload,
        timeout=CHATTERBOX_TIMEOUT_S,
    )
    t1 = time.perf_counter()

    if response.status_code >= 300:
        raise RuntimeError(f"Chatterbox TTS {response.status_code}: {response.text}")

    data = response.json()
    t2 = time.perf_counter()

    if not data.get("success"):
        raise RuntimeError(f"Chatterbox TTS failed: {data}")

    audio_b64 = data.get("audio_content")
    if not audio_b64:
        raise RuntimeError(f"Respuesta sin audio_content: {data}")

    audio_bytes = base64.b64decode(audio_b64)
    t3 = time.perf_counter()

    record_tts_chars(text)

    log.info(
        "[TTS_CHATTERBOX] http_ms=%.0f json_ms=%.0f b64_ms=%.0f total_ms=%.0f text_len=%d audio_bytes=%d",
        (t1 - t0) * 1000,
        (t2 - t1) * 1000,
        (t3 - t2) * 1000,
        (t3 - t0) * 1000,
        len(text),
        len(audio_bytes),
    )

    return audio_bytes

def main():
    parser = argparse.ArgumentParser(description="Prueba rápida de Chatterbox/Resemble TTS")
    parser.add_argument(
        "text",
        nargs="?",
        default="Hola, soy Lucía, la secretaria virtual de tu administración. ¿En qué puedo ayudarte?",
        help="Texto a sintetizar",
    )
    parser.add_argument(
        "--out",
        default="./tmp/chatterbox.wav",
        help="Ruta del archivo de salida WAV",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    audio_bytes = synthesize_text_chatterbox(args.text)
    synth_ms = (time.perf_counter() - t0) * 1000.0
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(audio_bytes)

    print(f"Audio generado: {out_path}")
    print(f"Bytes escritos: {len(audio_bytes)}")
    print(f"Tiempo de síntesis: {synth_ms:.0f} ms")


if __name__ == "__main__":
    main()
