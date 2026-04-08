#!/usr/bin/env python3
import os
from dotenv import load_dotenv
load_dotenv("/opt/lucia_mcp/.env")

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
import subprocess
import sys
import threading
import re
import wave
import io

import math
from statistics import mean
import csv


from enum import Enum, auto
from typing import Optional, Any
from common.costes import CostTracker
from debug_panel import (
    configure_debug_hub,
    publish_runtime_event,
    register_call,
    update_call_snapshot,
)
from debug_panel.server import DebugServerHandle, start_debug_server

from decimal import Decimal
from common.costes import money
import contextvars


#PHOENIX
#from phoenix.otel import register
#from openinference.instrumentation import using_session


from urllib.parse import quote

import aiohttp
from aiohttp import BasicAuth, WSMsgType
from dotenv import load_dotenv
load_dotenv("/opt/lucia_mcp/.env")

import audioop  # deprecated en py3.13; ok en 3.11/3.12

from core.agent import (
    build_big_resolver,
    build_slot_extractor,
    build_small_agent,
    merge_nested_dict,
    normalize_committed_tool_effects,
    parse_runtime_tool_payload,
    tool_observation_success,
)
from core.agent_model import llm_base_primary, llm_base_secondary
from core.run_turn import cancel_preview_tasks, finalize_turn, start_turn
from tts import TTSChunk, stream_tts, synthesize_text
from langchain_core.messages import HumanMessage, AIMessage

# IMPORTANTE: registrar backend para tools (traspasar/colgar, caller/called, etc.)
from core.tools import configurar_backend_llamadas, reset_backend_llamadas

from datetime import datetime, timezone

from core.mcp_auth import SecretiaMCPAuth
from core.mcp_loader import load_secretia_mcp_tools
from core.summary_log import configure_summary_logging, emit_summary, normalize_phone_fields
from langchain_core.tools import StructuredTool

# ---------------- CONFIG ----------------


ARI_HOST = os.getenv("ARI_HOST", "127.0.0.1")
ARI_PORT = int(os.getenv("ARI_PORT", "8088"))
ARI_USER = os.getenv("ARI_USER", "admin_ari")
ARI_PASSWORD = os.getenv("ARI_PASSWORD", "")
ARI_APP = os.getenv("ARI_APP_NAME", "lucia-rt-mcp")

ARI_HTTP_BASE = f"http://{ARI_HOST}:{ARI_PORT}/ari"
ARI_WS_URL = f"ws://{ARI_HOST}:{ARI_PORT}/ari/events?app={ARI_APP}"  # quitado subscribeAll=true para evitar sobrecarga global

DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY", "")
DG_LANG = os.getenv("DG_LANG", "es")
DG_MODEL = os.getenv("DG_MODEL", "nova-3")
DG_SAMPLE_RATE = int(os.getenv("DG_SAMPLE_RATE", "16000"))
DG_UTTERANCE_END_MS = int(os.getenv("DG_UTTERANCE_END_MS", "1000"))#1500 no se puede menor a 1000 creo
DG_ENDPOINTING_MS = int(os.getenv("DG_ENDPOINTING_MS", "350"))#600

PARTIAL_FLUSH_WAIT_MS = int(os.getenv("PARTIAL_FLUSH_WAIT_MS", "150"))#250
PARTIAL_MAX_AGE_MS = int(os.getenv("PARTIAL_MAX_AGE_MS", "900"))
PARTIAL_MIN_CHARS = int(os.getenv("PARTIAL_MIN_CHARS", "8"))

DG_LOG_INTERIM = os.getenv("DG_LOG_INTERIM", "1") == "1"
DG_LOG_INTERIM_EVERY_MS = int(os.getenv("DG_LOG_INTERIM_EVERY_MS", "250"))

# ====== COLLECTOR UNIFICADO (listen + wait_text) ======
COLLECT_DEBOUNCE_MS = int(os.getenv("COLLECT_DEBOUNCE_MS", "50"))#100   # ventana para juntar finales
COLLECT_SILENCE_MS  = int(os.getenv("COLLECT_SILENCE_MS",  "150"))#300   # silencio real (VAD local) antes de THINK


BASE_DIR = Path("/opt/lucia_mcp")
LOG_DIR = BASE_DIR / "logs"

ASTERISK_SOUNDS_DIR = Path("/var/lib/asterisk/sounds")
TTS_SUBDIR = Path("tts")
TTS_DIR = ASTERISK_SOUNDS_DIR / TTS_SUBDIR

# ====== DUMP CONFIG (opcional) ======
DUMP_AUDIO = os.getenv("DUMP_AUDIO", "0") == "1"
DUMP_DIR = Path(os.getenv("DUMP_DIR", "/opt/lucia_mcp/audios"))
if DUMP_AUDIO:
    DUMP_DIR.mkdir(parents=True, exist_ok=True)

TTS_PROVIDER = os.getenv("TTS_PROVIDER", "piper")
TTS_OUTPUT_BACKEND = os.getenv("TTS_OUTPUT_BACKEND", "media_ws").strip().lower()
TTS_MEDIA_CODEC = os.getenv("TTS_MEDIA_CODEC", "alaw").strip().lower()
TTS_MEDIA_WS_SCHEME = os.getenv("TTS_MEDIA_WS_SCHEME", "ws").strip().lower()
TTS_MEDIA_WS_TIMEOUT_S = float(os.getenv("TTS_MEDIA_WS_TIMEOUT_S", "10"))
TTS_MEDIA_WS_URL_BASE = f"{TTS_MEDIA_WS_SCHEME}://{ARI_HOST}:{ARI_PORT}/media"

ARI_CALLED_NUMBER_VARS = [
    item.strip()
    for item in os.getenv(
        "ARI_CALLED_NUMBER_VARS",
        "X_TO_NUMBER,TO_NUMBER,FROM_DID,CALLERID(dnid),DNID,PJSIP_HEADER(read,To),EXTEN",
    ).split(",")
    if item.strip()
]


# ====== RMS DUMP (para calibrar umbral VAD) ======
RMS_DUMP = os.getenv("RMS_DUMP", "0") == "1"
RMS_DUMP_EVERY_MS = int(os.getenv("RMS_DUMP_EVERY_MS", "50"))  # 50ms ≈ tu poll
RMS_DUMP_DIR = Path(os.getenv("RMS_DUMP_DIR", str(LOG_DIR)))
if RMS_DUMP:
    RMS_DUMP_DIR.mkdir(parents=True, exist_ok=True)

# byteswap por env
RTP_BYTESWAP = os.getenv("RTP_BYTESWAP", "1") == "1"

# Playback wait
PLAYBACK_WAIT_TIMEOUT = float(os.getenv("PLAYBACK_WAIT_TIMEOUT", "60"))

# ====== BARGE-IN TUNING ======
BARGE_IN = os.getenv("BARGE_IN", "1") == "1"

BARGE_IN_COOLDOWN_MS = int(os.getenv("BARGE_IN_COOLDOWN_MS", "700"))#900
BARGE_IN_RMS_THRESHOLD = int(os.getenv("BARGE_IN_RMS_THRESHOLD", "1050"))
BARGE_IN_RMS_HARDSTOP = int(os.getenv("BARGE_IN_RMS_HARDSTOP", "1800"))
BARGE_IN_RMS_HOLD_MS = int(os.getenv("BARGE_IN_RMS_HOLD_MS", "250"))
BARGE_IN_RMS_POLL_MS = int(os.getenv("BARGE_IN_RMS_POLL_MS", "50"))
BARGE_IN_MIN_CHARS = int(os.getenv("BARGE_IN_MIN_CHARS", "6"))

# Turn commit tuning
TURN_COMMIT_AFTER_MS = int(os.getenv("TURN_COMMIT_AFTER_MS", "500"))
TURN_ROLLBACK_BEFORE_MS = int(os.getenv("TURN_ROLLBACK_BEFORE_MS", "350"))

# VAD por RMS para detectar "usuario hablando" incluso sin transcript final
USER_VAD_RMS_THRESHOLD = int(os.getenv("USER_VAD_RMS_THRESHOLD", str(BARGE_IN_RMS_THRESHOLD)))
USER_VAD_HANGOVER_MS = int(os.getenv("USER_VAD_HANGOVER_MS", "500"))#600, 400 bien, agresivo. ESTO ES DURANTE CUANTO TIEMPO MAS is_user_speaking=True DESDE QUE VAD=0 PARA CONTROLAR PAUSAS NATURALES

# Si no llegan muestras recientes, asumimos silencio
METER_STALE_MS = int(os.getenv("METER_STALE_MS", "200")) #250

# ====== TRANSFER (dialplan) ======
TRANSFER_CONTEXT = os.getenv("TRANSFER_CONTEXT", "T5_cos-all-post")
TRANSFER_PRIORITY = int(os.getenv("TRANSFER_PRIORITY", "1"))
ARI_TRANSFER_CID = os.getenv("ARI_TRANSFER_CID", "+34843721452")

level_name = os.getenv("LOGLEVEL", "INFO").upper()
#level = getattr(logging, level_name, logging.INFO)

TELEMETRY_EVERY_MS = int(os.getenv("TELEMETRY_EVERY_MS", "1000"))
TELEMETRY_ONLY_ON_CHANGE = os.getenv("TELEMETRY_ONLY_ON_CHANGE", "1") == "1"
TELEMETRY_LEVEL = os.getenv("TELEMETRY_LEVEL", "INFO").upper()  # INFO o DEBUG

# ====== IDLE / TIME LIMIT ======
IDLE_NUDGE_AFTER_S = int(os.getenv("IDLE_NUDGE_AFTER_S", "15"))        # a los X s sin respuesta -> nudge
IDLE_HANGUP_AFTER_S = int(os.getenv("IDLE_HANGUP_AFTER_S", "15"))      # X s después del nudge -> cuelga
IDLE_NUDGE_TEXT = os.getenv("IDLE_NUDGE_TEXT", "¿Hola? ¿Estás ahí?")

CALL_MAX_DURATION_S  = int(os.getenv("CALL_MAX_MINUTES","15"))*60 

# ====== BACKGROUND SFX (loop) ======
BG_ENABLED = os.getenv("BG_ENABLED", "1") == "1"
BG_MEDIA = os.getenv("BG_MEDIA", "sound:tts/teclado_bg")  # sin .wav
BG_RESTART_DELAY_MS = int(os.getenv("BG_RESTART_DELAY_MS", "50"))

FORCED_PARTIAL_SUPPRESS_MS = int(os.getenv("FORCED_PARTIAL_SUPPRESS_MS", "8000"))

PARTIAL_WAIT_AFTER_VAD_END_MS = int(os.getenv("PARTIAL_WAIT_AFTER_VAD_END_MS", "420"))#1000

POSTLLAMADA_URL = os.getenv("POSTLLAMADA_URL", "https://flows.secretia.es/webhook/postcall-elias")
DEBUG_UI_ENABLED = os.getenv("DEBUG_UI_ENABLED", "1") == "1"
DEBUG_UI_HOST = os.getenv("DEBUG_UI_HOST", "0.0.0.0")
DEBUG_UI_PORT = int(os.getenv("DEBUG_UI_PORT", "8876"))
DEBUG_UI_BUFFER_EVENTS = int(os.getenv("DEBUG_UI_BUFFER_EVENTS", "250"))
DEBUG_UI_END_TTL_S = float(os.getenv("DEBUG_UI_END_TTL_S", "30"))


LOG_DIR.mkdir(parents=True, exist_ok=True)
METRICS_CSV = LOG_DIR / "metrics_global.csv"
COSTES_CSV = LOG_DIR / "costs_global.csv"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "conversation.log"),
        logging.StreamHandler(sys.stderr),
    ],
)
configure_summary_logging(LOG_DIR)
configure_debug_hub(
    enabled=DEBUG_UI_ENABLED,
    buffer_events=DEBUG_UI_BUFFER_EVENTS,
    end_ttl_s=DEBUG_UI_END_TTL_S,
)


log = logging.getLogger("DeepgramARI-RT")
DEBUG_LOG_EVENT_KINDS = {
    "PHASE": "phase",
    "VAD_SPEECH": "vad_speech",
    "THINK_DONE": "think_done",
    "TTS_READY": "tts_ready",
    "TTS_INTERRUPTED": "tts_interrupted",
    "COMMIT": "commit",
    "ROLLBACK": "rollback",
    "IDLE_HANGUP": "idle_hangup",
    "MAX_DURATION_HANGUP": "max_duration_hangup",
}
for name in (
    "httpx",
    "httpcore",
    "openai",
    "azure",
    "azure.core",
    "aiohttp",
    "aiohttp.client",
    "aiohttp.access",
):
    logging.getLogger(name).setLevel(logging.WARNING)

# ---------------- UTIL ----------------

def _percentile_ms(values: list[int], p: float) -> int:
    if not values:
        return 0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return xs[int(k)]
    return int(xs[f] + (k - f) * (xs[c] - xs[f]))

def _summary(values: list[int]) -> dict:
    if not values:
        return {"n": 0, "min": 0, "median": 0, "p90": 0, "avg": 0, "max": 0}
    return {
        "n": len(values),
        "min": min(values),
        "median": _percentile_ms(values, 50),
        "p90": _percentile_ms(values, 90),
        "avg": int(mean(values)),
        "max": max(values),
    }


def limpiar_historial(messages):
    nuevo = []
    ultimo_ai = None
    for m in messages:
        if getattr(m, "type", None) == "tool":
            continue
        if isinstance(m, AIMessage):
            ultimo_ai = m
            continue
        if isinstance(m, HumanMessage):
            if ultimo_ai is not None:
                nuevo.append(ultimo_ai)
                ultimo_ai = None
            nuevo.append(m)
    if ultimo_ai is not None:
        nuevo.append(ultimo_ai)
    return nuevo

def normalize_tel(tel: str) -> str:
    t = (tel or "").strip()
    if not t:
        return t
    if t.startswith("00") and len(t) > 2:
        t = "+" + t[2:]
    # España: si parece nacional (9 dígitos) -> +34
    if not t.startswith("+") and len(t) == 9 and t[0] in "6789":
        t = "+34" + t
    return t

# Extrae el payload RTP (audio) de un paquete UDP
def rtp_extract_payload(pkt: bytes) -> bytes | None:
    if len(pkt) < 12:
        return None
    v = pkt[0] >> 6
    if v != 2:
        return None
    cc = pkt[0] & 0x0F
    x = (pkt[0] >> 4) & 0x01
    hlen = 12 + (cc * 4)
    if len(pkt) < hlen:
        return None
    if x:
        if len(pkt) < hlen + 4:
            return None
        ext_len_words = int.from_bytes(pkt[hlen + 2: hlen + 4], "big")
        hlen += 4 + (ext_len_words * 4)
        if len(pkt) < hlen:
            return None
    return pkt[hlen:]


# ---------------- ARI CLIENT ----------------
class AriClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.s = session

    async def get(self, path: str, params: dict | None = None):
        url = f"{ARI_HTTP_BASE}{path}"
        async with self.s.get(url, params=params) as r:
            txt = await r.text()
            if r.status >= 300:
                raise RuntimeError(f"ARI GET {path} {r.status}: {txt}")
            return json.loads(txt) if txt else None

    async def post(self, path: str, params: dict | None = None):
        url = f"{ARI_HTTP_BASE}{path}"
        async with self.s.post(url, params=params) as r:
            txt = await r.text()
            if r.status >= 300:
                raise RuntimeError(f"ARI POST {path} {r.status}: {txt}")
            return json.loads(txt) if txt else None

    async def delete(self, path: str):
        url = f"{ARI_HTTP_BASE}{path}"
        async with self.s.delete(url) as r:
            txt = await r.text()
            if r.status >= 300:
                raise RuntimeError(f"ARI DELETE {path} {r.status}: {txt}")
            return True

    async def answer(self, channel_id: str):
        return await self.post(f"/channels/{channel_id}/answer")

    async def hangup(self, channel_id: str):
        return await self.delete(f"/channels/{channel_id}")

    async def play(self, channel_id: str, media: str):
        return await self.post(f"/channels/{channel_id}/play", params={"media": media})

    async def stop_playback(self, playback_id: str):
        return await self.delete(f"/playbacks/{playback_id}")

    async def create_bridge(self, bridge_id: str):
        return await self.post("/bridges", params={"type": "mixing", "bridgeId": bridge_id})

    async def add_to_bridge(self, bridge_id: str, channel_ids: list[str]):
        return await self.post(f"/bridges/{bridge_id}/addChannel", params={"channel": ",".join(channel_ids)})

    async def destroy_bridge(self, bridge_id: str):
        return await self.delete(f"/bridges/{bridge_id}")

    async def snoop(self, target_channel_id: str, snoop_id: str):
        # spy=in => solo lo que habla el usuario
        return await self.post(
            f"/channels/{target_channel_id}/snoop",
            params={"app": ARI_APP, "spy": "in", "snoopId": snoop_id},
        )

    async def external_media(
        self,
        channel_id: str,
        external_host: str | None,
        fmt: str = "slin16",
        transport: str = "udp",
        encapsulation: str = "rtp",
        connection_type: str = "client",
    ):
        params = {
            "app": ARI_APP,
            "format": fmt,
            "channelId": channel_id,
        }
        if external_host is not None:
            params["external_host"] = external_host
        if transport:
            params["transport"] = transport
        if encapsulation:
            params["encapsulation"] = encapsulation
        if connection_type:
            params["connection_type"] = connection_type
        return await self.post("/channels/externalMedia", params=params)

    async def get_channel_var(self, channel_id: str, variable: str) -> str:
        data = await self.get(
            f"/channels/{channel_id}/variable",
            params={"variable": variable},
        )
        return ((data or {}).get("value") or "").strip()

    # Transfer “salir de Stasis y continuar en dialplan”
    async def continue_in_dialplan(self, channel_id: str, context: str, extension: str, priority: int = 1):
        return await self.post(
            f"/channels/{channel_id}/continue",
            params={"context": context, "extension": extension, "priority": str(priority)},
        )

    # (Opcional) set vars como en AGI
    async def set_channel_var(self, channel_id: str, variable: str, value: str):
        return await self.post(
            f"/channels/{channel_id}/variable",
            params={"variable": variable, "value": value},
        )

    async def bridge_play(self, bridge_id: str, media: str):
        return await self.post(f"/bridges/{bridge_id}/play", params={"media": media})




