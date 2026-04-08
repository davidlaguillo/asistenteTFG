# core/run_turn.py
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from core.agent import (
    BACKGROUND_SLOT_WAIT_S,
    merge_nested_dict,
    merge_non_null,
)
from core.agent_model import BJobState, SmallDirective
from core.summary_log import emit_summary
from core.tools import check_hora

log = logging.getLogger("DeepgramARI-RT")


@dataclass
class TurnPreview:
    trigger_kind: str
    source_turn_id: int
    prev_s_state: str
    provisional_state: dict[str, Any]
    directive: SmallDirective
    first_text: str
    slot_task: asyncio.Task | None = None
    background_task: asyncio.Task | None = None
    background_write_gate: asyncio.Event | None = None
    background_job: dict[str, Any] | None = None


@dataclass
class TurnOutcome:
    new_state: dict[str, Any]
    effects: dict[str, Any]


def _clone_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        **state,
        "messages": list(state.get("messages", [])),
        "slots": dict(state.get("slots", {})),
        "external_context": dict(state.get("external_context", {})),
        "action_feedback": dict(state.get("action_feedback", {})),
        "var_temp_meta": dict(state.get("var_temp_meta", {})),
        "pending_b_job": dict(state.get("pending_b_job", {})) if isinstance(state.get("pending_b_job"), dict) else state.get("pending_b_job"),
    }


def _call_id_from_state(state: dict[str, Any]) -> str:
    return str(((state.get("external_context") or {}).get("call_id")) or "unknown")


async def _invoke_check_hora_bootstrap() -> dict[str, Any]:
    try:
        if hasattr(check_hora, "ainvoke"):
            result = await check_hora.ainvoke({})
        elif hasattr(check_hora, "invoke"):
            result = await asyncio.to_thread(check_hora.invoke, {})
        else:
            result = await asyncio.to_thread(check_hora)
    except TypeError:
        if hasattr(check_hora, "invoke"):
            result = await asyncio.to_thread(check_hora.invoke, None)
        else:
            result = await asyncio.to_thread(check_hora)

    return dict(result or {}) if isinstance(result, dict) else {}


