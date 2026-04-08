# core/tts_vocu.py
import os
import time
import shutil
import tempfile
import subprocess
import requests

from common.utils import timed_block
from common.costes import record_tts_chars

VOCU_API_KEY = os.getenv("VOCU_API_KEY", "")
VOCU_VOICE_ID = os.getenv("VOCU_VOICE_ID", "0909f72f-bd78-45ab-9dd1-4a066e6252cb")   # usa idForGenerate
VOCU_PROMPT_ID = os.getenv("VOCU_PROMPT_ID", "default")
VOCU_TIMEOUT_S = float(os.getenv("VOCU_TIMEOUT_S", "20"))
VOCU_BASE_URL = os.getenv("VOCU_BASE_URL", "https://v1.vocu.ai")

VOCU_POLL_INTERVAL_S = float(os.getenv("VOCU_POLL_INTERVAL_S", "0.35"))
VOCU_MAX_WAIT_S = float(os.getenv("VOCU_MAX_WAIT_S", "12"))

DEFAULT_VOCU_SETTINGS = {
    "preset": os.getenv("VOCU_PRESET", "balance"),
    "break_clone": os.getenv("VOCU_BREAK_CLONE", "1") == "1",
    "language": os.getenv("VOCU_LANGUAGE", "auto"),
    "vivid": os.getenv("VOCU_VIVID", "0") == "1",
    "emo_switch": [
        int(os.getenv("VOCU_EMO_0", "0")),
        int(os.getenv("VOCU_EMO_1", "0")),
        int(os.getenv("VOCU_EMO_2", "0")),
        int(os.getenv("VOCU_EMO_3", "0")),
        int(os.getenv("VOCU_EMO_4", "0")),
    ],
    "speechRate": float(os.getenv("VOCU_SPEECH_RATE", "1")),
    "flash": os.getenv("VOCU_FLASH", "0") == "1",
    "stream": False,
    "seed": int(os.getenv("VOCU_SEED", "-1")),
}

def _headers() -> dict:
    return {
        "Authorization": f"Bearer {VOCU_API_KEY}",
        "Content-Type": "application/json",
    }

def _mp3_to_wav_bytes_ffmpeg(mp3_bytes: bytes, sample_rate: int = 16000) -> bytes:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg no está instalado en el sistema")

    with tempfile.TemporaryDirectory() as td:
        in_mp3 = os.path.join(td, "in.mp3")
        out_wav = os.path.join(td, "out.wav")

        with open(in_mp3, "wb") as f:
            f.write(mp3_bytes)

        cmd = [
            "ffmpeg", "-y",
            "-i", in_mp3,
            "-ac", "1",
            "-ar", str(sample_rate),
            "-c:a", "pcm_s16le",
            out_wav,
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode != 0:
            raise RuntimeError(
                f"ffmpeg falló al convertir MP3->WAV: "
                f"{proc.stderr.decode(errors='ignore')[:1200]}"
            )

        with open(out_wav, "rb") as f:
            return f.read()

def _extract_task_id(create_json: dict) -> str:
    data = create_json.get("data")
    if isinstance(data, dict) and data.get("id"):
        return data["id"]
    if create_json.get("id"):
        return create_json["id"]
    raise RuntimeError(f"No se pudo extraer task_id de la respuesta de Vocu: {create_json}")

def _extract_audio_url_from_task(task_json: dict) -> str:
    data = task_json.get("data", task_json)
    if not isinstance(data, dict):
        return ""

    metadata = data.get("metadata") or {}
    contents = metadata.get("contents") or []

    if contents and isinstance(contents[0], dict):
        return (contents[0].get("audio") or "").strip()

    return (metadata.get("audio") or "").strip()

def _extract_status(task_json: dict) -> str:
    data = task_json.get("data", task_json)
    if isinstance(data, dict):
        return str(data.get("status") or "").strip().lower()
    return ""

def _get_task_detail(task_id: str) -> dict:
    url = f"{VOCU_BASE_URL}/api/tts/generate/{task_id}"
    r = requests.get(url, headers=_headers(), timeout=VOCU_TIMEOUT_S)

    if r.status_code >= 300:
        raise RuntimeError(f"Vocu task detail {r.status_code}: {r.text}")

    return r.json()

def _wait_until_generated(task_id: str) -> str:
    deadline = time.monotonic() + VOCU_MAX_WAIT_S
    last_status = ""

    while time.monotonic() < deadline:
        task_json = _get_task_detail(task_id)
        status = _extract_status(task_json)
        audio_url = _extract_audio_url_from_task(task_json)

        if audio_url:
            return audio_url

        if status in {"failed", "error", "cancelled", "canceled"}:
            raise RuntimeError(f"Vocu task {task_id} terminó en estado no válido: {status}")

        last_status = status or "unknown"
        time.sleep(VOCU_POLL_INTERVAL_S)

    raise RuntimeError(
        f"Timeout esperando generación async de Vocu. task_id={task_id}, "
        f"último estado={last_status}"
    )

def synthesize_text_vocu(text: str) -> bytes:
    if not VOCU_API_KEY:
        raise RuntimeError("Falta VOCU_API_KEY en el entorno")
    if not VOCU_VOICE_ID:
        raise RuntimeError("Falta VOCU_VOICE_ID en el entorno")

    text = (text or "").strip()
    if not text:
        return b""

    create_url = f"{VOCU_BASE_URL}/api/tts/generate"
    payload = {
        "contents": [
            {
                "voiceId": VOCU_VOICE_ID,
                "text": text,
                "promptId": VOCU_PROMPT_ID,
                **DEFAULT_VOCU_SETTINGS,
            }
        ],
        "srt": False,
    }

    with timed_block("TTS_VOCU"):
        r = requests.post(
            create_url,
            headers=_headers(),
            json=payload,
            timeout=VOCU_TIMEOUT_S,
        )

        if r.status_code >= 300:
            raise RuntimeError(f"Vocu async {r.status_code}: {r.text}")

        create_json = r.json()

        # importante: comprobar status lógico también
        if create_json.get("status") != 200:
            raise RuntimeError(f"Vocu async error lógico: {create_json}")

        task_id = _extract_task_id(create_json)
        audio_url = _wait_until_generated(task_id)

        mp3_resp = requests.get(audio_url, timeout=VOCU_TIMEOUT_S)
        if mp3_resp.status_code >= 300:
            raise RuntimeError(
                f"Error descargando MP3 de Vocu {mp3_resp.status_code}: "
                f"{mp3_resp.text[:300]}"
            )

        record_tts_chars(text)
        return _mp3_to_wav_bytes_ffmpeg(mp3_resp.content, sample_rate=16000)