# ---------------- RTP RECEIVER ----------------
class LevelMeter:
    def __init__(self):
        self.rms: int = 0
        self.t: float = 0.0

    def update(self, rms: int):
        self.rms = int(rms)
        self.t = time.monotonic()


class RTPReceiver(asyncio.DatagramProtocol):
    def __init__(
        self,
        audio_q: asyncio.Queue,
        call_id: str,
        meter: LevelMeter,
        byteswap_16bit: bool = True,
    ):
        super().__init__()
        self.audio_q = audio_q
        self.call_id = call_id
        self.meter = meter
        self.byteswap_16bit = byteswap_16bit
        self.transport = None

        self._t0 = time.monotonic()
        self._rms_sum = 0
        self._n = 0
        self._bytes_sum = 0

        self._dump_path_pcm: Path | None = None
        self._dump_f = None
        if DUMP_AUDIO:
            self._dump_path_pcm = DUMP_DIR / f"rtp_{call_id}.pcm"
            self._dump_f = open(self._dump_path_pcm, "wb")

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        payload = rtp_extract_payload(data)
        if not payload:
            return

        if self.byteswap_16bit:
            payload = audioop.byteswap(payload, 2)

        try:
            rms = audioop.rms(payload, 2)
            self.meter.update(rms)

            self._rms_sum += rms
            self._bytes_sum += len(payload)
            self._n += 1
            now = time.monotonic()
            if now - self._t0 >= 1.0:
                avg_rms = int(self._rms_sum / max(1, self._n))
                avg_len = int(self._bytes_sum / max(1, self._n))
                log.debug("[%s] RMS medio ~%d | payload medio ~%d bytes", self.call_id, avg_rms, avg_len)
                self._t0 = now
                self._rms_sum = 0
                self._bytes_sum = 0
                self._n = 0
        except Exception:
            pass

        if self._dump_f:
            self._dump_f.write(payload)

        try:
            self.audio_q.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    def close(self):
        try:
            if self._dump_f:
                self._dump_f.flush()
                self._dump_f.close()
        except Exception:
            pass

        if DUMP_AUDIO and self._dump_path_pcm:
            wav_path = self._dump_path_pcm.with_suffix(".wav")
            try:
                p = subprocess.run(
                    [
                        "sox",
                        "-t", "raw",
                        "-r", str(DG_SAMPLE_RATE),
                        "-e", "signed-integer",
                        "-b", "16",
                        "-c", "1",
                        "-L",
                        str(self._dump_path_pcm),
                        str(wav_path),
                    ],
                    capture_output=True,
                    text=True,
                )
                if p.returncode == 0:
                    log.info("🔊 [%s] WAV generado: %s", self.call_id, wav_path)
                else:
                    log.error("sox error al generar WAV: %s", (p.stderr or "").strip())
            except Exception:
                log.exception("Error generando WAV con sox")

        if self.transport:
            self.transport.close()


# ---------------- DEEPGRAM LIVE ----------------
class DeepgramLive:
    def __init__(self, audio_q: asyncio.Queue, on_utterance_text, on_any_transcript=None, on_speech_event=None, on_audio_bytes=None):
        self.audio_q = audio_q
        self.on_utterance_text = on_utterance_text
        self.on_any_transcript = on_any_transcript
        self.on_speech_event = on_speech_event

        self.stop_evt = asyncio.Event()
        self._final_parts: list[str] = []
        self._partial: str = ""
        self._saw_speech_final: bool = False
        self._last_transcript: str = ""
        self.on_audio_bytes = on_audio_bytes
        

    async def stop(self):
        self.stop_evt.set()

    def _flush(self) -> str | None:
        txt = " ".join([p for p in self._final_parts if p]).strip()
        if not txt:
            txt = (self._partial or "").strip()
        self._final_parts.clear()
        self._partial = ""
        return txt or None


    
    async def run(self):

        buscar = ["Elías", "Vanesa", "Manu"] #keywords

        url = (
            "wss://api.deepgram.com/v1/listen"
            f"?model={DG_MODEL}"
            f"&language={DG_LANG}"
            f"&encoding=linear16"
            f"&sample_rate={DG_SAMPLE_RATE}"
            f"&channels=1"
            f"&punctuate=true&smart_format=true"
            f"&interim_results=true"
            f"&vad_events=true"
            f"&utterance_end_ms={DG_UTTERANCE_END_MS}"
            f"&endpointing={DG_ENDPOINTING_MS}"
            + "".join(f"&keyterm={quote(term)}" for term in buscar)
        )
        log.info("URL:" + url)
        headers = {"Authorization": f"Token {DEEPGRAM_API_KEY}"}

        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(url, headers=headers, heartbeat=20) as ws:
                log.info("🟦 Deepgram WS conectado")
                sender = asyncio.create_task(self._sender(ws), name="dg_sender")
                keepalive = asyncio.create_task(self._keepalive(ws), name="dg_keepalive")

                try:
                    async for msg in ws:
                        if self.stop_evt.is_set():
                            break

                        if msg.type == WSMsgType.ERROR:
                            continue
                        if msg.type != WSMsgType.TEXT:
                            continue

                        data = json.loads(msg.data)

                        if data.get("type") in ("Error", "FatalError") or data.get("error"):
                            log.error("🟥 Deepgram error msg: %s", data)
                            continue

                        ev_type = data.get("type")
                        
                        if ev_type == "UtteranceEnd": #SpeechEnded
                            log.info("UtteranceEnd recibido")

                            if self._saw_speech_final:
                                self._saw_speech_final=False
                                if not self._final_parts and not (self._partial or "").strip():
                                    if self.on_speech_event:
                                        await self.on_speech_event(False)
                                    continue
                                

                            if self.on_speech_event:
                                await self.on_speech_event(False)

                            flushed = self._flush()
                            if flushed:
                                await self.on_utterance_text(flushed, "UtteranceEnd")
                            continue

                        if ev_type == "SpeechStarted":
                            if self.on_speech_event:
                                await self.on_speech_event(True)
                            continue

                        if "channel" in data:
                            alts = (data["channel"].get("alternatives") or [])
                            if not alts:
                                continue

                            transcript = (alts[0].get("transcript") or "").strip()
                            is_final = bool(data.get("is_final"))
                            speech_final = bool(data.get("speech_final"))

                            if transcript and self.on_any_transcript:
                                try:
                                    await self.on_any_transcript(transcript, is_final, speech_final)
                                except Exception:
                                    pass

                            if transcript:
                                self._last_transcript = transcript

                                if is_final:
                                    self._final_parts.append(transcript)
                                    self._partial = ""
                                else:
                                    self._partial = transcript

                            if speech_final:
                                log.info("speech_final recibido")
                                
                                if self.on_speech_event:
                                    await self.on_speech_event(False)

                                flushed = self._flush()

                                self._saw_speech_final = bool(flushed)

                                if flushed:
                                    await self.on_utterance_text(flushed,"speech_final")

                finally:
                    if self.on_speech_event:
                        try:
                            await self.on_speech_event(False)
                        except Exception:
                            pass
                    sender.cancel()
                    keepalive.cancel()

    async def _sender(self, ws):
        sent = 0
        t0 = time.time()
        while not self.stop_evt.is_set():
            chunk = await self.audio_q.get()
            try:
                await ws.send_bytes(chunk)
                if self.on_audio_bytes:
                    try:
                        self.on_audio_bytes(len(chunk))
                    except Exception:
                        pass

                sent += len(chunk)
                if time.time() - t0 >= 1.0:
                    #log.info("🟦 Deepgram TX ~%d bytes/s (queue=%d)", sent, self.audio_q.qsize())
                    sent = 0
                    t0 = time.time()
            finally:
                self.audio_q.task_done()

    async def _keepalive(self, ws):
        while not self.stop_evt.is_set():
            await asyncio.sleep(5)
            try:
                await ws.send_str(json.dumps({"type": "KeepAlive"}))
            except Exception:
                return



# ---------------- AGENT + TTS ----------------
class AgentCore:
    def __init__(self, tools):
        self.small_agent = build_small_agent(llm_base_primary, llm_base_secondary)
        self.slot_agent = build_slot_extractor(llm_base_secondary, llm_base_primary)
        self.big_resolver = build_big_resolver(llm_base_primary, llm_base_secondary, tools)
        self.state = {
            "messages": [],
            "s_state": "saludo",
            "estado_actual": "saludo",
            "slots": {
                "nombre": "",
                "direccion_comunidad": "",
                "persona_a_traspasar": "genérico",
                "comunidad_comprobada": False,
            },
            "external_context": {
                "call_id": "",
                "from_number": "",
                "to_number": "",
                "caller_lookup": {},
                "commoner_addresses": [],
                "existe": False,
                "ticket_candidates": [],
                "ticket_reference": {},
            },
            "action_feedback": {},
            "respuesta": None,
            "saludo_ya_hecho": False,
            "var_temp_raw": "",
            "var_temp_meta": {},
            "last_consumed_var_temp_job_id": None,
            "pending_b_job": None,
        }

    async def run_turn_preview(
        self,
        user_text: str | None,
        is_first: bool,
        trigger_kind: str = "user_turn",
        source_turn_id: int = 0,
    ):
        state = dict(self.state)
        state["messages"] = list(self.state.get("messages", []))
        state["slots"] = dict(self.state.get("slots", {}))
        state["external_context"] = dict(self.state.get("external_context", {}))
        state["action_feedback"] = dict(self.state.get("action_feedback", {}))
        state["var_temp_meta"] = dict(self.state.get("var_temp_meta", {}))
        state["pending_b_job"] = (
            dict(self.state.get("pending_b_job", {}))
            if isinstance(self.state.get("pending_b_job"), dict)
            else self.state.get("pending_b_job")
        )

        if (not is_first) and user_text:
            state["messages"] = limpiar_historial(state["messages"])

        preview = await start_turn(
            self.small_agent,
            self.slot_agent,
            self.big_resolver,
            state,
            user_text if (not is_first) else None,
            is_first=is_first,
            trigger_kind=trigger_kind,
            source_turn_id=source_turn_id,
        )

        log.info(
            "+RESPUESTA INICIAL DEL AGENTE: trigger=%s s_state=%s mode=%s procedure_key=%s payload=%s text=%s",
            trigger_kind,
            preview.provisional_state.get("s_state"),
            preview.directive.mode,
            preview.directive.procedure_key,
            preview.directive.payload,
            preview.first_text,
        )
        return preview

    async def finalize_turn_preview(self, preview):
        return await finalize_turn(preview)

    async def run_background_job(self, state: dict[str, Any]):
        return await self.big_resolver.resolve(state)

    def commit(self, new_state: dict):
        self.state = new_state

def _wav_bytes_to_sln8(wav_bytes: bytes) -> bytes:
    """
    Convierte WAV -> SLIN 8kHz mono 16-bit RAW (.sln)
    sin usar sox ni ficheros temporales.
    """
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        nchannels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        pcm = wf.readframes(wf.getnframes())

    # Mono
    if nchannels == 2:
        pcm = audioop.tomono(pcm, sampwidth, 0.5, 0.5)
        nchannels = 1
    elif nchannels != 1:
        raise RuntimeError(f"WAV con canales no soportados: {nchannels}")

    # 16-bit
    if sampwidth != 2:
        pcm = audioop.lin2lin(pcm, sampwidth, 2)
        sampwidth = 2

    # 8 kHz
    if framerate != 8000:
        pcm, _ = audioop.ratecv(pcm, 2, 1, framerate, 8000, None)

    # .sln = RAW signed linear 16-bit mono 8k
    return pcm


