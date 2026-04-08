#!/usr/bin/env python3
import argparse
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

try:
    from common.costes import record_tts_chars
except ImportError:
    from costes import record_tts_chars

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


CARTESIA_API_KEY = os.getenv("CARTESIA_API_KEY", "sk_car_QNFQZZnFknGL35REqaKgH5").strip()
CARTESIA_URL = os.getenv("CARTESIA_URL", "https://api.cartesia.ai/tts/bytes").strip()
CARTESIA_VERSION = os.getenv("CARTESIA_VERSION", "2025-04-16").strip()
CARTESIA_MODEL_ID = os.getenv("CARTESIA_MODEL_ID", "sonic-2-2025-06-11").strip()
CARTESIA_VOICE_ID = os.getenv("CARTESIA_VOICE_ID", "ccfea4bf-b3f4-421e-87ed-dd05dae01431").strip()
CARTESIA_LANGUAGE = os.getenv("CARTESIA_LANGUAGE", "es").strip()
CARTESIA_TIMEOUT_S = float(os.getenv("CARTESIA_TIMEOUT_S", "20"))
CARTESIA_SAMPLE_RATE = int(os.getenv("CARTESIA_SAMPLE_RATE", "16000"))
CARTESIA_CONTAINER = os.getenv("CARTESIA_CONTAINER", "wav").strip().lower()
CARTESIA_ENCODING = os.getenv("CARTESIA_ENCODING", "pcm_s16le").strip().lower()
CARTESIA_VOLUME = float(os.getenv("CARTESIA_VOLUME", "1.0"))
CARTESIA_SPEED = float(os.getenv("CARTESIA_SPEED", "1.0"))
CARTESIA_EMOTION = os.getenv("CARTESIA_EMOTION", "").strip()
CARTESIA_SAVE = os.getenv("CARTESIA_SAVE", "0").strip() == "1"


def synthesize_text_cartesia(text: str) -> bytes:
    if not CARTESIA_API_KEY:
        raise RuntimeError("Falta CARTESIA_API_KEY en el entorno")
    if not CARTESIA_VOICE_ID:
        raise RuntimeError("Falta CARTESIA_VOICE_ID en el entorno")

    text = (text or "").strip()
    if not text:
        return b""

    headers = {
        "X-API-Key": CARTESIA_API_KEY,
        "Cartesia-Version": CARTESIA_VERSION,
        "Content-Type": "application/json",
        "Accept": "audio/wav",
    }

    output_format = {
        "container": CARTESIA_CONTAINER,
        "sample_rate": CARTESIA_SAMPLE_RATE,
    }
    if CARTESIA_CONTAINER in {"wav", "raw"}:
        output_format["encoding"] = CARTESIA_ENCODING

    payload = {
        "model_id": CARTESIA_MODEL_ID,
        "transcript": text,
        "voice": {
            "mode": "id",
            "id": CARTESIA_VOICE_ID,
        },
        "output_format": output_format,
        "save": CARTESIA_SAVE,
    }

    if CARTESIA_LANGUAGE:
        payload["language"] = CARTESIA_LANGUAGE

    generation_config = {
        "volume": CARTESIA_VOLUME,
        "speed": CARTESIA_SPEED,
    }
    if CARTESIA_EMOTION:
        generation_config["emotion"] = CARTESIA_EMOTION
    payload["generation_config"] = generation_config

    response = requests.post(
        CARTESIA_URL,
        headers=headers,
        json=payload,
        timeout=CARTESIA_TIMEOUT_S,
    )
    if response.status_code >= 300:
        raise RuntimeError(f"Cartesia TTS {response.status_code}: {response.text}")

    record_tts_chars(text)
    return response.content


def main():
    parser = argparse.ArgumentParser(description="Prueba rapida de Cartesia TTS")
    parser.add_argument(
        "text",
        nargs="?",
        default="Hola, soy Lucia, la secretaria virtual de tu administracion. En que puedo ayudarte?",
        help="Texto a sintetizar",
    )
    parser.add_argument(
        "--out",
        default="./tmp/cartesia.wav",
        help="Ruta del archivo de salida WAV",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    audio_bytes = synthesize_text_cartesia(args.text)
    synth_ms = (time.perf_counter() - t0) * 1000.0

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(audio_bytes)

    print(f"Audio generado: {out_path}")
    print(f"Bytes escritos: {len(audio_bytes)}")
    print(f"Tiempo de sintesis: {synth_ms:.0f} ms")


if __name__ == "__main__":
    main()
