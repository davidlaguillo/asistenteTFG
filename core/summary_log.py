from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Mapping


SUMMARY_LOGGER_NAME = "DeepgramARI-SUMMARY"
TEXT_MAX_LEN = 220
ARG_VALUE_MAX_LEN = 160
NOTE_MAX_LEN = 220

PHONE_FIELDS = {
    "organization_number",
    "organization_phone",
    "to_number",
    "from_number",
    "client_phone",
    "caller_phone",
    "caller_number",
    "commoner_phone",
}


def configure_summary_logging(log_dir: str | Path) -> logging.Logger:
    logger = logging.getLogger(SUMMARY_LOGGER_NAME)
    if getattr(logger, "_lucia_summary_configured", False):
        return logger

    handler = logging.FileHandler(Path(log_dir) / "call_summary.log", encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))

    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger._lucia_summary_configured = True  # type: ignore[attr-defined]
    return logger


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _truncate(text: str, max_len: int) -> str:
    compact = _collapse_ws(text)
    if len(compact) <= max_len:
        return compact
    if max_len <= 1:
        return compact[:max_len]
    return compact[: max_len - 1].rstrip() + "…"


def normalize_phone_arg(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("+34"):
        return text[3:]
    if text.startswith("0034"):
        return text[4:]
    if text.startswith("00"):
        return text[2:]
    if text.startswith("+"):
        return text[1:]
    return text


def normalize_phone_fields(values: Mapping[str, Any] | None) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in dict(values or {}).items():
        if key in PHONE_FIELDS:
            normalized[key] = normalize_phone_arg(value)
        else:
            normalized[key] = value
    return normalized


def _compact_scalar(value: Any, max_len: int) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return _truncate(value, max_len)
    if isinstance(value, (bool, int, float)):
        return value
    return _truncate(str(value), max_len)


def compact_mapping(values: Mapping[str, Any] | None, value_max_len: int = ARG_VALUE_MAX_LEN) -> dict[str, Any]:
    compacted: dict[str, Any] = {}
    for key, value in normalize_phone_fields(values).items():
        if isinstance(value, Mapping):
            compacted[key] = _truncate(json.dumps(value, ensure_ascii=False, default=str), value_max_len)
        elif isinstance(value, (list, tuple, set)):
            compacted[key] = _truncate(json.dumps(list(value), ensure_ascii=False, default=str), value_max_len)
        else:
            compacted[key] = _compact_scalar(value, value_max_len)
    return compacted


def _format_value(key: str, value: Any) -> str:
    if isinstance(value, Mapping):
        payload = compact_mapping(value) if key == "args" else {
            str(k): _compact_scalar(v, NOTE_MAX_LEN) for k, v in value.items()
        }
        return json.dumps(payload, ensure_ascii=False, default=str)
    if isinstance(value, (list, tuple, set)):
        payload = [_compact_scalar(item, NOTE_MAX_LEN) for item in value]
        return json.dumps(payload, ensure_ascii=False, default=str)
    if isinstance(value, str):
        max_len = TEXT_MAX_LEN if key in {"text", "user_text", "final_text", "summary", "detail", "facts"} else NOTE_MAX_LEN
        return json.dumps(_truncate(value, max_len), ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, default=str)


def emit_summary(event_type: str, call_id: str | None = None, **fields: Any) -> None:
    logger = logging.getLogger(SUMMARY_LOGGER_NAME)
    parts = [f"[SUMMARY][{(event_type or 'UNKNOWN').upper()}]", f"call_id={_format_value('call_id', call_id or 'unknown')}"]
    for key, value in fields.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        parts.append(f"{key}={_format_value(key, value)}")
    logger.info(" ".join(parts))
    try:
        from debug_panel import publish_summary_event

        publish_summary_event(event_type, call_id, fields)
    except Exception:
        logging.getLogger(__name__).debug("No se pudo publicar el evento summary al panel debug", exc_info=True)


def summarize_tool_observation(obs: Any) -> tuple[str, list[str], str]:
    if isinstance(obs, Mapping):
        keys = sorted(str(k) for k in obs.keys())
        status = "ok"
        code = obs.get("code")
        debug = obs.get("_debug") if isinstance(obs.get("_debug"), Mapping) else {}
        debug_status = debug.get("status") if isinstance(debug, Mapping) else None
        if obs.get("success") is False or obs.get("ok") is False or obs.get("error"):
            status = "failed"
        elif code is not None:
            try:
                if int(str(code)) >= 400:
                    status = "failed"
            except Exception:
                pass
        elif debug_status is not None:
            try:
                if int(str(debug_status)) >= 400:
                    status = "failed"
            except Exception:
                pass

        summary_parts: list[str] = []
        message = obs.get("message") or obs.get("fallback_text")
        if isinstance(message, str) and message.strip():
            summary_parts.append(message)
        if isinstance(obs.get("organization_name"), str) and obs.get("organization_name").strip():
            summary_parts.append(f"organization={obs['organization_name']}")
        if isinstance(obs.get("tickets"), list):
            summary_parts.append(f"tickets={len(obs['tickets'])}")
        if isinstance(obs.get("commoner_addresses"), list):
            summary_parts.append(f"addresses={len(obs['commoner_addresses'])}")
        if obs.get("existe") is not None:
            summary_parts.append(f"existe={obs.get('existe')}")
        if isinstance(obs.get("nombre"), str) and obs.get("nombre").strip():
            summary_parts.append(f"nombre={obs['nombre']}")
        if isinstance(obs.get("state"), str) and obs.get("state").strip():
            summary_parts.append(f"state={obs['state']}")

        summary = _truncate("; ".join(summary_parts), NOTE_MAX_LEN) if summary_parts else ""
        return status, keys[:8], summary

    if isinstance(obs, list):
        return "ok", [type(obs).__name__], f"items={len(obs)}"

    if obs is None:
        return "ok", [], ""

    return "ok", [type(obs).__name__], _truncate(str(obs), NOTE_MAX_LEN)