def _pcm_s16le_to_wav_bytes(pcm_bytes: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _pcm_s16le_to_8k_codec(
    pcm_bytes: bytes,
    sample_rate: int,
    codec: str,
    state=None,
) -> tuple[bytes, Any]:
    if sample_rate != 8000:
        pcm_bytes, state = audioop.ratecv(pcm_bytes, 2, 1, sample_rate, 8000, state)
    if codec == "alaw":
        return audioop.lin2alaw(pcm_bytes, 2), state
    if codec == "ulaw":
        return audioop.lin2ulaw(pcm_bytes, 2), state
    raise RuntimeError(f"Codec TTS no soportado para media_ws: {codec}")


def _codec_frame_size_bytes(codec: str) -> int:
    if codec in {"alaw", "ulaw"}:
        return 160
    raise RuntimeError(f"Codec TTS no soportado para media_ws: {codec}")


def _codec_silence_byte(codec: str) -> bytes:
    if codec == "alaw":
        return b"\xd5"
    if codec == "ulaw":
        return b"\xff"
    raise RuntimeError(f"Codec TTS no soportado para media_ws: {codec}")


def audio_bytes_to_sound_uri(audio_bytes: bytes, call_id: str) -> str | None:
    ts = int(time.time() * 1000)
    base = f"tts_{call_id}_{ts}"
    out = TTS_DIR / f"{base}.sln"

    try:
        TTS_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    try:
        t0 = time.perf_counter()
        sln_bytes = _wav_bytes_to_sln8(audio_bytes)
        t1 = time.perf_counter()

        with open(out, "wb") as f:
            f.write(sln_bytes)
        t2 = time.perf_counter()

        log.info(
            "[TTS_SOUND_FILE] convert_ms=%.0f write_ms=%.0f total_ms=%.0f "
            "in_bytes=%d out_bytes=%d out=%s",
            (t1 - t0) * 1000,
            (t2 - t1) * 1000,
            (t2 - t0) * 1000,
            len(audio_bytes),
            len(sln_bytes),
            out.name,
        )

        return f"sound:{TTS_SUBDIR.as_posix()}/{base}"

    except Exception:
        log.exception("TTS sound-file pipeline error")
        return None


def tts_to_sound_uri(text: str, call_id: str) -> str | None:
    t0 = time.perf_counter()
    audio_bytes = synthesize_text(text)
    t1 = time.perf_counter()

    uri = audio_bytes_to_sound_uri(audio_bytes, call_id)
    t2 = time.perf_counter()

    if uri:
        log.info(
            "[TTS_PIPE] provider_ms=%.0f total_ms=%.0f text_len=%d in_bytes=%d",
            (t1 - t0) * 1000,
            (t2 - t0) * 1000,
            len(text),
            len(audio_bytes),
        )
    return uri


class AsteriskTtsOutput:
    backend_name = "base"

    def __init__(self):
        self.first_media_ts: float | None = None

    async def start(self):
        raise NotImplementedError

    async def write(self, chunk: TTSChunk):
        raise NotImplementedError

    async def finish(self) -> tuple[bool, int]:
        raise NotImplementedError

    async def cancel(self, reason: str = ""):
        raise NotImplementedError

    async def close(self):
        return None

    def is_active(self) -> bool:
        return False

    def was_cancelled(self) -> bool:
        return False


class TTSPlaybackInterrupted(Exception):
    pass


class SoundFileOutput(AsteriskTtsOutput):
    backend_name = "sound_file"

    def __init__(self, session: "CallSession"):
        super().__init__()
        self.session = session
        self._pcm = bytearray()
        self._sample_rate: int | None = None

    def _raise_if_cancelled(self):
        if self.session.tts_cancelled:
            raise TTSPlaybackInterrupted("tts sound_file output cancelled")

    async def start(self):
        self.first_media_ts = None
        self._pcm.clear()
        self._sample_rate = None
        self.session.tts_output_active = False
        self.session.tts_cancelled = False
        self.session.tts_eos = False
        self.session.tts_streamed_ms = 0

    async def write(self, chunk: TTSChunk):
        self._raise_if_cancelled()
        if chunk.error:
            raise RuntimeError(chunk.error)
        if chunk.encoding != "pcm_s16le":
            raise RuntimeError(f"SoundFileOutput solo soporta pcm_s16le, recibido={chunk.encoding}")
        if not chunk.audio_bytes:
            return

        if self._sample_rate is None:
            self._sample_rate = chunk.sample_rate
        elif chunk.sample_rate != self._sample_rate:
            converted, _ = audioop.ratecv(chunk.audio_bytes, 2, 1, chunk.sample_rate, self._sample_rate, None)
            chunk = TTSChunk(audio_bytes=converted, sample_rate=self._sample_rate, encoding=chunk.encoding, is_final=chunk.is_final)

        self._pcm.extend(chunk.audio_bytes)

    async def finish(self) -> tuple[bool, int]:
        self._raise_if_cancelled()
        if not self._pcm or not self._sample_rate:
            return (False, 0)

        wav_bytes = _pcm_s16le_to_wav_bytes(bytes(self._pcm), self._sample_rate)
        uri = audio_bytes_to_sound_uri(wav_bytes, self.session.call_id)
        if not uri:
            return (False, 0)

        self.session._playback_was_stopped = False
        self.session.playback_done_evt.clear()
        self.first_media_ts = time.monotonic()
        self.session.tts_output_active = True

        resp = await self.session.ari.play(self.session.chan_id, uri)
        pb_id = resp.get("id") if isinstance(resp, dict) else None
        self.session.playback_id = pb_id

        t_start = time.monotonic()
        try:
            await asyncio.wait_for(self.session.playback_done_evt.wait(), timeout=PLAYBACK_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            await self.cancel(reason="timeout")
        finally:
            played_ms = int((time.monotonic() - t_start) * 1000)
            finished_normally = not self.session._playback_was_stopped
            self.session.playback_id = None
            self.session.playback_done_evt.clear()
            self.session.tts_output_active = False
            self.session.tts_eos = True
            self.session.tts_streamed_ms = played_ms
            return (finished_normally, played_ms)

    async def cancel(self, reason: str = ""):
        await self.session._stop_playback(reason)

    def is_active(self) -> bool:
        return bool(self.session.playback_id)

    def was_cancelled(self) -> bool:
        return bool(self.session.tts_cancelled)


class MediaWebSocketOutput(AsteriskTtsOutput):
    backend_name = "media_ws"

    def __init__(self, session: "CallSession", codec: str = "alaw"):
        super().__init__()
        self.session = session
        self.codec = codec
        self._client: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self._xon_evt = asyncio.Event()
        self._xon_evt.set()
        self._media_start_evt = asyncio.Event()
        self._buffering_completed_evt = asyncio.Event()
        self._buffer = bytearray()
        self._rate_state = None
        self._active = False
        self._cancelled = False
        self._streamed_codec_bytes = 0
        self._optimal_frame_size = _codec_frame_size_bytes(codec)

    def _raise_if_cancelled(self):
        if self._cancelled or self.session.tts_cancelled:
            raise TTSPlaybackInterrupted("tts media output cancelled")

    async def _ensure_connection(self):
        if self._ws and not self._ws.closed:
            return

        await asyncio.wait_for(self.session.tts_ready_evt.wait(), timeout=TTS_MEDIA_WS_TIMEOUT_S)

        connection_id = ""
        for _ in range(30):
            connection_id = await self.session.ari.get_channel_var(
                self.session.tts_ext_id,
                "MEDIA_WEBSOCKET_CONNECTION_ID",
            )
            if connection_id:
                break
            await asyncio.sleep(0.1)

        if not connection_id:
            raise RuntimeError("MEDIA_WEBSOCKET_CONNECTION_ID vacío")

        url = f"{TTS_MEDIA_WS_URL_BASE}/{quote(connection_id, safe='')}"
        if self._client is None or self._client.closed:
            self._client = aiohttp.ClientSession(auth=BasicAuth(ARI_USER, ARI_PASSWORD))

        self._media_start_evt.clear()
        self._ws = await asyncio.wait_for(
            self._client.ws_connect(url, heartbeat=20, protocols=("media",)),
            timeout=TTS_MEDIA_WS_TIMEOUT_S,
        )
        self._reader_task = asyncio.create_task(
            self._reader_loop(),
            name=f"tts_media_ws_{self.session.call_id}",
        )
        await asyncio.wait_for(self._media_start_evt.wait(), timeout=TTS_MEDIA_WS_TIMEOUT_S)

    def _parse_control_values(self, data: str) -> dict[str, str]:
        values: dict[str, str] = {}
        for token in data.split()[1:]:
            if ':' in token:
                key, value = token.split(':', 1)
            elif '=' in token:
                key, value = token.split('=', 1)
            else:
                continue
            values[key.strip()] = value.strip()
        return values

    async def _reader_loop(self):
        assert self._ws is not None
        ws = self._ws
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    data = (msg.data or '').strip()
                    if not data:
                        continue
                    if data.startswith('MEDIA_START'):
                        values = self._parse_control_values(data)
                        try:
                            self._optimal_frame_size = int(values.get('optimal_frame_size') or self._optimal_frame_size)
                        except Exception:
                            self._optimal_frame_size = _codec_frame_size_bytes(self.codec)
                        self._media_start_evt.set()
                    elif data.startswith('MEDIA_XOFF'):
                        self._xon_evt.clear()
                    elif data.startswith('MEDIA_XON'):
                        self._xon_evt.set()
                    elif data.startswith('MEDIA_BUFFERING_COMPLETED'):
                        self._buffering_completed_evt.set()
                    elif data.startswith('MEDIA_STOP'):
                        self._active = False
                        self.session.tts_output_active = False
                        self._xon_evt.set()
                        self._buffering_completed_evt.set()
                elif msg.type == WSMsgType.BINARY:
                    continue
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        finally:
            self._active = False
            self.session.tts_output_active = False
            self._xon_evt.set()
            self._buffering_completed_evt.set()

    async def start(self):
        await self._ensure_connection()
        self.first_media_ts = None
        self._buffer.clear()
        self._rate_state = None
        self._cancelled = False
        self._active = False
        self._streamed_codec_bytes = 0
        self._buffering_completed_evt.clear()
        self._xon_evt.set()
        self.session.tts_output_active = False
        self.session.tts_cancelled = False
        self.session.tts_eos = False
        self.session.tts_streamed_ms = 0

        if self._ws and not self._ws.closed:
            await self._send_text('START_MEDIA_BUFFERING')

    async def _send_text(self, data: str):
        self._raise_if_cancelled()
        if not self._ws or self._ws.closed:
            raise RuntimeError('Media WebSocket no disponible')
        async with self._send_lock:
            self._raise_if_cancelled()
            await self._ws.send_str(data)

    async def _send_binary(self, payload: bytes):
        if not payload:
            return
        self._raise_if_cancelled()
        if not self._ws or self._ws.closed:
            raise RuntimeError('Media WebSocket no disponible')
        await self._xon_evt.wait()
        self._raise_if_cancelled()
        async with self._send_lock:
            self._raise_if_cancelled()
            await self._ws.send_bytes(payload)

        if self.first_media_ts is None:
            self.first_media_ts = time.monotonic()
        self._active = True
        self.session.tts_output_active = True
        self._streamed_codec_bytes += len(payload)
        self.session.tts_streamed_ms = int(self._streamed_codec_bytes * 1000 / 8000)

    async def _flush_encoded(self, final: bool = False):
        self._raise_if_cancelled()
        frame_size = max(1, self._optimal_frame_size or _codec_frame_size_bytes(self.codec))
        if final and self._buffer and (len(self._buffer) % frame_size):
            pad = frame_size - (len(self._buffer) % frame_size)
            self._buffer.extend(_codec_silence_byte(self.codec) * pad)

        sendable = len(self._buffer) - (len(self._buffer) % frame_size)
        if sendable <= 0:
            return

        payload = bytes(self._buffer[:sendable])
        del self._buffer[:sendable]
        await self._send_binary(payload)

    async def write(self, chunk: TTSChunk):
        self._raise_if_cancelled()
        if chunk.error:
            raise RuntimeError(chunk.error)
        if chunk.encoding != 'pcm_s16le':
            raise RuntimeError(f'MediaWebSocketOutput solo soporta pcm_s16le, recibido={chunk.encoding}')
        if not chunk.audio_bytes:
            return

        encoded, self._rate_state = _pcm_s16le_to_8k_codec(
            chunk.audio_bytes,
            chunk.sample_rate,
            self.codec,
            self._rate_state,
        )
        self._buffer.extend(encoded)
        await self._flush_encoded(final=False)

    async def finish(self) -> tuple[bool, int]:
        if self._cancelled or self.session.tts_cancelled:
            self._active = False
            self.session.tts_output_active = False
            return (False, int(self.session.tts_streamed_ms))
        await self._flush_encoded(final=True)
        self.session.tts_eos = True
        start_ts = self.first_media_ts or time.monotonic()
        try:
            if self._ws and not self._ws.closed:
                await self._send_text('STOP_MEDIA_BUFFERING')
                await asyncio.wait_for(self._buffering_completed_evt.wait(), timeout=PLAYBACK_WAIT_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning('[%s] media_ws timeout esperando MEDIA_BUFFERING_COMPLETED', self.session.call_id)
        finally:
            played_ms = max(self.session.tts_streamed_ms, int((time.monotonic() - start_ts) * 1000))
            finished_normally = not self._cancelled
            self._active = False
            self.session.tts_output_active = False
            return (finished_normally, played_ms)

    async def cancel(self, reason: str = ''):
        already_cancelled = self._cancelled and (not self._active)
        self._cancelled = True
        self._active = False
        self._buffer.clear()
        self.session.tts_cancelled = True
        self.session.tts_output_active = False
        self._buffering_completed_evt.set()
        self._xon_evt.set()
        if already_cancelled:
            return
        try:
            if self._ws and not self._ws.closed:
                async with self._send_lock:
                    await self._ws.send_str('FLUSH_MEDIA')
        except Exception:
            pass
        log.info('🛑 [%s] media_ws parado (%s)', self.session.call_id, reason)

    async def close(self):
        await self.cancel(reason='close')
        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            try:
                await self._reader_task
            except Exception:
                pass
        self._reader_task = None
        if self._ws and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = None
        if self._client and not self._client.closed:
            await self._client.close()
        self._client = None

    def is_active(self) -> bool:
        return self._active

    def was_cancelled(self) -> bool:
        return bool(self._cancelled or self.session.tts_cancelled)

# ---------------- CALL SESSION ----------------

async def _run_preview_with_session(agent, user_text, is_first, trigger_kind, source_turn_id, session_id, backend):
    #with using_session(session_id=session_id):
    token = configurar_backend_llamadas(backend)
    try:
        return await agent.run_turn_preview(
            user_text,
            is_first,
            trigger_kind=trigger_kind,
            source_turn_id=source_turn_id,
        )
    finally:
        reset_backend_llamadas(token)


async def _run_background_job_with_session(agent, state, session_id, backend):
    token = configurar_backend_llamadas(backend)
    try:
        return await agent.run_background_job(state)
    finally:
        reset_backend_llamadas(token)

# helpers para un FSM bien hecho
class Phase(Enum):
    COLLECT = auto()
    THINK = auto()
    SPEAK = auto()

class EvType(Enum):
    UTT_FINAL = auto()
    SPEECH_START = auto()
    THINK_DONE = auto()
    TICK = auto()

@dataclass
class Event:
    type: EvType
    ts: float = field(default_factory=time.monotonic)
    text: Optional[str] = None
    payload: Optional[Any] = None


@dataclass
class CallSession:

    ari: AriClient
    chan_id: str

    _inflight_text: str = ""

    _call_start_mono: float = field(default_factory=time.monotonic)
    call_duration_s = 0.0

    # --- FSM ---
    phase: Phase = Phase.COLLECT
    ev_q: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1000))

    # buffer del turno del usuario
    user_buf: str = ""
    user_last_final_ts: float = 0.0     # última llegada de utt_final
    user_last_activity_ts: float = 0.0  # actividad (parciales/finales/vad)

    # tareas actuales (para cancelar)
    _think_task: asyncio.Task | None = None
    _speak_task: asyncio.Task | None = None

    # bookkeeping para invalidación por epoch/turn
    _active_turn_id: int = 0
    _active_epoch: int = 0

    # --- métricas THINK ---
    think_ms_sum: int = 0
    think_ms_count: int = 0
    think_ms_max: int = 0
    think_ms_min: int = 10**9
    
    _forced_upgrade_last_ts: float = 0.0

    # --- métricas “silencio -> THINK” ---
    sil2think_ms_sum: int = 0
    sil2think_ms_count: int = 0
    sil2think_ms_max: int = 0
    sil2think_ms_min: int = 10**9
    _vad_prev: bool = False
    _vad_fall_ts: float = 0.0  # monotonic

    # --- samples por llamada (para p90/mediana/min) ---
    lat_llm_ms: list[int] = field(default_factory=list)          # LLM latency (THINK)
    lat_tts_ms: list[int] = field(default_factory=list)          # TTS latency (tts_to_sound_uri)
    lat_vad2think_ms: list[int] = field(default_factory=list)    # "Transcription latency" (tu VAD->THINK)
    lat_e2e_ms: list[int] = field(default_factory=list)          # End-to-end (VAD end -> ari.play)

    # per-turn rows (para Excel)
    turn_rows: list[dict] = field(default_factory=list)
    _turn_ctx: dict | None = None

    # base para end-to-end del turno actual
    _turn_vad_end_ts: float = 0.0


    # --- IDLE / NUDGE ---
    _idle_last_interaction_ts: float = field(default_factory=time.monotonic)  # último “momento de interacción”
    _idle_nudged: bool = False
    _idle_nudge_end_ts: float = 0.0  # cuándo terminó el nudge (para contar el timeout de cuelgue)


    # --- anti-duplicado tras forced partial ---
    _forced_partial_text: str = ""
    _forced_partial_until: float = 0.0
    _forced_partial_epoch: int = 0


    # info para tools.py
    caller: str = "unknown"
    called: str = "unknown"

    call_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    conversation_id: str = field(init=False)

    #cosas de canales de ARI
    pending_aux: set[str] = field(default_factory=set)
    bridge_done: bool = False
    bridge_id: str = ""
    snoop_id: str = ""
    ext_id: str = ""

    # BG via Local channel + mixing bridge
    mix_bridge_id: str = ""
    #bg_chan_id: str | None = None

    audio_q: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4000)) #cola de audio PCM [lo que llega a Deepgram]
    
    #Tasks y recursos I/O
    tasks: list[asyncio.Task] = field(default_factory=list)
    rtp_proto: RTPReceiver | None = None
    rtp_transport = None

    # --- Deepgram partial fallback ---
    _dg_partial: str = ""
    _dg_final_parts: list[str] = field(default_factory=list)
    _dg_last_text: str = ""
    _dg_last_text_ts: float = 0.0

    # --- background playback ---
    bg_playback_id: str | None = None
    bg_done_evt: asyncio.Event = field(default_factory=asyncio.Event)
    bg_enabled: bool = BG_ENABLED
    bg_media: str = BG_MEDIA
    _bg_stop: bool = False

    dg: DeepgramLive | None = None

    #Agente/LLM
    agent: AgentCore | None = None
    pending_b_task: asyncio.Task | None = None
    pending_b_job: dict | None = None
    pending_b_write_gate: asyncio.Event | None = None

    #playback (tts) en Asterisk
    tts_backend: str = TTS_OUTPUT_BACKEND
    tts_ext_id: str = ""
    pending_mix_aux: set[str] = field(default_factory=set)
    tts_ready_evt: asyncio.Event = field(default_factory=asyncio.Event)
    tts_output: Any | None = None
    tts_output_active: bool = False
    tts_cancelled: bool = False
    tts_eos: bool = False
    tts_streamed_ms: int = 0
    playback_id: str | None = None # compat backend sound_file
    playback_done_evt: asyncio.Event = field(default_factory=asyncio.Event)
    _play_lock: asyncio.Lock = field(default_factory=asyncio.Lock) #evita lanzar 2 tts simultaneos
    _playback_was_stopped: bool = False # playback bookkeeping (para saber si “acabó” o se cortó)

    # Medición RMS / VAD Local / Barge-in
    meter: LevelMeter = field(default_factory=LevelMeter)
    _barge_cooldown_until: float = 0.0
    _user_speaking_until: float = 0.0
    _speech_epoch: int = 0
    _last_user_activity: float = field(default_factory=lambda: 0.0) # actividad del usuario (parciales + finales)

    # guard de texto ya comprometido para ignorar finales/interims tardíos
    _committed_epoch: int | None = None
    _committed_text_norm: str = ""
    _committed_active: bool = False

    # señales desde tools (sync) hacia el loop
    _transfer_target: str | None = None
    _hangup_requested: bool = False
    _stopping: bool = False
    _handoff_done: bool = False

    # --- tool buffering (preview) ---
    _tool_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _tool_buffer_active: bool = False
    _tool_effects: dict = field(default_factory=dict)

    # para logs
    _turn_seq: int = 0
    _last_vad: int | None = None
    _last_dg: int | None = None
    _last_hb_key: tuple | None = None

    _dbg_collect_last_log: float = 0.0


    # --- RMS dump ---
    _rms_f: Any | None = None
    _rms_path: str = ""
    _rms_last_dump_ts: float = 0.0  # monotonic


    #control de interims
    _dg_last_interim_log_ts: float = 0.0
    _dg_is_speaking: bool = False #opinion de Deepgram de si detecta habla
    

    #costes
    costs: CostTracker = field(default_factory=lambda: CostTracker(sample_rate=DG_SAMPLE_RATE))

    def _record_vad_fall_to_think(self, now: float) -> int:
        if not self._vad_fall_ts:
            return 0
        ms = int(max(0.0, (now - float(self._vad_fall_ts)) * 1000.0))

        if ms <= 0:
            self._vad_fall_ts = 0.0
            return 0

        self.lat_vad2think_ms.append(ms)
        if self._turn_ctx is not None:
            self._turn_ctx["vad2think_ms"] = ms


        self.sil2think_ms_sum += ms
        self.sil2think_ms_count += 1
        self.sil2think_ms_max = max(self.sil2think_ms_max, ms)
        self.sil2think_ms_min = min(self.sil2think_ms_min, ms)

        self._vad_fall_ts = 0.0
        return ms


    def _build_forced_text(self) -> str:
        """
        Devuelve el mejor candidato de texto para FORCED_PARTIAL combinando:
        - partes finales acumuladas (_dg_final_parts)
        - parcial actual (_dg_partial)
        evitando duplicados típicos (partial suele contener todo lo anterior).
        """
        final_text = " ".join([p for p in self._dg_final_parts if p]).strip()
        partial = (self._dg_partial or "").strip()

        if not final_text:
            return partial
        if not partial:
            return final_text

        # Caso típico: el interim/partial incluye todo lo previo (o es igual)
        if partial == final_text or partial.startswith(final_text):
            return partial

        # Caso raro: el final_text incluye al partial (partial viejo/corto)
        if final_text.startswith(partial):
            return final_text

        # Si son distintos (p.ej. finales de una frase + partial de otra), concatena
        return f"{final_text} {partial}".strip()


    #helpers para forzar parciales
    def _norm_txt(self, s: str) -> str:
        s = (s or "").lower().strip()
        s = re.sub(r"[^\w\sáéíóúüñ]", " ", s, flags=re.UNICODE)
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def _mark_committed_input(self, epoch: int | None, text: str):
        norm = self._norm_txt(text)
        self._committed_epoch = epoch
        self._committed_text_norm = norm
        self._committed_active = bool(norm)
        if self._committed_active:
            log.info("🧷 [%s] COMMITTED_INPUT epoch=%s text=%s", self.call_id, epoch, text)

    def _clear_pending_user_text(self, committed_epoch: int | None = None):
        preserve_newer_speech = (
            committed_epoch is not None
            and self._speech_epoch != committed_epoch
        )
        preserve_same_epoch_pending = False

        if (not preserve_newer_speech) and committed_epoch is not None:
            pending_candidates = [
                self.user_buf,
                self._forced_partial_text,
                self._dg_partial,
                " ".join([p for p in self._dg_final_parts if p]).strip(),
            ]
            preserve_same_epoch_pending = any(
                candidate
                and not self._should_drop_committed_text(candidate, committed_epoch)
                for candidate in pending_candidates
            )

        self._inflight_text = ""
        if preserve_newer_speech or preserve_same_epoch_pending:
            return

        self.user_buf = ""
        self._dg_partial = ""
        self._dg_final_parts.clear()
        self._dg_last_text = ""
        self._dg_last_text_ts = 0.0
        self._forced_partial_text = ""
        self._forced_partial_until = 0.0
        self._forced_partial_epoch = 0

    def _should_drop_committed_text(self, text: str, epoch: int | None = None) -> bool:
        if not self._committed_active:
            return False
        if epoch is not None and self._committed_epoch is not None and epoch != self._committed_epoch:
            return False

        committed = self._committed_text_norm
        t = self._norm_txt(text)
        if not committed or not t:
            return False

        return (
            t == committed
            or t.startswith(committed)
            or committed.startswith(t)
            or (t in committed)
            or (committed in t)
        )

    def _is_dup_of_forced(self, final_txt: str) -> bool:
        f = self._norm_txt(self._forced_partial_text)
        t = self._norm_txt(final_txt)
        if not f or not t:
            return False
        # típico: el final es igual o un superconjunto del parcial
        return (t == f) or t.startswith(f) or (f in t)


    #helpers para parciales
    def _dg_flush_text(self) -> str:
        forced = self._build_forced_text().strip()

        # Limpieza buffers DG
        self._dg_final_parts.clear()
        self._dg_partial = ""
        self._dg_last_text = ""
        self._dg_last_text_ts = 0.0

        return forced


    def _partial_ready_by_local_vad(self) -> bool:
        # hay algo que merezca la pena
        if self._dg_final_parts:
            has_text = True
        else:
            has_text = len((self._dg_partial or "").strip()) >= PARTIAL_MIN_CHARS
        if not has_text:
            return False

        # usuario no está hablando según VAD local (y no hay RMS alto)
        if self._is_user_speaking():
            return False
        if self._meter_age_ms() < METER_STALE_MS and int(self.meter.rms) >= USER_VAD_RMS_THRESHOLD:
            return False

        now = time.monotonic()

        # espera desde fin de habla (fin = _user_speaking_until, ya incluye hangover)
        if self._user_speaking_until:
            since_vad_end_ms = int((now - float(self._user_speaking_until)) * 1000)
            if since_vad_end_ms < PARTIAL_WAIT_AFTER_VAD_END_MS:
                return False

        # silencio “real”: desde la última actividad de voz (RMS) / cambios de texto relevantes
        vad_end_ts = float(self._user_speaking_until or 0.0)  # fin de habla + hangover
        silence_start = max(self.user_last_activity_ts, self._last_user_activity, vad_end_ts)
        silent_ms = int(max(0.0, now - silence_start) * 1000)


        # el parcial debe estar estable un poquito (evitas cortar a mitad de palabra)
        stable_ms = int((now - self._dg_last_text_ts) * 1000) if self._dg_last_text_ts else 999999

        return (silent_ms >= 700) and (stable_ms >= 200) #2000 y 350 \ 1000 y 200

    #csv costes
    def _export_costs_csv(self) -> str:
        path = LOG_DIR / "costs_global.csv"
        file_exists = path.exists()
        ts_iso = datetime.now(timezone.utc).isoformat()

        row = {
            "ts_iso": ts_iso,
            "call_id": self.call_id,
            "caller": self.caller,
            "called": self.called,
            "call_duration_s": self.call_duration_s, 

            "stt_seconds": f"{self.costs.stt_seconds():f}",
            "stt_cost": str(self.costs.stt_cost()),

            "tts_chars": str(self.costs.tts_chars),
            "tts_cost": str(self.costs.tts_cost()),

            "llm_calls": str(self.costs.llm_calls),
            "llm_prompt_tokens": str(self.costs.llm_prompt_tokens),
            "llm_completion_tokens": str(self.costs.llm_completion_tokens),
            "llm_cost": str(self.costs.llm_cost()),

            "total_cost": str(self.costs.total_cost()),
            "experiment": "deepseek",
            "tts_provider": TTS_PROVIDER,
            "llm_models_json": json.dumps(self.costs.llm_by_model, ensure_ascii=False),
        }

        fields = list(row.keys())
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if not file_exists:
                w.writeheader()
            w.writerow(row)

        return str(path)



    #helpers para dump de rms
    def _rms_open(self):
        if not RMS_DUMP or self._rms_f:
            return
        self._rms_path = str(RMS_DUMP_DIR / f"rms_{self.call_id}.csv")
        # line-buffered: escribe por líneas sin bloquear demasiado
        self._rms_f = open(self._rms_path, "w", buffering=1, encoding="utf-8")
        self._rms_f.write(
            "ts_iso,ts_epoch,ts_mono,call_id,phase,raw_rms,effective_rms,meter_age_ms,"
            "vad_local,dg_speaking,playback_active,user_buf_len\n"
        )
    def _rms_close(self):
        try:
            if self._rms_f:
                self._rms_f.flush()
                self._rms_f.close()
        finally:
            self._rms_f = None

    def _rms_dump(self, now_mono: float, rms: int):
        if not self._rms_f:
            return
        if (now_mono - self._rms_last_dump_ts) * 1000.0 < RMS_DUMP_EVERY_MS:
            return
        self._rms_last_dump_ts = now_mono

        ts_epoch = time.time()
        ts_iso = datetime.fromtimestamp(ts_epoch, tz=timezone.utc).isoformat()

        raw_rms = int(self.meter.rms or 0)
        effective_rms = int(rms)
        meter_age_ms = self._meter_age_ms()

        row = (
            f"{ts_iso},{ts_epoch:.3f},{now_mono:.6f},"
            f"{self.call_id},{self.phase.name},"
            f"{raw_rms},{effective_rms},{meter_age_ms},"
            f"{int(self._is_user_speaking())},"
            f"{int(getattr(self, '_dg_is_speaking', False))},"
            f"{int(self._tts_is_active())},"
            f"{len(self.user_buf)}\n"
        )
        try:
            self._rms_f.write(row)
        except Exception:
            pass


    #helper idle/nudge
    def _reset_idle(self):
        now = time.monotonic()
        self._idle_last_interaction_ts = now
        self._idle_nudged = False
        self._idle_nudge_end_ts = 0.0

    #helper para FSM
    def _emit(self, ev: Event):
        try:
            self.ev_q.put_nowait(ev)
        except asyncio.QueueFull:
            # si se llena, descartamos TICK primero, si no, descartamos el más viejo
            try:
                _ = self.ev_q.get_nowait()
                self.ev_q.task_done()
            except Exception:
                pass
            try:
                self.ev_q.put_nowait(ev)
            except Exception:
                pass

    #-+-+-+-+-+-+-+-+-
    def _meter_age_ms(self) -> int:
        if not self.meter.t:
            return 999999
        return int((time.monotonic() - float(self.meter.t)) * 1000)

    def _snapshot(self) -> dict:
        return {
            "phase": self.phase.name,
            "epoch": self._speech_epoch,
            "vad": int(self._is_user_speaking()), # usuario está hablando? según VAD 
            "dg": int(getattr(self, "_dg_is_speaking", False)), # usuario está hablanddo? segun Deepgram
            "rms": int(self.meter.rms), # valor RMS actual
            "audio": self._tts_audio_label(), # backend/identificador de audio del bot
        }

    def _agent_state_name(self) -> str | None:
        if not self.agent or not isinstance(getattr(self.agent, "state", None), dict):
            return None
        state = self.agent.state or {}
        return state.get("estado_actual") or state.get("s_state")

    def _publish_debug_event(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        phase: str | None = None,
        agent_state: str | None = None,
        turn_id: int | None = None,
        epoch: int | None = None,
        store: bool = True,
    ):
        try:
            publish_runtime_event(
                self.call_id,
                kind,
                payload or {},
                phase=phase or self.phase.name,
                agent_state=(self._agent_state_name() if agent_state is None else agent_state),
                turn_id=(self._active_turn_id or None) if turn_id is None else turn_id,
                epoch=self._speech_epoch if epoch is None else epoch,
                store=store,
            )
        except Exception:
            log.debug("[%s] no se pudo publicar evento runtime=%s", self.call_id, kind, exc_info=True)

    def _push_debug_snapshot(self, **fields: Any):
        snapshot = self._snapshot()
        payload = {
            "chan_id": self.chan_id,
            "from_number": self.caller or "unknown",
            "to_number": self.called or "unknown",
            "phase": snapshot["phase"],
            "agent_state": self._agent_state_name(),
            "turn_id": self._active_turn_id or None,
            "epoch": snapshot["epoch"],
            "vad": snapshot["vad"],
            "dg": snapshot["dg"],
            "rms": snapshot["rms"],
            "audio": snapshot["audio"],
        }
        payload.update(fields)
        try:
            update_call_snapshot(self.call_id, **payload)
        except Exception:
            log.debug("[%s] no se pudo actualizar snapshot debug", self.call_id, exc_info=True)

    def _log_state(self, tag: str, **extra):
        s = self._snapshot()
        s.update(extra)
        kv = " ".join(f"{k}={v}" for k, v in s.items())
        log.info("[%s] %s %s", self.call_id, tag, kv)
        self._push_debug_snapshot(last_event_kind=tag.lower())
        debug_kind = DEBUG_LOG_EVENT_KINDS.get(tag)
        if debug_kind:
            self._publish_debug_event(
                debug_kind,
                s,
                phase=s.get("phase"),
                epoch=s.get("epoch"),
            )

    def _tts_is_active(self) -> bool:
        if self.tts_output_active:
            return True
        return bool(self.playback_id)

    def _tts_audio_label(self) -> str:
        if self.playback_id:
            return self.playback_id
        if self.tts_output_active:
            return self.tts_backend or 'tts'
        return '-'

    async def _get_tts_output(self) -> AsteriskTtsOutput:
        backend = (self.tts_backend or TTS_OUTPUT_BACKEND).strip().lower()
        if backend == 'media_ws':
            if not self.tts_ext_id:
                log.warning('[%s] media_ws no disponible; fallback a sound_file', self.call_id)
                self.tts_backend = 'sound_file'
            else:
                if not isinstance(self.tts_output, MediaWebSocketOutput):
                    self.tts_output = MediaWebSocketOutput(self, codec=TTS_MEDIA_CODEC)
                return self.tts_output

        if not isinstance(self.tts_output, SoundFileOutput):
            self.tts_output = SoundFileOutput(self)
        return self.tts_output

    async def _stop_tts_output(self, reason: str = ''):
        self.tts_cancelled = True
        if isinstance(self.tts_output, MediaWebSocketOutput) and self.tts_backend == 'media_ws':
            await self.tts_output.cancel(reason)
            return
        await self._stop_playback(reason)

    async def _close_tts_output(self):
        output = self.tts_output
        self.tts_output = None
        self.tts_output_active = False
        if output is not None:
            try:
                await output.close()
            except Exception:
                log.exception('[%s] error cerrando salida TTS', self.call_id)

    async def _telemetry_loop(self):
        period = max(0.1, TELEMETRY_EVERY_MS / 1000.0)

        while True:
            await asyncio.sleep(period)
            if self._stopping:
                return

            snap = self._snapshot()
            vad = int(snap["vad"])
            dg = int(snap["dg"])

            # Flancos (cambios)
            if self._last_vad is None:
                self._last_vad = vad

            if vad != self._last_vad:
                self._last_vad = vad
                self._log_state("VAD_SPEECH")

            # Heartbeat (cada X ms o solo si cambia algo clave)
            key = (snap["phase"], vad, dg)

            if TELEMETRY_ONLY_ON_CHANGE and key == self._last_hb_key:
                continue
            self._last_hb_key = key
            self._push_debug_snapshot()

            if TELEMETRY_LEVEL == "DEBUG":
                log.debug("[%s] HB %s", self.call_id, " ".join(f"{k}={v}" for k, v in snap.items()))
            """ else:
                self._log_state("HB") """

    #-+-+-+-+-+-+-+-+-

    def _is_user_speaking(self) -> bool:
        return time.monotonic() < self._user_speaking_until

    def __post_init__(self):
        # tools.py usa conversation_id
        self.conversation_id = self.call_id
        self._vad_prev = self._is_user_speaking()

    async def _get_channel_var_safe(self, variable: str) -> str:
        try:
            return (await self.ari.get_channel_var(self.chan_id, variable)).strip()
        except Exception:
            log.debug("[%s] get_channel_var failed variable=%s", self.call_id, variable, exc_info=True)
            return ""

    def _extract_called_candidate(self, raw_value: str) -> str:
        value = (raw_value or "").strip()
        if not value or value.lower() == "unknown":
            return ""

        match = re.search(r"(?:\+|00)?\d{6,15}", value)
        if match:
            candidate = match.group(0)
        else:
            candidate = value

        if candidate.startswith("00") and len(candidate) > 2:
            candidate = "+" + candidate[2:]

        digits = re.sub(r"\D", "", candidate)
        if len(digits) < 6:
            return ""

        return candidate

    async def _resolve_called_number(self):
        original_called = self.called or "unknown"
        candidate_map: dict[str, str] = {}
        resolved = self._extract_called_candidate(original_called)
        fallback_did = normalize_tel(os.getenv("SERVICE_DID", ""))

        for variable in ARI_CALLED_NUMBER_VARS:
            raw = await self._get_channel_var_safe(variable)
            if raw:
                candidate_map[variable] = raw
            parsed = self._extract_called_candidate(raw)
            if parsed and not resolved:
                resolved = parsed

        if resolved:
            self.called = normalize_tel(resolved)
        elif fallback_did:
            self.called = fallback_did

        log.info(
            "[%s] CALLED_RESOLUTION original=%s resolved=%s fallback=%s candidates=%s",
            self.call_id,
            original_called,
            self.called,
            fallback_did or "",
            candidate_map,
        )

    def _task_done(self, t: asyncio.Task):
        try:
            t.result()
        except asyncio.CancelledError:
            return
        except Exception:
            log.exception("💥 Task %s terminó con error", t.get_name())

    def _set_phase(self, new_phase: Phase):
        if self.phase != new_phase:
            self.phase = new_phase
            self._log_state("PHASE")

    def _next_turn_id(self) -> int:
        self._turn_seq += 1
        return self._turn_seq

    # ====== hooks para tools.py ======
    def colgar(self):
        # Puede ser llamado desde el thread del agente (preview)
        with self._tool_lock:
            if self._tool_buffer_active:
                self._tool_effects["hangup"] = True
                return
        self._hangup_requested = True

    def handle_transfer(self, num: str):
        target = normalize_tel(num)
        with self._tool_lock:
            if self._tool_buffer_active:
                self._tool_effects["transfer_target"] = target
                return
        if target:
            self._transfer_target = target



    async def _apply_tool_effects(self, effects: dict, base_state: dict | None = None):
        result = {
            "actions": [],
            "external_context_patch": {},
            "action_feedback_patch": {},
        }

        if effects.get("hangup"):
            self._hangup_requested = True
        if effects.get("transfer_target"):
            self._transfer_target = effects.get("transfer_target")

        pending_actions = list(effects.get("pending_commit_actions") or [])
        if not pending_actions:
            return result

        for action in pending_actions:
            kind = (action or {}).get("kind")
            name = (action or {}).get("name")
            args = dict((action or {}).get("args") or {})
            try:
                if kind == "hangup":
                    self._hangup_requested = True
                    result["action_feedback_patch"] = merge_nested_dict(
                        result["action_feedback_patch"],
                        {
                            "hangup": {
                                "status": "committed",
                                "result": {"success": True, "message": "Llamada finalizada"},
                            }
                        },
                    )
                    result["actions"].append({
                        "kind": kind,
                        "name": name or "hangup",
                        "success": True,
                        "args": args,
                        "result": {"success": True, "message": "Llamada finalizada"},
                    })
                    continue
                if kind == "transfer":
                    target = normalize_tel(args.get("num") or args.get("target") or "")
                    if target:
                        self._transfer_target = target
                    result["action_feedback_patch"] = merge_nested_dict(
                        result["action_feedback_patch"],
                        {
                            "transfer": {
                                "status": ("committed" if target else "failed"),
                                "target": target,
                                "result": {
                                    "success": bool(target),
                                    "target": target,
                                    "message": ("Transferencia preparada correctamente" if target else "No se pudo preparar la transferencia"),
                                },
                            }
                        },
                    )
                    result["actions"].append({
                        "kind": kind,
                        "name": name or "transfer",
                        "success": bool(target),
                        "args": args,
                        "result": {
                            "success": bool(target),
                            "target": target,
                            "message": ("Transferencia preparada correctamente" if target else "No se pudo preparar la transferencia"),
                        },
                    })
                    continue
                if kind == "mcp_write":
                    tool = getattr(self, "mcp_tools_by_name", {}).get(name)
                    if tool is None:
                        log.warning("[%s] pending MCP write sin tool=%s", self.call_id, name)
                        result["action_feedback_patch"] = merge_nested_dict(
                            result["action_feedback_patch"],
                            {
                                name: {
                                    "status": "failed",
                                    "result": {"success": False, "message": f"Tool MCP no encontrada: {name}"},
                                }
                            } if name else {},
                        )
                        result["actions"].append({
                            "kind": kind,
                            "name": name,
                            "success": False,
                            "args": args,
                            "result": {"success": False, "message": f"Tool MCP no encontrada: {name}"},
                        })
                        continue
                    out = await tool.ainvoke(args)
                    obs = parse_runtime_tool_payload(out)
                    success = tool_observation_success(name or "", obs)
                    if isinstance(base_state, dict):
                        state_for_patch = base_state
                    elif self.agent and isinstance(getattr(self.agent, "state", None), dict):
                        state_for_patch = self.agent.state
                    else:
                        state_for_patch = {}
                    external_patch, action_patch = normalize_committed_tool_effects(name or "", obs, state_for_patch, args)
                    action_patch = merge_nested_dict(
                        action_patch,
                        {
                            name: {
                                "status": ("committed" if success else "failed"),
                                "result": obs,
                            }
                        } if name else {},
                    )
                    result["external_context_patch"] = merge_nested_dict(result["external_context_patch"], external_patch)
                    result["action_feedback_patch"] = merge_nested_dict(result["action_feedback_patch"], action_patch)
                    result["actions"].append({
                        "kind": kind,
                        "name": name,
                        "success": success,
                        "args": args,
                        "result": obs,
                    })
            except Exception:
                log.exception("[%s] error aplicando pending action kind=%s name=%s", self.call_id, kind, name)
                result["action_feedback_patch"] = merge_nested_dict(
                    result["action_feedback_patch"],
                    {
                        name: {
                            "status": "failed",
                            "result": {"success": False, "message": f"Error ejecutando {name or kind}"},
                        }
                    } if name else {},
                )
                result["actions"].append({
                    "kind": kind,
                    "name": name,
                    "success": False,
                    "args": args,
                        "result": {"success": False, "message": f"Error ejecutando {name or kind}"},
                })

        return result

    def _clone_agent_state(self) -> dict[str, Any]:
        if not self.agent or not isinstance(getattr(self.agent, "state", None), dict):
            return {}
        state = dict(self.agent.state)
        state["messages"] = list(self.agent.state.get("messages", []))
        state["slots"] = dict(self.agent.state.get("slots", {}))
        state["external_context"] = dict(self.agent.state.get("external_context", {}))
        state["action_feedback"] = dict(self.agent.state.get("action_feedback", {}))
        state["var_temp_meta"] = dict(self.agent.state.get("var_temp_meta", {}))
        pending = self.agent.state.get("pending_b_job")
        state["pending_b_job"] = dict(pending) if isinstance(pending, dict) else pending
        return state

    def _var_temp_ready_for_auto_turn(self) -> bool:
        if not self.agent:
            return False
        state = self.agent.state or {}
        raw = str(state.get("var_temp_raw") or "").strip()
        meta = dict(state.get("var_temp_meta") or {})
        control_note = dict(meta.get("control_note") or {})
        if not raw or not meta:
            return False
        if meta.get("consumed"):
            return False
        if not bool(control_note.get("s_followup")):
            return False
        job_id = meta.get("job_id")
        if job_id and job_id == state.get("last_consumed_var_temp_job_id"):
            return False
        return True

    async def _commit_background_job_result(self, task: asyncio.Task, job: dict | None):
        job = dict(job or {})
        job_id = job.get("job_id")
        source_turn_id = int(job.get("source_turn_id") or 0)

        if self.pending_b_task is task:
            self.pending_b_task = None
            self.pending_b_job = None
            self.pending_b_write_gate = None

        if not self.agent:
            return

        current_state = self._clone_agent_state()
        current_pending = current_state.get("pending_b_job") or {}
        current_pending_id = current_pending.get("job_id") if isinstance(current_pending, dict) else None
        if job_id and current_pending_id != job_id:
            log.info("[%s] stale B job result ignored job=%s current=%s", self.call_id, job_id, current_pending_id)
            return

        try:
            result = task.result()
        except asyncio.CancelledError:
            log.info("[%s] B job cancelado job=%s", self.call_id, job_id)
            self._publish_debug_event(
                "background_job_cancelled",
                {"job_id": job_id, "source_turn_id": source_turn_id},
                turn_id=source_turn_id or None,
            )
            current_state["pending_b_job"] = None
            self.agent.commit(current_state)
            return
        except Exception as exc:
            log.exception("[%s] B job error job=%s", self.call_id, job_id)
            self._publish_debug_event(
                "background_job_error",
                {
                    "job_id": job_id,
                    "source_turn_id": source_turn_id,
                    "error": repr(exc),
                },
                turn_id=source_turn_id or None,
            )
            result = {
                "var_temp_raw": f"Error interno resolviendo el trabajo: {exc!r}",
                "var_temp_meta": {
                    "job_id": job_id,
                    "source_turn_id": source_turn_id,
                    "procedure_key": job.get("procedure_key"),
                    "tool_name": "__b_exception__",
                    "success": False,
                    "status": "failed",
                    "updated_at": time.time(),
                    "control_note": {
                        "status": "failed",
                        "s_followup": True,
                        "followup_kind": "inform",
                        "blocker": "other",
                        "reason": "Error interno resolviendo el trabajo.",
                        "procedure_key": job.get("procedure_key"),
                    },
                    "consumed": False,
                },
                "external_context": current_state.get("external_context", {}),
                "action_feedback": current_state.get("action_feedback", {}),
            }

        new_state = self._clone_agent_state()
        new_state["pending_b_job"] = None
        new_state["external_context"] = merge_nested_dict(
            new_state.get("external_context", {}),
            result.get("external_context", {}),
        )
        new_state["action_feedback"] = merge_nested_dict(
            new_state.get("action_feedback", {}),
            result.get("action_feedback", {}),
        )

        raw = str(result.get("var_temp_raw") or "").strip()
        meta = dict(result.get("var_temp_meta") or {})
        if raw:
            interrupted = self._turn_seq > source_turn_id
            meta["interrupted_by_user"] = interrupted
            control_note = dict(meta.get("control_note") or {})
            if control_note:
                control_note["s_followup"] = bool(control_note.get("s_followup")) and not interrupted
                meta["control_note"] = control_note
                meta["ready_for_auto_turn"] = bool(control_note.get("s_followup"))
            else:
                meta["ready_for_auto_turn"] = bool(meta.get("ready_for_auto_turn")) and not interrupted
            meta.setdefault("consumed", False)
            new_state["var_temp_raw"] = raw
            new_state["var_temp_meta"] = meta

        self.agent.commit(new_state)
        log.info(
            "[%s] B job completed job=%s auto_ready=%s tool=%s",
            self.call_id,
            meta.get("job_id"),
            (meta.get("control_note") or {}).get("s_followup"),
            meta.get("tool_name"),
        )
        self._publish_debug_event(
            "background_job_completed",
            {
                "job_id": meta.get("job_id"),
                "source_turn_id": source_turn_id,
                "procedure_key": meta.get("procedure_key"),
                "tool_name": meta.get("tool_name"),
                "status": meta.get("status"),
                "ready_for_auto_turn": (meta.get("control_note") or {}).get("s_followup"),
                "success": meta.get("success"),
                "interrupted_by_user": meta.get("interrupted_by_user"),
            },
            turn_id=source_turn_id or None,
        )

    def _attach_background_job(self, task: asyncio.Task | None, job: dict | None, write_gate: asyncio.Event | None):
        if task is None or not job:
            return
        self.pending_b_task = task
        self.pending_b_job = dict(job)
        self.pending_b_write_gate = write_gate

        def _done(t: asyncio.Task):
            asyncio.create_task(self._commit_background_job_result(t, job))

        task.add_done_callback(_done)
        task.add_done_callback(self._task_done)

    async def _max_call_duration_loop(self):
        if CALL_MAX_DURATION_S <= 0:
            return
        try:
            await asyncio.sleep(CALL_MAX_DURATION_S)
        except asyncio.CancelledError:
            return

        if self._stopping or self._handoff_done:
            return

        self._log_state("MAX_DURATION_HANGUP", limit_s=CALL_MAX_DURATION_S)
        asyncio.create_task(self.stop(hangup_main=True))

    #creo que se puede quitar, dg no es muy util para saber si se está hablando
    async def _on_dg_speech(self, is_on: bool):
        prev = self._dg_is_speaking
        self._dg_is_speaking = bool(is_on)


    @staticmethod
    def wrap_tool_with_logging(tool):
        def _normalize_tool_output(out):
            if isinstance(out, str):
                return out

            if isinstance(out, list):
                texts = []
                for item in out:
                    if isinstance(item, dict) and item.get("type") == "text":
                        txt = item.get("text")
                        if txt:
                            texts.append(txt)
                if texts:
                    return "\n".join(texts)
                return json.dumps(out, ensure_ascii=False)

            if isinstance(out, dict):
                return json.dumps(out, ensure_ascii=False)

            return str(out)

        async def logged_coroutine(**kwargs):
            kwargs = normalize_phone_fields(kwargs)

            log.info(
                "🟣 MCP TOOL START name=%s input=%s",
                tool.name,
                json.dumps(kwargs, ensure_ascii=False, default=str),
            )
            try:
                out = await tool.ainvoke(kwargs)
                log.info("🟢 MCP TOOL END   name=%s output=%s", tool.name, str(out)[:2000])
                return _normalize_tool_output(out)
            except Exception:
                log.exception("🔴 MCP TOOL ERROR name=%s", tool.name)
                raise

        def logged_func(**kwargs):
            raise NotImplementedError("Usa solo la vía async para tools MCP")

        return StructuredTool.from_function(
            func=logged_func,
            coroutine=logged_coroutine,
            name=tool.name,
            description=tool.description,
            args_schema=tool.args_schema,
            infer_schema=False,
            return_direct=getattr(tool, "return_direct", False),
            response_format="content",
        )

    async def start(self):
        log.info("📞 [%s] start channel=%s", self.call_id, self.chan_id)
        register_call(
            self.call_id,
            chan_id=self.chan_id,
            from_number=self.caller or "unknown",
            to_number=self.called or "unknown",
            phase=self.phase.name,
            agent_state=self._agent_state_name(),
            turn_id=self._active_turn_id or None,
            epoch=self._speech_epoch,
            vad=int(self._is_user_speaking()),
            dg=int(getattr(self, "_dg_is_speaking", False)),
            rms=int(self.meter.rms),
            audio=self._tts_audio_label(),
        )

        self._call_start_mono = time.monotonic()

        
        self._rms_open()
        if self._rms_path:
            log.info("📈 [%s] RMS dump -> %s", self.call_id, self._rms_path)

        await self.ari.answer(self.chan_id)
        await self._resolve_called_number()
        emit_summary(
            "CALL_START",
            call_id=self.call_id,
            from_number=self.caller or "unknown",
            to_number=self.called or "unknown",
        )
        self._push_debug_snapshot(status="active")

        # --- Bridge mixing donde estará el usuario + BG ---
        self.mix_bridge_id = f"mix_{self.call_id}"
        await self.ari.create_bridge(self.mix_bridge_id)
        await self.ari.add_to_bridge(self.mix_bridge_id, [self.chan_id])


        loop = asyncio.get_running_loop()
        self.rtp_proto = RTPReceiver(
            self.audio_q,
            call_id=self.call_id,
            meter=self.meter,
            byteswap_16bit=RTP_BYTESWAP,
        )
        self.rtp_transport, _ = await loop.create_datagram_endpoint(
            lambda: self.rtp_proto,
            local_addr=("0.0.0.0", 0),
        )
        local_port = self.rtp_transport.get_extra_info("sockname")[1]
        external_host = f"127.0.0.1:{local_port}"
        log.info("🎧 [%s] escuchando RTP en %s (byteswap=%s)", self.call_id, external_host, RTP_BYTESWAP)

        self.bridge_id = f"svc_{self.call_id}"
        self.snoop_id = f"snoop_{self.call_id}"
        self.ext_id = f"ext_{self.call_id}"
        self.tts_ext_id = ""
        self.pending_mix_aux.clear()
        self.tts_ready_evt.clear()

        self.pending_aux = {self.snoop_id, self.ext_id}
        self.bridge_done = False

        await self.ari.create_bridge(self.bridge_id)
        await self.ari.snoop(self.chan_id, self.snoop_id)
        await self.ari.external_media(self.ext_id, external_host, fmt="slin16")

        if self.tts_backend == "media_ws":
            self.tts_ext_id = f"tts_{self.call_id}"
            self.pending_mix_aux = {self.tts_ext_id}
            try:
                await self.ari.external_media(
                    self.tts_ext_id,
                    "INCOMING",
                    fmt=TTS_MEDIA_CODEC,
                    transport="websocket",
                    encapsulation="none",
                    connection_type="server",
                )
                log.info("🔊 [%s] externalMedia websocket TTS solicitado: %s", self.call_id, self.tts_ext_id)

                # En chan_websocket/INCOMING el connection id existe al crear el canal;
                # no podemos esperar a un StasisStart para abrir el media WS o caemos en deadlock.
                try:
                    await self.ari.add_to_bridge(self.mix_bridge_id, [self.tts_ext_id])
                    self.pending_mix_aux.clear()
                    log.info("🔊 [%s] TTS externalMedia añadido al mix bridge inmediatamente", self.call_id)
                except Exception:
                    log.warning(
                        "[%s] no se pudo añadir TTS externalMedia al mix bridge todavía; se reintentará en StasisStart",
                        self.call_id,
                    )

                self.tts_ready_evt.set()
            except Exception:
                log.exception("[%s] no se pudo iniciar media_ws TTS; fallback a sound_file", self.call_id)
                self.tts_backend = "sound_file"
                self.tts_ext_id = ""
                self.pending_mix_aux.clear()
                self.tts_ready_evt.set()
        else:
            self.tts_ready_evt.set()

        log.info("⏳ [%s] esperando StasisStart de STT: %s", self.call_id, self.pending_aux)

        self.mcp_lookup_api_key = os.getenv("SECRETIA_N8N_API_KEY", "")
        self.mcp_access_token = None
        self.mcp_token_expires_at = 0
        self.mcp_commoner = None
        self.mcp_tickets = []

        auth = SecretiaMCPAuth(self)
        access_token = await asyncio.to_thread(auth.refresh_if_needed)
        try:
            self.mcp_client, self.mcp_tools = await load_secretia_mcp_tools(access_token)
            self.mcp_tools = [self.wrap_tool_with_logging(t) for t in self.mcp_tools]
            self.mcp_tools_by_name = {t.name: t for t in self.mcp_tools}
            log.info("✅ [%s] MCP cargado: %s", self.call_id, [t.name for t in self.mcp_tools])
        except Exception:
            log.exception("❌ [%s] error cargando herramientas MCP", self.call_id)
            self.mcp_client, self.mcp_tools = None, []
            self.mcp_tools_by_name = {}

        self.agent = AgentCore(self.mcp_tools)
        if self.agent and isinstance(getattr(self.agent, "state", None), dict):
            current_external = dict(self.agent.state.get("external_context", {}))
            current_external["call_id"] = self.call_id
            current_external["from_number"] = self.caller or "unknown"
            current_external["to_number"] = self.called or "unknown"
            self.agent.state["external_context"] = current_external
            log.info("[%s] CALL_CONTEXT injected into agent from=%s to=%s", self.call_id, self.caller, self.called)
            self._push_debug_snapshot()

        self.dg = DeepgramLive(
            self.audio_q,
            self.on_utterance_text,
            on_any_transcript=self.on_any_transcript,
            on_speech_event=self._on_dg_speech,
            on_audio_bytes=self.costs.add_stt_bytes,
        )

        dg_task = asyncio.create_task(self.dg.run(), name=f"dg_{self.call_id}")
        turn_task = asyncio.create_task(self._turn_manager_loop(), name=f"turn_{self.call_id}")
        barge_task = asyncio.create_task(self._barge_monitor_loop(), name=f"barge_{self.call_id}")
        tele_task = asyncio.create_task(self._telemetry_loop(), name=f"tele_{self.call_id}")
        max_task = asyncio.create_task(self._max_call_duration_loop(), name=f"maxdur_{self.call_id}")
        bg_task = asyncio.create_task(self._bg_loop(), name=f"bg_{self.call_id}")


        self.tasks = [dg_task, turn_task, barge_task, tele_task, max_task, bg_task]
        for t in self.tasks:
            t.add_done_callback(self._task_done)

    async def stop(self, hangup_main: bool = True):
        if self._stopping:
            return
        self._stopping = True

        self.call_duration_s = round(time.monotonic() - float(self._call_start_mono), 2)

        if hangup_main:
            try:
                await self.ari.hangup(self.chan_id)
            except Exception:
                pass


        try:
            await self._send_call_ended(reason=f"stop(hangup_main={hangup_main})")
        except Exception:
            pass

        try:
            await self._stop_tts_output(reason="stop()")
        except Exception:
            pass

        # --- parar BG (canal + playback) y destruir bridge mixing ---
        self._bg_stop = True
        try:
            await self._stop_bg(reason="stop()")
        except Exception:
            pass


        if self.mix_bridge_id:
            try:
                await self.ari.destroy_bridge(self.mix_bridge_id)
            except Exception:
                pass
            self.mix_bridge_id = ""


        log.info("🧹 [%s] stop (hangup_main=%s)", self.call_id, hangup_main)
        self._publish_debug_event(
            "call_stop",
            {
                "hangup_main": hangup_main,
                "handoff_done": self._handoff_done,
                "duration_s": self.call_duration_s,
            },
        )

        if self.think_ms_count > 0:
            avg = self.think_ms_sum / self.think_ms_count
            log.info(
                "📊 [%s] THINK stats: n=%d avg=%.1fms min=%dms max=%dms",
                self.call_id, self.think_ms_count, avg, self.think_ms_min, self.think_ms_max
            )
        else:
            log.info("📊 [%s] THINK stats: n=0", self.call_id)

        if self.sil2think_ms_count > 0:
            avg = self.sil2think_ms_sum / self.sil2think_ms_count
            log.info(
                "📊 [%s] VAD->THINK stats: n=%d avg=%.1fms min=%dms max=%dms",
                self.call_id, self.sil2think_ms_count, avg, self.sil2think_ms_min, self.sil2think_ms_max
            )
        else:
            log.info("📊 [%s] VAD->THINK stats: n=0", self.call_id)

        e2e = _summary(self.lat_e2e_ms)
        stt = _summary(self.lat_vad2think_ms)   # tu transcription
        llm = _summary(self.lat_llm_ms)
        tts = _summary(self.lat_tts_ms)

        log.info("📈 [%s] End-to-end latency: p90=%d median=%d min=%d (n=%d)", self.call_id, e2e["p90"], e2e["median"], e2e["min"], e2e["n"])
        log.info("📈 [%s] Transcription (VAD->THINK): p90=%d median=%d min=%d (n=%d)", self.call_id, stt["p90"], stt["median"], stt["min"], stt["n"])
        log.info("📈 [%s] LLM latency: p90=%d median=%d min=%d (n=%d)", self.call_id, llm["p90"], llm["median"], llm["min"], llm["n"])
        log.info("📈 [%s] TTS latency: p90=%d median=%d min=%d (n=%d)", self.call_id, tts["p90"], tts["median"], tts["min"], tts["n"])


        try:
            out = await asyncio.to_thread(self._export_csv)
            log.info("📄 [%s] métricas exportadas: %s", self.call_id, out)
        except Exception:
            log.exception("Error exportando métricas a XLSX")

        b_total = self.costs.total_cost()
        stt_s = self.costs.stt_seconds()
        stt_cost = self.costs.stt_cost()
        tts_cost = self.costs.tts_cost()
        llm_cost = self.costs.llm_cost()

        log.info("💰 [%s] COSTE llamada: total=%s | stt=%s (%.2fs) | tts=%s (%d chars) | llm=%s (%d calls, in=%d tok, out=%d tok)",
                self.call_id,
                str(b_total),
                str(stt_cost), float(stt_s),
                str(tts_cost), self.costs.tts_chars,
                str(llm_cost), self.costs.llm_calls, self.costs.llm_prompt_tokens, self.costs.llm_completion_tokens)
        emit_summary(
            "CALL_END",
            call_id=self.call_id,
            duration_s=self.call_duration_s,
            llm_calls=self.costs.llm_calls,
            total_cost=str(b_total),
            e2e_p90_ms=e2e["p90"],
            llm_p90_ms=llm["p90"],
            tts_p90_ms=tts["p90"],
        )
        self._push_debug_snapshot(status="ended")

        try:
            out = await asyncio.to_thread(self._export_costs_csv)
            log.info("📄 [%s] costes exportados: %s", self.call_id, out)
        except Exception:
            log.exception("Error exportando costes")


        if self.dg:
            try:
                await self.dg.stop()
            except Exception:
                pass

        try:
            await self._close_tts_output()
        except Exception:
            pass

        # cancelar tasks (menos la actual)
        current = asyncio.current_task()
        for t in list(self.tasks):
            if t is current:
                continue
            t.cancel()

        try:
            if self.rtp_proto:
                self.rtp_proto.close()
        except Exception:
            pass
        try:
            if self.rtp_transport:
                self.rtp_transport.close()
        except Exception:
            pass

        # colgar auxiliares
        for ch in [self.snoop_id, self.ext_id, self.tts_ext_id]:
            if ch:
                try:
                    await self.ari.hangup(ch)
                except Exception:
                    pass

        # destruir bridge de snoop/external
        if self.bridge_id:
            try:
                await self.ari.destroy_bridge(self.bridge_id)
            except Exception:
                pass
        
        #dump de rms
        try:
            self._rms_close()
        except Exception:
            pass

        # si hangup_main=False es porque el canal principal ha salido de Stasis (transfer/dialplan)

    # --------- BARGE-IN por RMS --------- aquí está el detector del habla del usuario neustro, el VAD local por RMS
    async def _barge_monitor_loop(self):
        """
        Cuando un poll (ventana de 50ms) supera el umbral definido (1200, USER_VAD_RMS_THRESHOLD), se suma 1 al hit count
        Se necesitan *required_hits* (3 hits, 50ms = 150ms) para detectar habla y parar al agente.
        """
        poll_s = max(0.02, BARGE_IN_RMS_POLL_MS / 1000.0) # RMS cada 50ms (BARGE_IN_RMS_POLL_MS)
        required_hits = max(1, int(BARGE_IN_RMS_HOLD_MS / max(1, BARGE_IN_RMS_POLL_MS))) # hits necesarios
        hangover_s = USER_VAD_HANGOVER_MS / 1000.0
        stale_s = METER_STALE_MS / 1000.0

        hits = 0
        vad_hits = 0

        while True:
            await asyncio.sleep(poll_s)

            now = time.monotonic()
            if (now - float(self.meter.t)) > stale_s:
                rms = 0
            else:
                rms = int(self.meter.rms)
                
            self._rms_dump(now, rms)

            # VAD de usuario (independiente del playback)
            if rms >= USER_VAD_RMS_THRESHOLD:
                self._last_user_activity = now
                self.user_last_activity_ts = now
                vad_hits += 1
                if vad_hits >= required_hits:
                    was_speaking = self._is_user_speaking()
                    self._user_speaking_until = now + hangover_s
                    self._last_user_activity = now
                    self.user_last_activity_ts = now
                    if not was_speaking:
                        self._speech_epoch += 1
                        self._emit(Event(EvType.SPEECH_START))
                        log.debug("[%s] user_speech_start epoch=%d rms=%d phase=%s playback=%s",
                                self.call_id, self._speech_epoch, rms, self.phase, self._tts_is_active())
            else:
                vad_hits = 0

            vad_now = (now < float(self._user_speaking_until or 0.0))

            if self._vad_prev and (not vad_now):
                self._vad_fall_ts = now

            self._vad_prev = vad_now


            # Barge-in real: solo si hay playback
            if not BARGE_IN or not self._tts_is_active():
                hits = 0
                continue

            if rms >= BARGE_IN_RMS_HARDSTOP:
                await self._stop_tts_output(reason=f"barge-in RMS hardstop ({rms})")
                hits = 0
                continue

            if now < self._barge_cooldown_until:
                hits = 0
                continue

            if rms >= BARGE_IN_RMS_THRESHOLD:
                hits += 1
                if hits >= required_hits:
                    await self._stop_tts_output(reason=f"barge-in RMS ({rms})")
                    hits = 0
            else:
                hits = 0

            
    def _export_csv(self) -> str:
        path = METRICS_CSV

        # Un único esquema (para que sea 1 CSV siempre)
        fields = [
            "ts_iso", "row_kind",
            "call_id", "chan_id", "caller", "called",

            # call-summary
            "metric_name", "n", "min", "median", "p90", "avg", "max",

            # per-turn
            "turn_id", "epoch", "user_text_len",
            "vad2think_ms", "llm_ms", "tts_ms", "e2e_ms",
            "played_ms", "finished_normally", "commit_ok",
        ]

        file_exists = path.exists()
        ts_iso = datetime.now(timezone.utc).isoformat()

        base = {
            "ts_iso": ts_iso,
            "call_id": self.call_id,
            "chan_id": self.chan_id,
            "caller": self.caller,
            "called": self.called,
        }

        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if not file_exists:
                w.writeheader()

            # 1) Resumen por llamada (4 filas)
            for metric_name, arr in [
                ("end_to_end_ms", self.lat_e2e_ms),
                ("transcription_ms(vad2think)", self.lat_vad2think_ms),
                ("llm_ms", self.lat_llm_ms),
                ("tts_ms", self.lat_tts_ms),
            ]:
                s = _summary(arr)
                row = dict(base)
                row.update({
                    "row_kind": "call",
                    "metric_name": metric_name,
                    "n": s["n"],
                    "min": s["min"],
                    "median": s["median"],
                    "p90": s["p90"],
                    "avg": s["avg"],
                    "max": s["max"],
                })
                w.writerow(row)

            # 2) Detalle por turno (N filas)
            for r in self.turn_rows:
                row = dict(base)
                row.update({
                    "row_kind": "turn",
                    "turn_id": r.get("turn_id", ""),
                    "epoch": r.get("epoch", ""),
                    "user_text_len": r.get("user_text_len", ""),
                    "vad2think_ms": r.get("vad2think_ms", ""),
                    "llm_ms": r.get("llm_ms", ""),
                    "tts_ms": r.get("tts_ms", ""),
                    "e2e_ms": r.get("e2e_ms", ""),
                    "played_ms": r.get("played_ms", ""),
                    "finished_normally": int(bool(r.get("finished_normally", False))),
                    "commit_ok": int(bool(r.get("commit_ok", False))),
                })
                w.writerow(row)

        return str(path)

    def _forced_rel(self, txt: str):
        """
        Devuelve:
        - "dup"  -> igual o más corto (repetición real)
        - "ext"  -> extensión del forced (aunque sea 1 carácter más)
        - "different" -> texto distinto
        - "none" -> sin forced activo
        """
        if not self._forced_partial_text:
            return "none"

        f = self._norm_txt(self._forced_partial_text)
        t = self._norm_txt(txt)

        if not f or not t:
            return "none"

        # EXACTAMENTE igual
        if t == f:
            return "dup"

        # más corto que el forced (ruido o reemisión)
        if f.startswith(t):
            return "dup"

        # empieza igual pero es MÁS LARGO -> EXTENSIÓN (aunque sea 1 char)
        if t.startswith(f) and len(t) > len(f):
            return "ext"

        return "different"


    async def on_any_transcript(self, transcript: str, is_final: bool, speech_final: bool):
        t = (transcript or "").strip()
        if not t:
            return

        now = time.monotonic()

        if self._should_drop_committed_text(t, self._speech_epoch):
            log.info("🧯 [%s] DROP transcript after commit epoch=%s text=%s", self.call_id, self._speech_epoch, t)
            return

        #si ya forzaste este texto en este epoch, ignora duplicados para que no se re-dispare FORCED_PARTIAL
        if (self._forced_partial_text
            and self._speech_epoch == self._forced_partial_epoch
            and now < self._forced_partial_until):
            
            rel = self._forced_rel(t)   # dup/ext/different/none

            if rel == "dup":
                return

            if rel == "ext":
                # actualiza el forced al más largo
                prev = self._forced_partial_text
                if len(t) > len(prev):  # 1 char más ya vale
                    self._forced_partial_text = t
                    self._forced_partial_until = now + (FORCED_PARTIAL_SUPPRESS_MS / 1000.0)

                    # estando en THINK, se cancela y se vuelve a COLLECT al recibir una extensión del parcial forzado
                    if self.phase == Phase.THINK and (now - self._forced_upgrade_last_ts) > 0.15:
                        self._forced_upgrade_last_ts = now
                        self._publish_debug_event(
                            "forced_upgrade",
                            {"reason": "forced_upgrade_interim", "text": t},
                            store=True,
                        )
                        self._emit(Event(EvType.UTT_FINAL, text=t, payload={"reason": "forced_upgrade_interim"}))
                        # no return, para que buffers/activity se actualicen también

        # Solo cuenta como “actividad” si cambia el texto o si es final
        changed = (t != self._dg_last_text) or is_final or speech_final
        if changed:
            self._dg_last_text = t
            self._dg_last_text_ts = now
            self._last_user_activity = now
            self.user_last_activity_ts = now

        # Guarda buffers para fallback
        if is_final:
            self._dg_final_parts.append(t)
            self._dg_partial = ""
        else:
            self._dg_partial = t

        # (opcional) log de interims
        if DG_LOG_INTERIM and (not is_final):
            if (now - self._dg_last_interim_log_ts) * 1000 >= DG_LOG_INTERIM_EVERY_MS:
                self._dg_last_interim_log_ts = now
                log.info("[%s] Texto Live: '%s'", self.call_id, t)
                self._publish_debug_event(
                    "transcript_live",
                    {
                        "text": t,
                        "is_final": is_final,
                        "speech_final": speech_final,
                    },
                    store=True,
                )

        # barge-in por transcript (solo si hay playback)
        if not BARGE_IN or not self._tts_is_active():
            return

        if now < self._barge_cooldown_until:
            return

        if len(t) < BARGE_IN_MIN_CHARS:
            return

        rms = int(self.meter.rms)
        if rms >= BARGE_IN_RMS_THRESHOLD:
            await self._stop_tts_output(reason=f"barge-in transcript (rms={rms}, text='{t}')")

    async def on_utterance_text(self, text: str, reason: str = "unknown"):
        text = (text or "").strip()
        if not text:
            return

        now = time.monotonic()
        event_epoch = self._speech_epoch
        if reason.startswith("forced_") and self._forced_partial_epoch:
            event_epoch = self._forced_partial_epoch

        if self._should_drop_committed_text(text, event_epoch):
            log.info("🧯 [%s] DROP utt_final after commit epoch=%s reason=%s text=%s", self.call_id, event_epoch, reason, text)
            return

        # --- forced rel: dup/ext/different ---
        rel = self._forced_rel(text)

        # --- anti-duplicado tras forced partial (ANTES de preempt) ---
        if (self._forced_partial_text
            and self._speech_epoch == self._forced_partial_epoch
            and now < self._forced_partial_until):

            if rel == "dup":
                log.info("🧯 [%s] DROP late final (%s) DUP forced='%s' got='%s'",
                        self.call_id, reason, self._forced_partial_text, text)
                return

            if rel == "ext":
                # “upgrade” del forced: NO lo concatenes luego
                self._forced_partial_text = text  # actualiza referencia
                self._forced_partial_until = now + (FORCED_PARTIAL_SUPPRESS_MS / 1000.0)

                log.info("🧩 [%s] FORCED_UPGRADE (%s) -> %s", self.call_id, reason, text)
                self._publish_debug_event(
                    "forced_upgrade",
                    {"reason": reason, "text": text},
                    store=True,
                )
                self._emit(Event(EvType.UTT_FINAL, text=text, payload={"reason": "forced_upgrade"}))
                return

        # si ya pasó la ventana o cambió epoch, limpia la marca
        if self._forced_partial_text and (now >= self._forced_partial_until or self._speech_epoch != self._forced_partial_epoch):
            self._forced_partial_text = ""
            self._forced_partial_until = 0.0
            self._forced_partial_epoch = 0

        # Si llega un final real, limpia buffers de fallback para no duplicar
        self._dg_partial = ""
        self._dg_final_parts.clear()
        self._dg_last_text = ""
        self._dg_last_text_ts = 0.0

        self._last_user_activity = now

        log.info("🗣️ [%s] TRANSCRIPCIÓN reason=%s: %s", self.call_id, reason, text)
        self._publish_debug_event(
            "transcript_final",
            {"reason": reason, "text": text},
            store=True,
        )

        # PREEMPT fuerte: si entra utt_final mientras el bot habla, cortamos sí o sí
        if self._tts_is_active():
            await self._stop_tts_output(reason="utt_final_while_speaking")

        self._emit(Event(EvType.UTT_FINAL, text=text, payload={"reason": reason}))


    # --------------------- BG_TECLADO -----------------
    async def _stop_bg(self, reason: str = ""):
        if not self.bg_playback_id:
            return
        pb = self.bg_playback_id
        self.bg_playback_id = None
        self.bg_done_evt.set()
        try:
            await self.ari.stop_playback(pb)
            log.info("🛑 [%s] BG parado (%s)", self.call_id, reason)
        except Exception:
            pass

    async def _bg_loop(self):
        if not self.bg_enabled:
            return

        self._bg_stop = False
        self.bg_done_evt.clear()

        while not self._stopping and not self._handoff_done and not self._bg_stop:
            # si no hay bg sonando, lo lanzamos

            if not self.bg_playback_id:
                try:
                    resp = await self.ari.bridge_play(self.mix_bridge_id, self.bg_media)
                    self.bg_playback_id = resp.get("id") if isinstance(resp, dict) else None

                except Exception:
                    log.exception("[%s] BG play error", self.call_id)
                    await asyncio.sleep(0.5)
                    continue

            # esperamos a que termine (PlaybackFinished lo señalará)
            try:
                await self.bg_done_evt.wait()
            finally:
                self.bg_done_evt.clear()

            # micro-delay para evitar bucle “apretado” si algo falla
            await asyncio.sleep(max(0.0, BG_RESTART_DELAY_MS / 1000.0))

    # --------- playback helpers ---------
    def notify_playback_finished(self, playback_id: str):
        # TTS (solo backend sound_file)
        if self.playback_id == playback_id:
            self.playback_done_evt.set()
            return

        # BG
        if self.bg_playback_id == playback_id:
            self.bg_playback_id = None
            self.bg_done_evt.set()
            return

    async def _stop_playback(self, reason: str = ""):
        if not self.playback_id:
            return
        pb = self.playback_id
        self._playback_was_stopped = True
        self.playback_id = None
        self.playback_done_evt.set()
        try:
            await self.ari.stop_playback(pb)
            log.info("🛑 [%s] playback parado (%s)", self.call_id, reason)
        except Exception:
            pass

    async def _play_tts(self, text: str) -> tuple[bool, int, int, int]:
        text = (text or "").strip()
        if not text:
            return (False, 0, 0, 0)

        async with self._play_lock:
            requested_backend = (self.tts_backend or TTS_OUTPUT_BACKEND).strip().lower()
            candidates = [requested_backend]
            if requested_backend != "sound_file":
                candidates.append("sound_file")

            last_error = None

            for backend in candidates:
                self.tts_backend = backend
                if backend == "sound_file":
                    self.tts_output = SoundFileOutput(self)

                output = await self._get_tts_output()
                token = configurar_backend_llamadas(self)
                t0 = time.monotonic()
                stream_iter = None
                try:
                    await output.start()
                    stream_iter = stream_tts(text)

                    async for chunk in stream_iter:
                        if output.was_cancelled() or self.tts_cancelled:
                            raise TTSPlaybackInterrupted("tts playback interrupted")
                        if chunk.error:
                            raise RuntimeError(chunk.error)
                        await output.write(chunk)

                    if output.was_cancelled() or self.tts_cancelled:
                        raise TTSPlaybackInterrupted("tts playback interrupted")

                    finished_normally, played_ms = await output.finish()
                    first_media_ts = output.first_media_ts or time.monotonic()
                    tts_ms = int(max(0.0, (first_media_ts - t0) * 1000.0))

                    if self._turn_ctx is not None:
                        self.lat_tts_ms.append(tts_ms)
                        self._turn_ctx["tts_ms"] = tts_ms

                    e2e_ms = 0
                    if self._turn_vad_end_ts:
                        e2e_ms = int((first_media_ts - self._turn_vad_end_ts) * 1000)
                        self.lat_e2e_ms.append(e2e_ms)
                        if self._turn_ctx is not None:
                            self._turn_ctx["e2e_ms"] = e2e_ms
                        self._turn_vad_end_ts = 0.0

                    self._log_state("TTS_READY", tts_ms=tts_ms, text_len=len(text), backend=self.tts_backend)
                    return (finished_normally, played_ms, tts_ms, e2e_ms)
                except TTSPlaybackInterrupted:
                    if stream_iter is not None:
                        aclose = getattr(stream_iter, "aclose", None)
                        if aclose is not None:
                            try:
                                await aclose()
                            except Exception:
                                pass
                    played_ms = int(self.tts_streamed_ms)
                    tts_ms = 0
                    if output.first_media_ts is not None:
                        tts_ms = int(max(0.0, (output.first_media_ts - t0) * 1000.0))
                    self._log_state("TTS_INTERRUPTED", played_ms=played_ms, backend=self.tts_backend)
                    return (False, played_ms, tts_ms, 0)
                except Exception as exc:
                    last_error = exc
                    log.exception("[%s] error reproduciendo TTS backend=%s", self.call_id, backend)
                    try:
                        await output.cancel(reason=f"error:{backend}")
                    except Exception:
                        pass
                finally:
                    reset_backend_llamadas(token)

            log.error("[%s] no se pudo generar TTS: %s", self.call_id, last_error)
            return (False, 0, 0, 0)

    async def _handoff_transfer(self, target: str):
        if self._handoff_done:
            return
        self._handoff_done = True

        target = normalize_tel(target)
        if not target:
            log.error("❌ [%s] transferencia solicitada sin número", self.call_id)
            return

        # 1) Parar audio del bot / BG (rápido) para que no interfiera
        try:
            await self._stop_tts_output(reason="transfer")
        except Exception:
            pass

        try:
            self._bg_stop = True
            await self._stop_bg(reason="transfer")
        except Exception:
            pass

        # (Opcional) parar Deepgram sin esperar a que vacíe todo
        try:
            if self.dg:
                await self.dg.stop()
        except Exception:
            pass

        # 2) Pasar el número al dialplan
        try:
            # antes de continue_in_dialplan(...)
            await self.ari.set_channel_var(self.chan_id, "ARI_TRANSFER", "1")
            await self.ari.set_channel_var(self.chan_id, "ARI_TRANSFER_CID", ARI_TRANSFER_CID)
            await self.ari.set_channel_var(self.chan_id, "TRANSFER_EXTEN", target)            # destino

        except Exception:
            log.exception("❌ [%s] set_channel_var TRANSFER_EXTEN falló", self.call_id)
            # aunque falle, intentamos el continue igual

        # 3) Salir de Stasis YA (esto es lo importante)
        log.info(
            "📞 [%s] TRANSFER solicitada a %s -> dialplan %s,%s,%s",
            self.call_id, target, TRANSFER_CONTEXT, "s", TRANSFER_PRIORITY
        )
        self._publish_debug_event(
            "transfer_requested",
            {
                "target": target,
                "context": TRANSFER_CONTEXT,
                "priority": TRANSFER_PRIORITY,
            },
        )

        try:
            await asyncio.wait_for(
                self.ari.continue_in_dialplan(self.chan_id, TRANSFER_CONTEXT, "s", TRANSFER_PRIORITY),
                timeout=3.0
            )
        except Exception:
            log.exception("❌ [%s] continue_in_dialplan falló", self.call_id)
            # si falla el continue, al menos cuelga para no dejar zombie:
            asyncio.create_task(self.stop(hangup_main=True))
            return



    async def _agent_preview(
        self,
        user_text: str | None,
        is_first: bool,
        trigger_kind: str,
        source_turn_id: int,
    ):
        if not self.agent:
            raise RuntimeError("agent no inicializado")

        with self._tool_lock:
            self._tool_effects = {}
            self._tool_buffer_active = True

        try:
            log.info("+AL AGENTE: user_text=%s", user_text)
            if not is_first and (user_text or "").strip():
                emit_summary(
                    "USER",
                    call_id=self.call_id,
                    state=(self.agent.state or {}).get("estado_actual") if self.agent else None,
                    text=(user_text or "").strip(),
                )
            preview = await _run_preview_with_session(
                self.agent,
                user_text,
                is_first,
                trigger_kind,
                source_turn_id,
                self.conversation_id,
                self,
            )
        finally:
            with self._tool_lock:
                effects = dict(self._tool_effects)
                self._tool_buffer_active = False
                self._tool_effects = {}

        return preview, effects

    # --- helpers para _turn_manager_loop ---
    def _collect_ready(self) -> bool:
        if not self.user_buf.strip():
            return False

        now = time.monotonic()

        # 2) si el medidor está fresco y RMS ya es alto, NO pensar
        if self._meter_age_ms() < METER_STALE_MS and self.meter.rms >= USER_VAD_RMS_THRESHOLD:
            return False

        # 3) tu condición actual
        if self._is_user_speaking():
            return False

        silent_ms = int((now - max(self.user_last_activity_ts, self._last_user_activity)) * 1000)
        since_final_ms = int((now - self.user_last_final_ts) * 1000)
        return (silent_ms >= COLLECT_SILENCE_MS) and (since_final_ms >= COLLECT_DEBOUNCE_MS)

    async def _start_think(
        self,
        turn_id: int,
        epoch: int,
        text: Optional[str],
        is_first: bool,
        trigger_kind: str,
    ):
        try:
            t0 = time.monotonic()

            vad_ms = 0
            if not is_first:
                vad_ms = self._record_vad_fall_to_think(t0)

            vad_end_ts = 0.0
            if vad_ms > 0:
                vad_end_ts = t0 - (vad_ms / 1000.0)

            preview, effects = await self._agent_preview(
                text,
                is_first=is_first,
                trigger_kind=trigger_kind,
                source_turn_id=turn_id,
            )
            think_ms = int((time.monotonic() - t0) * 1000)
            self._emit(Event(EvType.THINK_DONE, payload={
                "turn_id": turn_id,
                "epoch": epoch,
                "preview": preview,
                "answer": preview.first_text,
                "mode": preview.directive.mode,
                "procedure_key": preview.directive.procedure_key,
                "payload": preview.directive.payload,
                "effects": effects,
                "think_ms": think_ms,
                "vad_end_ts": vad_end_ts,
                "trigger_kind": trigger_kind,
            }))
        except asyncio.CancelledError:
            return
        except Exception as e:
            log.info("💥 [%s] THINK error", self.call_id)
            emit_summary("ERROR", call_id=self.call_id, stage="think", detail=repr(e))
            self._emit(Event(EvType.THINK_DONE, payload={
                "turn_id": turn_id,
                "epoch": epoch,
                "error": repr(e),
            }))

    async def _start_speak(self, answer: str) -> tuple[bool, int, int, int]:
        return await self._play_tts(answer)

    #para no perder texto antes del commit
    def _restore_inflight(self):
        if self._inflight_text:
            if self.user_buf:
                self.user_buf = (self._inflight_text + " " + self.user_buf).strip()
            else:
                self.user_buf = self._inflight_text
            self._inflight_text = ""

    def _looks_like_same_utterance(self, left: str, right: str) -> bool:
        left_tokens = self._norm_txt(left).split()
        right_tokens = self._norm_txt(right).split()
        if not left_tokens or not right_tokens:
            return False

        prefix_len = min(len(left_tokens), len(right_tokens), 3)
        if prefix_len >= 2 and left_tokens[:prefix_len] == right_tokens[:prefix_len]:
            return True

        left_set = set(left_tokens)
        right_set = set(right_tokens)
        overlap = len(left_set & right_set)
        min_size = min(len(left_set), len(right_set))
        return min_size > 0 and (overlap / min_size) >= 0.6

    def _merge_with_inflight_text(self, latest_text: str):
        latest = (latest_text or "").strip()
        inflight = (self._inflight_text or "").strip()

        if not inflight:
            if latest:
                self.user_buf = latest
            self._inflight_text = ""
            return

        if not latest:
            self.user_buf = inflight
            self._inflight_text = ""
            return

        inflight_norm = self._norm_txt(inflight)
        latest_norm = self._norm_txt(latest)

        if (
            inflight_norm == latest_norm
            or latest_norm.startswith(inflight_norm)
            or inflight_norm.startswith(latest_norm)
            or self._looks_like_same_utterance(inflight, latest)
        ):
            self.user_buf = latest if len(latest_norm) >= len(inflight_norm) else inflight
        else:
            self.user_buf = f"{inflight} {latest}".strip()

        self._inflight_text = ""

    async def _turn_manager_loop(self):
        if not self.agent:
            return

        # --- turno inicial (saludo) como THINK ---
        self._set_phase(Phase.THINK)
        self._active_turn_id = self._next_turn_id()
        self._active_epoch = self._speech_epoch

        self._turn_ctx = {
            "call_id": self.call_id,
            "turn_id": self._active_turn_id,
            "epoch": self._active_epoch,
            "user_text_len": 0,   # no viene de usuario
        }

        self._think_task = asyncio.create_task(
            self._start_think(
                self._active_turn_id,
                self._active_epoch,
                text="Hola",
                is_first=True,
                trigger_kind="user_turn",
            ),
            name=f"think_{self.call_id}_{self._active_turn_id}"
        )

        # tick periódico para evaluar silencio sin depender de eventos
        async def tick_loop():
            while not self._stopping:
                await asyncio.sleep(0.05)
                self._emit(Event(EvType.TICK))

        tick_task = asyncio.create_task(tick_loop(), name=f"tick_{self.call_id}")

        try:
            while not self._stopping:
                ev: Event = await self.ev_q.get()
                try:
                    now = time.monotonic()

                    # --- eventos de usuario: siempre marcan actividad ---
                    if ev.type == EvType.SPEECH_START:
                        self._forced_partial_text = ""
                        self._forced_partial_until = 0.0
                        self._forced_partial_epoch = 0
                        self._publish_debug_event("speech_start", {"ts": now}, store=True)

                        if self._committed_active:
                            log.info("🧯 [%s] CLEAR committed guard on speech_start old_epoch=%s new_epoch=%s", self.call_id, self._committed_epoch, self._speech_epoch)
                        self._committed_epoch = None
                        self._committed_text_norm = ""
                        self._committed_active = False

                        self._reset_idle()
                        self.user_last_activity_ts = now

                        if self.agent and self._var_temp_ready_for_auto_turn():
                            interrupted_state = self._clone_agent_state()
                            meta = dict(interrupted_state.get("var_temp_meta") or {})
                            meta["interrupted_by_user"] = True
                            control_note = dict(meta.get("control_note") or {})
                            if control_note:
                                control_note["s_followup"] = False
                                meta["control_note"] = control_note
                            meta["ready_for_auto_turn"] = False
                            interrupted_state["var_temp_meta"] = meta
                            self.agent.commit(interrupted_state)

                        # PREEMPT global: si estás en THINK o SPEAK → vuelve a COLLECT
                        if self.phase == Phase.THINK:
                            self._restore_inflight()
                            # cancela think si estaba
                            if self._think_task and not self._think_task.done():
                                self._think_task.cancel()
              
                            self._set_phase(Phase.COLLECT)
                            continue

                        if self.phase == Phase.SPEAK:
                            # para playback si estaba o cancelamos la resolución pendiente
                            if self._tts_is_active():
                                await self._stop_tts_output(reason="preempt:user_speech")
                            if self._speak_task and not self._speak_task.done():
                                self._speak_task.cancel()
                            self._set_phase(Phase.COLLECT)
                            continue

                        # si ya estás en COLLECT, no haces nada más
                        continue

                    if ev.type == EvType.UTT_FINAL and ev.text:
                        reason = (ev.payload or {}).get("reason", "")
                        txt = ev.text.strip()

                        self._reset_idle()

                        # si estás hablando, cortamos (redundante con el hook, pero robusto)
                        if self._tts_is_active():
                            await self._stop_tts_output(reason="preempt:utt_final")

                        self.user_last_final_ts = now
                        #self.user_last_activity_ts = now

                        """ # bufferiza
                        if not self.user_buf:
                            self.user_buf = ev.text.strip()
                        else:
                            self.user_buf = (self.user_buf + " " + ev.text.strip()).strip() """

                        if reason in ("forced_upgrade","forced_upgrade_interim"):
                            self.user_buf = txt
                        else:
                            if not self.user_buf:
                                self.user_buf = txt
                            else:
                                self.user_buf = (self.user_buf + " " + txt).strip()

                        # si estabas en THINK/SPEAK, preempt igual
                        if self.phase == Phase.THINK:
                            self._merge_with_inflight_text(txt)
                            if self._think_task and not self._think_task.done():
                                self._think_task.cancel()

                            self._set_phase(Phase.COLLECT)
                        elif self.phase == Phase.SPEAK:
                            self._merge_with_inflight_text(txt)
                            if self._tts_is_active():
                                await self._stop_tts_output(reason="preempt:utt_final")
                            if self._speak_task and not self._speak_task.done():
                                self._speak_task.cancel()
                            self._set_phase(Phase.COLLECT)


                    # --- transición COLLECT -> THINK por silencio estable ---
                    if self.phase == Phase.COLLECT:
                        if self._hangup_requested:
                            asyncio.create_task(self.stop(hangup_main=True))
                            return
                        if self._transfer_target:
                            target = self._transfer_target
                            self._transfer_target = None
                            await self._handoff_transfer(target)
                            return

                        # --- IDLE nudge / hangup ---
                        if IDLE_NUDGE_AFTER_S > 0 and IDLE_HANGUP_AFTER_S > 0:
                            # Solo cuando de verdad se está “esperando al usuario”
                            if (not self.user_buf.strip()
                                and not self._tts_is_active()
                                and not self._is_user_speaking()
                                and not (self._think_task and not self._think_task.done())):

                                now = time.monotonic()

                                # 1) Aún no se lanza nudge
                                if (not self._idle_nudged) and ((now - self._idle_last_interaction_ts) >= IDLE_NUDGE_AFTER_S):
                                    self._idle_nudged = True

                                    async def nudge_speak():
                                        # hablar “sistema”, sin commit de agente
                                        self._set_phase(Phase.SPEAK)
                                        await self._play_tts(IDLE_NUDGE_TEXT)
                                        self._idle_nudge_end_ts = time.monotonic()
                                        self._set_phase(Phase.COLLECT)

                                    if self._speak_task and not self._speak_task.done():
                                        pass
                                    else:
                                        self._speak_task = asyncio.create_task(nudge_speak(), name=f"idle_nudge_{self.call_id}")
                                        self._speak_task.add_done_callback(self._task_done)

                                    continue  # no evaluar _collect_ready en este tick

                                # 2) Ya nudged -> si pasan X segundos sin actividad, cuelga
                                if self._idle_nudged and self._idle_nudge_end_ts:
                                    if (now - self._idle_nudge_end_ts) >= IDLE_HANGUP_AFTER_S:
                                        self._log_state("IDLE_HANGUP", idle_s=int(now - self._idle_nudge_end_ts))
                                        asyncio.create_task(self.stop(hangup_main=True))
                                        return

                        # --- fallback: no llegó final de Deepgram pero hay parcial y VAD local dice silencio ---
                        if (not self.user_buf.strip()) and self._partial_ready_by_local_vad():

                            #---bloque para evitar forzar duplicados, que en los interims suelen llegar lo mismo varias veces.
                            candidate = self._build_forced_text().strip()

                            if self._should_drop_committed_text(candidate, self._speech_epoch):
                                self._dg_final_parts.clear()
                                self._dg_partial = ""
                                self._dg_last_text = ""
                                self._dg_last_text_ts = 0.0
                                log.info("🧯 [%s] DROP forced_partial after commit epoch=%s candidate=%s", self.call_id, self._speech_epoch, candidate)
                                continue

                            if (self._forced_partial_text
                                and self._speech_epoch == self._forced_partial_epoch
                                and candidate
                                and self._is_dup_of_forced(candidate)):

                                # limpiar el candidato duplicado y NO emitir otro UTT_FINAL
                                self._dg_final_parts.clear()
                                self._dg_partial = ""
                                self._dg_last_text = ""
                                self._dg_last_text_ts = 0.0
                                log.info("🧯 [%s] SKIP forced_partial duplicate candidate='%s'", self.call_id, candidate)
                                continue
                            #---

                            forced = self._dg_flush_text()
                            if forced:
                                now = time.monotonic()
                                self._forced_partial_text = forced
                                self._forced_partial_epoch = self._speech_epoch
                                self._forced_partial_until = now + (FORCED_PARTIAL_SUPPRESS_MS / 1000.0)

                                log.info("🧩 [%s] FORCED_PARTIAL -> %s", self.call_id, forced)
                                self._publish_debug_event(
                                    "forced_partial",
                                    {"reason": "forced_partial", "text": forced},
                                    store=True,
                                )
                                self._emit(Event(EvType.UTT_FINAL, text=forced, payload={"reason": "forced_partial"}))
                                continue


                        if self._collect_ready():
                            if self._speak_task and not self._speak_task.done():
                                continue
                            text_for_turn = self.user_buf.strip()
                            self.user_buf = ""  # IMPORTANT: lo consumimos al entrar a THINK
                            self._inflight_text = text_for_turn
                            
                            self._set_phase(Phase.THINK)
                            self._active_turn_id = self._next_turn_id()
                            self._active_epoch = self._speech_epoch

                            self._turn_ctx = {
                                "call_id": self.call_id,
                                "turn_id": self._active_turn_id,
                                "epoch": self._active_epoch,
                                "user_text_len": len(text_for_turn),
                            }


                            # arranca think
                            if self._think_task and not self._think_task.done():
                                self._think_task.cancel()

                            self._think_task = asyncio.create_task(
                                self._start_think(
                                    self._active_turn_id,
                                    self._active_epoch,
                                    text=text_for_turn,
                                    is_first=False,
                                    trigger_kind="user_turn",
                                ),
                                name=f"think_{self.call_id}_{self._active_turn_id}"
                            )
                            continue

                        if (
                            self._var_temp_ready_for_auto_turn()
                            and not self.user_buf.strip()
                            and not self._tts_is_active()
                            and not self._is_user_speaking()
                            and not (self._think_task and not self._think_task.done())
                        ):
                            self._set_phase(Phase.THINK)
                            self._active_turn_id = self._next_turn_id()
                            self._active_epoch = self._speech_epoch
                            self._turn_ctx = {
                                "call_id": self.call_id,
                                "turn_id": self._active_turn_id,
                                "epoch": self._active_epoch,
                                "user_text_len": 0,
                            }
                            if self._think_task and not self._think_task.done():
                                self._think_task.cancel()
                            self._think_task = asyncio.create_task(
                                self._start_think(
                                    self._active_turn_id,
                                    self._active_epoch,
                                    text=None,
                                    is_first=False,
                                    trigger_kind="var_temp_turn",
                                ),
                                name=f"think_var_temp_{self.call_id}_{self._active_turn_id}",
                            )
                            continue


                    # --- THINK_DONE ---
                    if ev.type == EvType.THINK_DONE and isinstance(ev.payload, dict):
                        turn_id = ev.payload.get("turn_id")
                        epoch = ev.payload.get("epoch")

                        if turn_id != self._active_turn_id or epoch != self._active_epoch:
                            continue

                        if self.phase != Phase.THINK:
                            continue

                        if ev.payload.get("error"):
                            log.warning("[%s] THINK_DONE error=%s", self.call_id, ev.payload["error"])
                            self._restore_inflight()
                            self._set_phase(Phase.COLLECT)
                            continue

                        preview = ev.payload.get("preview")
                        if preview is None:
                            log.warning("[%s] THINK_DONE sin preview", self.call_id)
                            self._restore_inflight()
                            self._set_phase(Phase.COLLECT)
                            continue

                        answer = (ev.payload.get("answer") or "").strip()
                        mode = (ev.payload.get("mode") or "final").strip()
                        procedure_key = (ev.payload.get("procedure_key") or "none").strip()
                        trigger_kind = (ev.payload.get("trigger_kind") or "user_turn").strip()

                        self._log_state(
                            "THINK_DONE",
                            think_ms=ev.payload.get("think_ms", 0),
                            answer_len=len(answer),
                            mode=mode,
                            procedure_key=procedure_key,
                        )

                        ms = int(ev.payload.get("think_ms") or 0)
                        if ms > 0:
                            if self._turn_ctx is not None:
                                self.lat_llm_ms.append(ms)
                                self._turn_ctx["llm_ms"] = ms
                            self.think_ms_sum += ms
                            self.think_ms_count += 1
                            self.think_ms_max = max(self.think_ms_max, ms)
                            self.think_ms_min = min(self.think_ms_min, ms)

                        self._turn_vad_end_ts = float(ev.payload.get("vad_end_ts") or 0.0)
                        if self._turn_ctx is not None:
                            self._turn_ctx["vad_end_ts"] = self._turn_vad_end_ts

                        self._set_phase(Phase.SPEAK)

                        async def _post_turn_actions():
                            self._set_phase(Phase.COLLECT)
                            self._reset_idle()
                            if self._hangup_requested:
                                asyncio.create_task(self.stop(hangup_main=True))
                                return
                            if self._transfer_target:
                                target = self._transfer_target
                                self._transfer_target = None
                                await self._handoff_transfer(target)
                                return

                        async def speak_and_commit():
                            turn_metrics = {
                                "played_ms": 0,
                                "finished_normally": False,
                                "commit_ok": False,
                            }
                            state_committed = False

                            def _flush_turn_metrics():
                                if self._turn_ctx is not None:
                                    self._turn_ctx.update(turn_metrics)
                                    self.turn_rows.append(self._turn_ctx)
                                    self._turn_ctx = None

                            try:
                                if mode in {"final", "hangup"}:
                                    finished, played_ms, _, _ = await self._start_speak(answer)
                                    commit_ok = finished or (played_ms >= TURN_COMMIT_AFTER_MS)
                                    turn_metrics.update({
                                        "played_ms": played_ms,
                                        "finished_normally": bool(finished),
                                        "commit_ok": bool(commit_ok),
                                    })

                                    if commit_ok:
                                        outcome = await self.agent.finalize_turn_preview(preview)
                                        if trigger_kind == "user_turn" and self._inflight_text:
                                            self._mark_committed_input(self._active_epoch, self._inflight_text)
                                        self.agent.commit(outcome.new_state)
                                        await self._apply_tool_effects(outcome.effects)
                                        if trigger_kind == "user_turn":
                                            self._clear_pending_user_text(self._active_epoch)
                                        state_committed = True
                                        self._log_state("COMMIT", turn=turn_id, played_ms=played_ms, mode=mode)
                                    else:
                                        cancel_preview_tasks(preview)
                                        if trigger_kind == "var_temp_turn" and self.agent:
                                            interrupted_state = self._clone_agent_state()
                                            meta = dict(interrupted_state.get("var_temp_meta") or {})
                                            if meta:
                                                meta["interrupted_by_user"] = True
                                                control_note = dict(meta.get("control_note") or {})
                                                if control_note:
                                                    control_note["s_followup"] = False
                                                    meta["control_note"] = control_note
                                                meta["ready_for_auto_turn"] = False
                                                interrupted_state["var_temp_meta"] = meta
                                                self.agent.commit(interrupted_state)
                                        self._restore_inflight()
                                        self._log_state("ROLLBACK", turn=turn_id, played_ms=played_ms)

                                    _flush_turn_metrics()
                                    await _post_turn_actions()
                                    return

                                connector_finished, connector_played_ms, _, _ = await self._start_speak(answer)
                                connector_commit_ok = connector_finished or (connector_played_ms >= TURN_COMMIT_AFTER_MS)
                                turn_metrics.update({
                                    "played_ms": connector_played_ms,
                                    "finished_normally": bool(connector_finished),
                                    "commit_ok": False,
                                })
                                if not connector_commit_ok:
                                    cancel_preview_tasks(preview)
                                    self._restore_inflight()
                                    self._log_state("ROLLBACK", turn=turn_id, played_ms=connector_played_ms)
                                    _flush_turn_metrics()
                                    await _post_turn_actions()
                                    return

                                outcome = await self.agent.finalize_turn_preview(preview)
                                if trigger_kind == "user_turn" and self._inflight_text:
                                    self._mark_committed_input(self._active_epoch, self._inflight_text)
                                self.agent.commit(outcome.new_state)
                                await self._apply_tool_effects(outcome.effects)
                                if trigger_kind == "user_turn":
                                    self._clear_pending_user_text(self._active_epoch)
                                state_committed = True
                                turn_metrics["commit_ok"] = True

                                background_job = outcome.effects.get("background_job")
                                background_task = outcome.effects.get("background_task")
                                background_write_gate = outcome.effects.get("background_write_gate")
                                if background_write_gate is not None and not background_write_gate.is_set():
                                    background_write_gate.set()

                                if background_task:
                                    if background_task.done():
                                        await self._commit_background_job_result(background_task, background_job)
                                    else:
                                        self._attach_background_job(background_task, background_job, background_write_gate)

                                self._log_state(
                                    "COMMIT",
                                    turn=turn_id,
                                    played_ms=connector_played_ms,
                                    mode=mode,
                                    procedure_key=procedure_key,
                                )

                                _flush_turn_metrics()
                                await _post_turn_actions()
                            except asyncio.CancelledError:
                                if not state_committed:
                                    cancel_preview_tasks(preview)
                                    self._restore_inflight()
                                _flush_turn_metrics()
                                raise

                        if self._speak_task and not self._speak_task.done():
                            self._speak_task.cancel()
                        self._speak_task = asyncio.create_task(speak_and_commit(), name=f"speak_{self.call_id}_{turn_id}")
                        self._speak_task.add_done_callback(self._task_done)


                finally:
                    self.ev_q.task_done()

        finally:
            tick_task.cancel()
            if self._think_task and not self._think_task.done():
                self._think_task.cancel()
            if self._speak_task and not self._speak_task.done():
                self._speak_task.cancel()




