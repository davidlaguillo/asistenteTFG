from __future__ import annotations

import asyncio
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, set):
        return [_jsonable(item) for item in sorted(value, key=str)]
    return str(value)


@dataclass
class DebugEvent:
    seq: int
    ts_iso: str
    call_id: str
    stream: str
    kind: str
    phase: str | None = None
    agent_state: str | None = None
    turn_id: int | None = None
    epoch: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts_iso": self.ts_iso,
            "call_id": self.call_id,
            "stream": self.stream,
            "kind": self.kind,
            "phase": self.phase,
            "agent_state": self.agent_state,
            "turn_id": self.turn_id,
            "epoch": self.epoch,
            "payload": _jsonable(self.payload),
        }


@dataclass
class CallDebugSnapshot:
    call_id: str
    status: str = "active"
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    ended_at: str | None = None
    chan_id: str | None = None
    from_number: str | None = None
    to_number: str | None = None
    phase: str | None = None
    agent_state: str | None = None
    turn_id: int | None = None
    epoch: int | None = None
    vad: int | None = None
    dg: int | None = None
    rms: int | None = None
    audio: str | None = None
    last_event_kind: str | None = None
    last_summary_kind: str | None = None
    last_user_text: str | None = None
    last_agent_text: str | None = None
    last_tool: str | None = None
    last_error: str | None = None
    ended_monotonic: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "ended_at": self.ended_at,
            "chan_id": self.chan_id,
            "from_number": self.from_number,
            "to_number": self.to_number,
            "phase": self.phase,
            "agent_state": self.agent_state,
            "turn_id": self.turn_id,
            "epoch": self.epoch,
            "vad": self.vad,
            "dg": self.dg,
            "rms": self.rms,
            "audio": self.audio,
            "last_event_kind": self.last_event_kind,
            "last_summary_kind": self.last_summary_kind,
            "last_user_text": self.last_user_text,
            "last_agent_text": self.last_agent_text,
            "last_tool": self.last_tool,
            "last_error": self.last_error,
        }


@dataclass
class DebugConnection:
    queue: asyncio.Queue
    call_id: str | None = None


def build_summary_event(
    seq: int,
    call_id: str,
    event_type: str,
    fields: dict[str, Any] | None = None,
    *,
    ts_iso: str | None = None,
) -> DebugEvent:
    payload = _jsonable(fields or {})
    return DebugEvent(
        seq=seq,
        ts_iso=ts_iso or _utc_now_iso(),
        call_id=str(call_id),
        stream="summary",
        kind=str(event_type or "UNKNOWN").strip().lower(),
        phase=None,
        agent_state=payload.get("state"),
        turn_id=payload.get("turn_id"),
        epoch=payload.get("epoch"),
        payload=payload,
    )


def build_runtime_event(
    seq: int,
    call_id: str,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    ts_iso: str | None = None,
    phase: str | None = None,
    agent_state: str | None = None,
    turn_id: int | None = None,
    epoch: int | None = None,
) -> DebugEvent:
    return DebugEvent(
        seq=seq,
        ts_iso=ts_iso or _utc_now_iso(),
        call_id=str(call_id),
        stream="runtime",
        kind=str(kind or "runtime").strip().lower(),
        phase=phase,
        agent_state=agent_state,
        turn_id=turn_id,
        epoch=epoch,
        payload=_jsonable(payload or {}),
    )