def _build_check_hora_external_patch(obs: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {
        "caller_lookup": obs,
    }
    if obs.get("commoner_addresses") is not None:
        patch["commoner_addresses"] = obs.get("commoner_addresses") or []
    if obs.get("existe") is not None:
        patch["existe"] = obs.get("existe")
    return patch


async def _bootstrap_saludo_context(state: dict[str, Any]) -> None:
    external_context = dict(state.get("external_context") or {})
    if external_context.get("caller_lookup"):
        return

    log.info(
        "[TURN][BOOTSTRAP] invoking check_hora from=%s to=%s",
        external_context.get("from_number"),
        external_context.get("to_number"),
    )

    obs = await _invoke_check_hora_bootstrap()
    if not obs:
        log.warning("[TURN][BOOTSTRAP] check_hora devolvio vacio")
        emit_summary(
            "BOOTSTRAP",
            call_id=_call_id_from_state(state),
            tool="check_hora",
            status="empty",
        )
        return

    state["external_context"] = merge_nested_dict(
        external_context,
        _build_check_hora_external_patch(obs),
    )

    nombre = (obs.get("nombre") or "").strip() if isinstance(obs.get("nombre"), str) else ""
    if obs.get("existe") is True and nombre and not state.get("slots", {}).get("nombre"):
        slots = dict(state.get("slots") or {})
        slots["nombre"] = nombre
        state["slots"] = slots

    emit_summary(
        "BOOTSTRAP",
        call_id=_call_id_from_state(state),
        tool="check_hora",
        existe=obs.get("existe"),
        nombre=obs.get("nombre"),
        addresses=len(obs.get("commoner_addresses") or []),
    )


async def _maybe_prepare_slot_patch_for_background(slot_task: asyncio.Task | None) -> dict[str, Any]:
    if slot_task is None:
        return {}
    try:
        result = await asyncio.wait_for(asyncio.shield(slot_task), timeout=BACKGROUND_SLOT_WAIT_S)
    except asyncio.TimeoutError:
        return {}
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("slot extractor failed before launching B")
        return {}
    return dict(getattr(result, "slot_patch", {}) or {})


async def start_turn(
    small_agent,
    slot_agent,
    big_agent,
    state: dict[str, Any],
    user_text: str | None,
    is_first: bool,
    trigger_kind: str,
    source_turn_id: int,
) -> TurnPreview:
    working = _clone_state(state)
    working.setdefault("messages", [])
    working.setdefault("s_state", "saludo")
    working.setdefault("estado_actual", working.get("s_state", "saludo"))
    working.setdefault("slots", {})
    working.setdefault("external_context", {})
    working.setdefault("action_feedback", {})
    working.setdefault("saludo_ya_hecho", False)
    working.setdefault("var_temp_raw", "")
    working.setdefault("var_temp_meta", {})
    working.setdefault("pending_b_job", None)

    prev_s_state = working.get("s_state", "saludo")

    if is_first and prev_s_state == "saludo":
        await _bootstrap_saludo_context(working)

    clean_user_text = None if trigger_kind == "var_temp_turn" else (user_text or "").strip()
    if clean_user_text:
        working["messages"].append(HumanMessage(content=clean_user_text))

    slot_task = None
    if clean_user_text:
        slot_task = asyncio.create_task(
            slot_agent.extract(_clone_state(working), clean_user_text),
            name="slot_extractor_turn",
        )

    directive = await small_agent.decide(working, clean_user_text, is_first, trigger_kind)
    first_text = (directive.payload or "").strip()

    emit_summary(
        "TURN",
        call_id=_call_id_from_state(working),
        state=prev_s_state,
        action=directive.mode,
        text=first_text,
    )

    background_task = None
    background_write_gate = None
    background_job = None
    if directive.mode == "connector":
        slot_patch_for_b = await _maybe_prepare_slot_patch_for_background(slot_task)
        if slot_patch_for_b:
            working["slots"] = merge_non_null(working.get("slots", {}), slot_patch_for_b)

        job_state = BJobState(
            job_id=str(uuid.uuid4())[:8],
            source_turn_id=source_turn_id,
            procedure_key=directive.procedure_key,
            status="scheduled",
            started=False,
            finished=False,
            consumed=False,
        )
        background_job = job_state.model_dump()
        background_write_gate = asyncio.Event()
        b_state = _clone_state(working)
        b_state["procedure_key"] = directive.procedure_key
        b_state["b_job_id"] = job_state.job_id
        b_state["source_turn_id"] = source_turn_id
        b_state["write_gate"] = background_write_gate
        background_task = asyncio.create_task(
            big_agent.resolve(b_state),
            name=f"b_job_{job_state.job_id}",
        )

    return TurnPreview(
        trigger_kind=trigger_kind,
        source_turn_id=source_turn_id,
        prev_s_state=prev_s_state,
        provisional_state=working,
        directive=directive,
        first_text=first_text,
        slot_task=slot_task,
        background_task=background_task,
        background_write_gate=background_write_gate,
        background_job=background_job,
    )


async def _await_slot_patch(preview: TurnPreview) -> dict[str, Any]:
    if preview.slot_task is None:
        return {}
    try:
        result = await preview.slot_task
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("slot extractor failed")
        emit_summary(
            "ERROR",
            call_id=_call_id_from_state(preview.provisional_state),
            stage="slot_extractor",
            detail="slot extractor failed",
        )
        return {}
    return dict(getattr(result, "slot_patch", {}) or {})


async def finalize_turn(preview: TurnPreview) -> TurnOutcome:
    working = _clone_state(preview.provisional_state)
    slot_patch = await _await_slot_patch(preview)
    working["slots"] = merge_non_null(working.get("slots", {}), slot_patch)

    if preview.first_text:
        working["messages"].append(AIMessage(content=preview.first_text))
    working["respuesta"] = preview.first_text

    if preview.prev_s_state == "saludo":
        working["saludo_ya_hecho"] = True
        working["s_state"] = "conversacion"
    else:
        working["s_state"] = working.get("s_state", "conversacion")
    working["estado_actual"] = working["s_state"]

    effects: dict[str, Any] = {}
    if preview.directive.mode == "hangup":
        effects["hangup"] = True

    if preview.directive.mode == "connector":
        working["pending_b_job"] = preview.background_job
        effects["background_task"] = preview.background_task
        effects["background_write_gate"] = preview.background_write_gate
        effects["background_job"] = preview.background_job

    if preview.trigger_kind == "var_temp_turn":
        meta = dict(working.get("var_temp_meta") or {})
        job_id = meta.get("job_id")
        if job_id:
            working["last_consumed_var_temp_job_id"] = job_id
        meta["consumed"] = True
        control_note = dict(meta.get("control_note") or {})
        if control_note:
            control_note["s_followup"] = False
            meta["control_note"] = control_note
        meta["ready_for_auto_turn"] = False
        working["var_temp_meta"] = meta
        working["var_temp_raw"] = ""

    emit_summary(
        "FINAL",
        call_id=_call_id_from_state(working),
        state=working.get("s_state"),
        action=preview.directive.mode,
        text=preview.first_text,
    )

    return TurnOutcome(new_state=working, effects=effects)


def cancel_preview_tasks(preview: TurnPreview | None):
    if preview is None:
        return
    for task in (preview.slot_task, preview.background_task):
        if task and not task.done():
            task.cancel()