# ---------------- APP ----------------
class AriApp:
    def __init__(self):
        # sesiones por canal principal
        self.sessions: dict[str, CallSession] = {}

    async def run(self):
        if not ARI_PASSWORD:
            raise RuntimeError("ARI_PASSWORD vacío")
        if not DEEPGRAM_API_KEY:
            raise RuntimeError("DEEPGRAM_API_KEY vacío")

        auth = BasicAuth(ARI_USER, ARI_PASSWORD)
        async with aiohttp.ClientSession(auth=auth) as http:
            ari = AriClient(http)

            async with http.ws_connect(ARI_WS_URL) as ws:
                log.info(" ARI WS conectado: %s", ARI_WS_URL)

                async for msg in ws:
                    if msg.type != WSMsgType.TEXT:
                        continue

                    ev = json.loads(msg.data)
                    t = ev.get("type")

                    if t == "StasisStart":
                        chan = ev.get("channel") or {}

                        log.info("📥 StasisStart id=%s args=%s name=%s", chan.get("id"), ev.get("args"), chan.get("name"))
                        chan_id = chan.get("id")
                        args = ev.get("args") or []

                        if args and args[0] == "main":
                            caller = ((chan.get("caller") or {}).get("number")) or "unknown" # no va
                            called = ((chan.get("dialplan") or {}).get("exten")) or "unknown"


                            sess = CallSession(ari=ari, chan_id=chan_id, caller=caller, called=called)
                            self.sessions[chan_id] = sess
                            asyncio.create_task(sess.start())
                            continue

                        """ if args and args[0] == "bg":
                            # args = ["bg", "<call_id>"]
                            call_id = args[1] if len(args) > 1 else None
                            bg_chan_id = chan.get("id")

                            if call_id and bg_chan_id:
                                for sess in self.sessions.values():
                                    if sess.call_id == call_id:
                                        sess.bg_chan_id = bg_chan_id

                                        log.info("⌨️ [%s] BG channel ready: %s -> add to %s",
                                                 sess.call_id, bg_chan_id, sess.mix_bridge_id)
                                        try:
                                            await sess.ari.add_to_bridge(sess.mix_bridge_id, [bg_chan_id])
                                        except Exception:
                                            log.exception("Error añadiendo BG al bridge")
                                        break
                            continue """


                        for sess in self.sessions.values():
                            if chan_id in sess.pending_aux:
                                sess.pending_aux.remove(chan_id)
                                log.info("🔗 [%s] auxiliar listo: %s (pendientes: %s)", sess.call_id, chan_id, sess.pending_aux)

                                if not sess.pending_aux and not sess.bridge_done:
                                    sess.bridge_done = True
                                    log.info("🧩 [%s] añadiendo canales al bridge", sess.call_id)
                                    await sess.ari.add_to_bridge(sess.bridge_id, [sess.snoop_id, sess.ext_id])

                        for sess in self.sessions.values():
                            if chan_id in sess.pending_mix_aux:
                                sess.pending_mix_aux.remove(chan_id)
                                log.info("🔊 [%s] auxiliar TTS listo: %s (pendientes mix: %s)", sess.call_id, chan_id, sess.pending_mix_aux)
                                try:
                                    await sess.ari.add_to_bridge(sess.mix_bridge_id, [chan_id])
                                except Exception:
                                    log.exception("[%s] error añadiendo TTS externalMedia al mix bridge", sess.call_id)
                                    sess.tts_backend = "sound_file"
                                    sess.tts_ext_id = ""
                                finally:
                                    sess.tts_ready_evt.set()

                    elif t == "PlaybackFinished":
                        pb = ev.get("playback") or {}
                        pb_id = pb.get("id")
                        if pb_id:
                            for sess in self.sessions.values():
                                sess.notify_playback_finished(pb_id)

                    elif t == "StasisEnd":
                        chan = ev.get("channel") or {}
                        chan_id = chan.get("id")
                        if not chan_id:
                            continue
                        sess = self.sessions.pop(chan_id, None)
                        if sess:
                            asyncio.create_task(sess.stop(hangup_main=False))

                    elif t == "ChannelDestroyed":
                        chan = ev.get("channel") or {}
                        chan_id = chan.get("id")
                        if not chan_id:
                            continue
                        sess = self.sessions.pop(chan_id, None)
                        if sess:
                            asyncio.create_task(sess.stop(hangup_main=False))


async def main():
    debug_server: DebugServerHandle | None = None

    #os.environ.setdefault("PHOENIX_COLLECTOR_ENDPOINT", "http://localhost:6006")

    """ tracer_provider = register(
        project_name="elias-rt",
        auto_instrument=True,
    ) """

    if DEBUG_UI_ENABLED:
        try:
            debug_server = await start_debug_server(DEBUG_UI_HOST, DEBUG_UI_PORT)
        except Exception:
            log.exception("No se pudo arrancar el panel web de debug")

    app = AriApp()
    try:
        await app.run()
    finally:
        if debug_server is not None:
            await debug_server.stop()


if __name__ == "__main__":
    asyncio.run(main())