class DebugHub:
    def __init__(self):
        self._lock = threading.RLock()
        self._calls: dict[str, CallDebugSnapshot] = {}
        self._events: dict[str, deque[dict[str, Any]]] = {}
        self._connections: list[DebugConnection] = []
        self._seq = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._enabled = os.getenv("DEBUG_UI_ENABLED", "0") == "1"
        self._buffer_events = max(1, int(os.getenv("DEBUG_UI_BUFFER_EVENTS", "250")))
        self._end_ttl_s = max(0.1, float(os.getenv("DEBUG_UI_END_TTL_S", "30")))

    def configure(
        self,
        *,
        enabled: bool | None = None,
        buffer_events: int | None = None,
        end_ttl_s: float | None = None,
    ) -> None:
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            if buffer_events is not None:
                self._buffer_events = max(1, int(buffer_events))
                for call_id, items in list(self._events.items()):
                    self._events[call_id] = deque(items, maxlen=self._buffer_events)
            if end_ttl_s is not None:
                self._end_ttl_s = max(0.1, float(end_ttl_s))

    def reset(self) -> None:
        with self._lock:
            self._calls.clear()
            self._events.clear()
            self._connections.clear()
            self._seq = 0
            self._loop = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop

    def connect(self, call_id: str | None = None) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._lock:
            self._connections.append(DebugConnection(queue=queue, call_id=call_id))
        return queue

    def disconnect(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._connections = [conn for conn in self._connections if conn.queue is not queue]

    def list_calls(self) -> list[dict[str, Any]]:
        self.cleanup_expired_calls()
        with self._lock:
            calls = [snapshot.as_dict() for snapshot in self._calls.values()]
        return sorted(
            calls,
            key=lambda item: (
                0 if item.get("status") == "active" else 1,
                -(datetime.fromisoformat(item.get("updated_at") or _utc_now_iso()).timestamp()),
            ),
        )

    def get_call(self, call_id: str) -> dict[str, Any] | None:
        self.cleanup_expired_calls()
        with self._lock:
            snapshot = self._calls.get(call_id)
            if snapshot is None:
                return None
            events = list(self._events.get(call_id, ()))
            return {"call": snapshot.as_dict(), "events": events}

    def register_call(self, call_id: str, **fields: Any) -> None:
        if not self._enabled or not call_id:
            return
        status = fields.pop("status", "active")
        snapshot = self._upsert_call(call_id, status=status, **fields)
        self._broadcast({"type": "snapshot", "call": snapshot.as_dict()}, call_id=call_id)

    def update_call_snapshot(self, call_id: str, **fields: Any) -> None:
        if not self._enabled or not call_id:
            return
        snapshot = self._upsert_call(call_id, **fields)
        self._broadcast({"type": "snapshot", "call": snapshot.as_dict()}, call_id=call_id)

    def end_call(self, call_id: str, **fields: Any) -> None:
        if not self._enabled or not call_id:
            return
        snapshot = self._upsert_call(call_id, status="ended", **fields)
        snapshot.ended_at = snapshot.ended_at or _utc_now_iso()
        snapshot.ended_monotonic = snapshot.ended_monotonic or time.monotonic()
        self._broadcast({"type": "snapshot", "call": snapshot.as_dict()}, call_id=call_id)

    def publish_summary_event(
        self,
        event_type: str,
        call_id: str | None,
        fields: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        call = str(call_id or "").strip()
        if not self._enabled or not call or call == "unknown":
            return None
        event = self._next_summary_event(call, event_type, fields or {})
        self._store_event(call, event.as_dict())
        self._apply_summary_to_snapshot(call, event_type, fields or {})
        self._broadcast({"type": "event", "event": event.as_dict()}, call_id=call)
        return event.as_dict()

    def publish_runtime_event(
        self,
        call_id: str | None,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        phase: str | None = None,
        agent_state: str | None = None,
        turn_id: int | None = None,
        epoch: int | None = None,
        store: bool = True,
    ) -> dict[str, Any] | None:
        call = str(call_id or "").strip()
        if not self._enabled or not call:
            return None
        event = self._next_runtime_event(
            call,
            kind,
            payload or {},
            phase=phase,
            agent_state=agent_state,
            turn_id=turn_id,
            epoch=epoch,
        )
        event_dict = event.as_dict()
        if store:
            self._store_event(call, event_dict)
        self._broadcast({"type": "event", "event": event_dict}, call_id=call)
        return event_dict

    def cleanup_expired_calls(self) -> list[str]:
        purged: list[str] = []
        now = time.monotonic()
        with self._lock:
            for call_id, snapshot in list(self._calls.items()):
                if snapshot.status != "ended" or snapshot.ended_monotonic is None:
                    continue
                if (now - snapshot.ended_monotonic) < self._end_ttl_s:
                    continue
                self._calls.pop(call_id, None)
                self._events.pop(call_id, None)
                purged.append(call_id)
        for call_id in purged:
            self._broadcast({"type": "purge", "call_id": call_id}, call_id=call_id)
        return purged

    def _next_summary_event(
        self,
        call_id: str,
        event_type: str,
        fields: dict[str, Any],
    ) -> DebugEvent:
        with self._lock:
            self._seq += 1
            seq = self._seq
        return build_summary_event(seq, call_id, event_type, fields)

    def _next_runtime_event(
        self,
        call_id: str,
        kind: str,
        payload: dict[str, Any],
        *,
        phase: str | None = None,
        agent_state: str | None = None,
        turn_id: int | None = None,
        epoch: int | None = None,
    ) -> DebugEvent:
        with self._lock:
            self._seq += 1
            seq = self._seq
        return build_runtime_event(
            seq,
            call_id,
            kind,
            payload,
            phase=phase,
            agent_state=agent_state,
            turn_id=turn_id,
            epoch=epoch,
        )

    def _store_event(self, call_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            if call_id not in self._events:
                self._events[call_id] = deque(maxlen=self._buffer_events)
            self._events[call_id].append(event)

    def _upsert_call(self, call_id: str, **fields: Any) -> CallDebugSnapshot:
        now_iso = _utc_now_iso()
        with self._lock:
            snapshot = self._calls.get(call_id)
            if snapshot is None:
                snapshot = CallDebugSnapshot(call_id=call_id)
                self._calls[call_id] = snapshot
            for key, value in fields.items():
                if value is None or not hasattr(snapshot, key):
                    continue
                setattr(snapshot, key, _jsonable(value))
            snapshot.updated_at = now_iso
            if snapshot.status == "ended":
                snapshot.ended_at = snapshot.ended_at or now_iso
                snapshot.ended_monotonic = snapshot.ended_monotonic or time.monotonic()
            elif fields.get("status") == "active":
                snapshot.ended_at = None
                snapshot.ended_monotonic = None
            return snapshot

    def _apply_summary_to_snapshot(
        self,
        call_id: str,
        event_type: str,
        fields: dict[str, Any],
    ) -> None:
        kind = str(event_type or "").upper()
        updates: dict[str, Any] = {"last_summary_kind": kind.lower()}
        if kind == "CALL_START":
            updates.update(
                {
                    "status": "active",
                    "from_number": fields.get("from_number"),
                    "to_number": fields.get("to_number"),
                }
            )
        elif kind == "CALL_END":
            updates["status"] = "ended"
        elif kind == "USER":
            updates["agent_state"] = fields.get("state")
            updates["last_user_text"] = fields.get("text")
        elif kind in {"TURN", "FINAL"}:
            updates["agent_state"] = fields.get("state")
            updates["last_agent_text"] = fields.get("text")
        elif kind == "TOOL_REQUEST":
            updates["agent_state"] = fields.get("state")
            updates["last_tool"] = fields.get("tool")
        elif kind == "TOOL_RESULT":
            updates["last_tool"] = fields.get("tool")
        elif kind == "ERROR":
            updates["last_error"] = fields.get("detail") or fields.get("stage")
        snapshot = self._upsert_call(call_id, **updates)
        self._broadcast({"type": "snapshot", "call": snapshot.as_dict()}, call_id=call_id)

    def _broadcast(self, message: dict[str, Any], *, call_id: str | None = None) -> None:
        with self._lock:
            loop = self._loop
            connections = [
                conn.queue
                for conn in self._connections
                if conn.call_id is None or conn.call_id == call_id
            ]
        if not connections:
            return
        if loop and loop.is_running():
            for queue in connections:
                loop.call_soon_threadsafe(self._queue_message, queue, message)
            return
        for queue in connections:
            self._queue_message(queue, message)

    @staticmethod
    def _queue_message(queue: asyncio.Queue, message: dict[str, Any]) -> None:
        while queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        try:
            queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


_HUB = DebugHub()


def get_debug_hub() -> DebugHub:
    return _HUB


def configure_debug_hub(
    *,
    enabled: bool | None = None,
    buffer_events: int | None = None,
    end_ttl_s: float | None = None,
) -> None:
    _HUB.configure(enabled=enabled, buffer_events=buffer_events, end_ttl_s=end_ttl_s)


def register_call(call_id: str, **fields: Any) -> None:
    _HUB.register_call(call_id, **fields)


def update_call_snapshot(call_id: str, **fields: Any) -> None:
    _HUB.update_call_snapshot(call_id, **fields)


def end_call(call_id: str, **fields: Any) -> None:
    _HUB.end_call(call_id, **fields)


def publish_summary_event(
    event_type: str,
    call_id: str | None,
    fields: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _HUB.publish_summary_event(event_type, call_id, fields)


def publish_runtime_event(
    call_id: str | None,
    kind: str,
    payload: dict[str, Any] | None = None,
    *,
    phase: str | None = None,
    agent_state: str | None = None,
    turn_id: int | None = None,
    epoch: int | None = None,
    store: bool = True,
) -> dict[str, Any] | None:
    return _HUB.publish_runtime_event(
        call_id,
        kind,
        payload,
        phase=phase,
        agent_state=agent_state,
        turn_id=turn_id,
        epoch=epoch,
        store=store,
    )
