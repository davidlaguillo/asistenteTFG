# core/agent.py
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from typing import Any, Callable

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentState,
    ModelRequest,
    before_model,
    dynamic_prompt,
    wrap_model_call,
    wrap_tool_call,
)
from langchain.tools.tool_node import ToolCallRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command

from core.agent_model import (
    BJobState,
    LuciaBState,
    SmallDirective,
    SlotPatch,
)
from core.state_manager import get_costar_prompt, get_procedure_prompt, get_state_prompt
from core.summary_log import emit_summary, normalize_phone_fields, summarize_tool_observation
from core.tools import (
    TOOLS,
    check_hora,
    check_traspaso,
    check_traspaso_emergencia,
    comprobar_comunidad,
    traspasar_llamada,
)

log = logging.getLogger("DeepgramARI-RT")

S_STATES = {"saludo", "conversacion"}
PROCEDURE_KEYS = {
    "ticket_create",
    "ticket_lookup",
    "org_info",
    "transfer_normal",
    "transfer_emergency",
}
HIST_MAX = 8

TOOLS_POR_PROCEDIMIENTO = {
    "ticket_create": [comprobar_comunidad],
    "ticket_lookup": [],
    "org_info": [],
    "transfer_normal": [check_traspaso, traspasar_llamada, comprobar_comunidad],
    "transfer_emergency": [check_traspaso_emergencia, traspasar_llamada, comprobar_comunidad],
}

MCP_TOOLS_POR_PROCEDIMIENTO = {
    "ticket_create": {
        "create_ticket",
        "get_classifications",
        "list_tickets",
        "get_ticket_detail",
        "list_recent_organization_tickets",
        "set_ticket_priority",
        "classify_ticket",
        "assign_ticket",
        "list_agents",
        "list_departments",
    },
    "ticket_lookup": {
        "list_tickets",
        "get_ticket_detail",
        "list_recent_organization_tickets",
    },
    "org_info": {"get_organization_data"},
    "transfer_normal": set(),
    "transfer_emergency": set(),
}

MCP_WRITE_TOOL_NAMES = {
    "create_ticket",
    "update_ticket_status",
    "set_ticket_priority",
    "classify_ticket",
    "assign_ticket",
}
TELEPHONY_WRITE_TOOL_NAMES = {"traspasar_llamada"}
WRITE_TOOL_NAMES = MCP_WRITE_TOOL_NAMES | TELEPHONY_WRITE_TOOL_NAMES
BACKGROUND_SLOT_WAIT_S = 0.18

GENERIC_CONNECTOR_FALLBACK = "Un momento por favor."
LEGACY_CONNECTOR_KEYS = {
    "check_ticket",
    "check_duplicate",
    "create_ticket",
    "check_org_info",
    "transfer_normal",
    "transfer_emergency",
    "resume_procedure",
    "generic_check",
}

MESES_ES = {
    1: "enero",
    2: "febrero",
    3: "marzo",
    4: "abril",
    5: "mayo",
    6: "junio",
    7: "julio",
    8: "agosto",
    9: "septiembre",
    10: "octubre",
    11: "noviembre",
    12: "diciembre",
}


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000.0

def _tool_name(t) -> str:
    return getattr(t, "name", None) or getattr(t, "__name__", None) or str(t)

def allowed_tool_names_for_procedure(procedure_key: str) -> set[str]:
    return (
        {_tool_name(t) for t in TOOLS_POR_PROCEDIMIENTO.get(procedure_key, [])}
        | MCP_TOOLS_POR_PROCEDIMIENTO.get(procedure_key, set())
    )


def _call_id_from_agent_state(state: dict[str, Any]) -> str:
    return str(((state.get("external_context") or {}).get("call_id")) or "unknown")


def _normalize_phone_value(field_name: str, value: Any) -> str:
    normalized = normalize_phone_fields({field_name: value})
    return str(normalized.get(field_name) or "").strip()


def _normalize_name_key(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if not text:
        return ""
    text = "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _caller_name_matches_commoner(state: dict[str, Any], tool_args: dict[str, Any]) -> bool:
    external_context = state.get("external_context") or {}
    caller_lookup = external_context.get("caller_lookup") or {}
    caller_name = _normalize_name_key(caller_lookup.get("nombre"))
    requested_name = _normalize_name_key(
        tool_args.get("commoner_name") or (state.get("slots") or {}).get("nombre")
    )
    if not caller_name or not requested_name:
        return True
    return caller_name == requested_name or caller_name.startswith(requested_name) or requested_name.startswith(caller_name)


def _known_caller_phone(state: dict[str, Any]) -> str:
    external_context = state.get("external_context") or {}
    candidates = [
        external_context.get("commoner_phone"),
        external_context.get("caller_phone"),
        external_context.get("from_number"),
        ((external_context.get("ticket_reference") or {}).get("commoner_phone")),
    ]
    for value in candidates:
        phone = _normalize_phone_value("commoner_phone", value)
        if phone:
            return phone
    return ""


def _known_organization_number(state: dict[str, Any]) -> str:
    external_context = state.get("external_context") or {}
    candidates = [
        ((external_context.get("ticket_create_context") or {}).get("organization_number")),
        external_context.get("organization_number"),
        external_context.get("to_number"),
    ]
    for value in candidates:
        org_number = _normalize_phone_value("organization_number", value)
        if org_number:
            return org_number
    return ""


def _known_ticket_create_organization_id(state: dict[str, Any]) -> Any:
    external_context = state.get("external_context") or {}
    candidates = [
        ((external_context.get("ticket_create_context") or {}).get("organization_id")),
        ((external_context.get("organization_data") or {}).get("organization_id")),
        ((external_context.get("ticket_reference") or {}).get("organization_id")),
    ]
    ticket_candidates = external_context.get("ticket_candidates") or []
    if isinstance(ticket_candidates, list):
        for candidate in ticket_candidates:
            if isinstance(candidate, dict) and candidate.get("organization_id") not in (None, ""):
                candidates.append(candidate.get("organization_id"))
    for value in candidates:
        if value not in (None, ""):
            return value
    return None


def _duplicate_check_done_for_current_job(state: dict[str, Any]) -> bool:
    external_context = state.get("external_context") or {}
    ticket_ctx = external_context.get("ticket_create_context") or {}
    if not isinstance(ticket_ctx, dict):
        return False
    if not ticket_ctx.get("duplicate_check_success"):
        return False
    source_turn_id = state.get("source_turn_id")
    if source_turn_id is None:
        return False
    return ticket_ctx.get("duplicate_checked_source_turn_id") == source_turn_id


def _guardrail_tool_message(
    *,
    tool_name: str,
    tool_call_id: str,
    payload: dict[str, Any],
) -> ToolMessage:
    return ToolMessage(
        content=json.dumps(payload, ensure_ascii=False),
        name=tool_name,
        tool_call_id=tool_call_id,
        status="error",
    )

def _strip_fences(text: str) -> str:
    txt = (text or "").strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.I).strip()
    txt = re.sub(r"\s*```$", "", txt).strip()
    return txt

def _extract_first_json(text: str) -> dict[str, Any] | None:
    txt = _strip_fences(text)
    mobj = re.search(r"\{.*\}", txt, flags=re.S)
    if mobj:
        txt = mobj.group(0)
    try:
        data = json.loads(txt)
    except Exception:
        return None
    return data if isinstance(data, dict) else None

def _coerce_response_text(resp: Any) -> str:
    content = getattr(resp, "content", resp)
    if isinstance(content, list):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                txt = item.get("text")
                if txt:
                    chunks.append(txt)
            elif isinstance(item, str):
                chunks.append(item)
        return "\n".join(chunks).strip()
    return str(content or "").strip()

def _last_user_text(messages) -> str:
    for m in reversed(messages or []):
        if isinstance(m, HumanMessage):
            return (m.content or "").strip()
    return ""

def _extract_b_control_note(messages) -> dict[str, Any] | None:
    for m in reversed(messages or []):
        if not isinstance(m, AIMessage):
            continue
        data = _extract_first_json(_coerce_response_text(m))
        if isinstance(data, dict) and (
            "s_followup" in data
            or "followup_kind" in data
            or "connector_key" in data
            or "auto_reply" in data
        ):
            return data
    return None


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "si", "sí", "yes"}


def _normalize_b_control_note(raw_note: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw_note, dict):
        return {}

    legacy_auto_reply = _coerce_bool(raw_note.get("auto_reply"), default=False)
    status = str(raw_note.get("status") or ("resolved" if legacy_auto_reply else "needs_user")).strip().lower()
    s_followup = _coerce_bool(raw_note.get("s_followup"), default=legacy_auto_reply)
    followup_kind = str(raw_note.get("followup_kind") or "").strip().lower()
    blocker = str(raw_note.get("blocker") or "none").strip().lower()
    connector_key = str(raw_note.get("connector_key") or "").strip()

    if not followup_kind:
        if blocker != "none":
            followup_kind = "ask_user"
        elif s_followup:
            followup_kind = "inform"
        else:
            followup_kind = "none"

    note = {
        "status": status,
        "s_followup": s_followup,
        "followup_kind": followup_kind,
        "blocker": blocker,
    }
    reason = str(raw_note.get("reason") or "").strip()
    question_focus = str(raw_note.get("question_focus") or "").strip()
    if reason:
        note["reason"] = reason
    if question_focus:
        note["question_focus"] = question_focus
    if connector_key:
        note["connector_key"] = connector_key
    return note

def _should_auto_turn_after_tool(tool_name: str, state: dict[str, Any], obs: dict[str, Any]) -> bool:
    # El auto-turn definitivo lo decide la nota final de B.
    return False

def _render_history(messages, max_msgs: int = HIST_MAX) -> str:
    filtered = []
    for m in (messages or []):
        if getattr(m, "type", None) == "tool":
            continue
        filtered.append(m)

    out: list[str] = []
    for m in filtered[-max_msgs:]:
        if isinstance(m, HumanMessage):
            out.append(f"USER: {m.content}")
        elif isinstance(m, AIMessage):
            out.append(f"ASSISTANT: {m.content}")
    return "\n".join(out).strip()

def _non_empty_mapping(data: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (data or {}).items():
        if value in (None, "", [], {}, ()):
            continue
        out[key] = value
    return out

def _truncate_text(text: Any, limit: int = 1400) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."

def _compact_small_external_context(external_context: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (external_context or {}).items():
        if key in {"tool_results"}:
            continue
        if key == "caller_lookup" and isinstance(value, dict):
            lookup: dict[str, Any] = {}
            if value.get("nombre") not in (None, ""):
                lookup["nombre"] = value.get("nombre")
            if value.get("existe") is not None:
                lookup["existe"] = value.get("existe")
            if isinstance(value.get("commoner_addresses"), list):
                lookup["commoner_addresses_count"] = len(value.get("commoner_addresses") or [])
            if lookup:
                out[key] = lookup
            continue
        out[key] = value
    return _non_empty_mapping(out)

def merge_non_null(prev: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    merged = dict(prev or {})
    for key, value in (new or {}).items():
        if value in (None, "", [], {}):
            continue
        merged[key] = value
    return merged

def merge_nested_dict(prev: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(prev or {})
    for key, value in (patch or {}).items():
        if value in (None, "", [], {}):
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_nested_dict(merged[key], value)
        else:
            merged[key] = value
    return merged

def _ticket_snapshot(ticket: dict) -> dict:
    commoner = ticket.get("commoner") if isinstance(ticket.get("commoner"), dict) else {}
    community = {}
    if isinstance(ticket.get("community"), dict):
        community = ticket.get("community")
    elif isinstance(ticket.get("community_ticket"), dict):
        community = ticket.get("community_ticket")
    organization = commoner.get("organization") if isinstance(commoner.get("organization"), dict) else {}
    return {
        "id": ticket.get("id"),
        "summary": ticket.get("summary"),
        "state": ticket.get("state"),
        "createdAt": ticket.get("createdAt") or ticket.get("created_at"),
        "priority": ticket.get("priority"),
        "category": (
            (ticket.get("classifyCategory") or {}).get("name")
            if isinstance(ticket.get("classifyCategory"), dict)
            else ticket.get("category")
        ),
        "commoner_id": commoner.get("id"),
        "commoner_phone": _normalize_phone_value(
            "commoner_phone",
            commoner.get("phone") or commoner.get("phone_number"),
        ),
        "community_id": community.get("id"),
        "community_name": community.get("name") or community.get("nombre"),
        "organization_id": organization.get("id"),
        "organization_name": organization.get("name") or organization.get("nombre"),
    }

def _date_mentions_ticket(user_text: str, created_at: str) -> bool:
    txt = (user_text or "").lower()
    if not created_at:
        return False
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", created_at)
    if not m:
        return False
    month, day = int(m.group(2)), int(m.group(3))
    return any(p in txt for p in [f"{day} de {MESES_ES.get(month, '')}", f"{day}/{month}", f"{day}-{month}"])

def _pick_ticket_reference(candidates: list[dict], user_text: str):
    txt = (user_text or "").lower().strip()
    if not candidates:
        return None

    ids_en_texto = re.findall(r"\b\d{3,}\b", txt)
    if ids_en_texto:
        wanted = {int(x) for x in ids_en_texto}
        matches = [candidate for candidate in candidates if candidate.get("id") in wanted]
        if len(matches) == 1:
            return matches[0]

    date_matches = [candidate for candidate in candidates if _date_mentions_ticket(txt, candidate.get("createdAt") or "")]
    if len(date_matches) == 1:
        return date_matches[0]

    if len(candidates) == 1:
        return candidates[0]
    return None

def _build_small_context(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "s_state": state.get("s_state", "saludo"),
        "slots": _non_empty_mapping(state.get("slots") or {}),
        "external_context": _compact_small_external_context(state.get("external_context") or {}),
        "pending_b_job": _non_empty_mapping(state.get("pending_b_job") or {}),
    }

def _small_prompt(state: dict[str, Any], user_text: str | None, trigger_kind: str) -> str:
    s_state = state.get("s_state", "saludo")
    historial = _render_history(state.get("messages", []), max_msgs=6)
    contexto = json.dumps(_build_small_context(state), ensure_ascii=False, indent=2)
    var_temp_raw = _truncate_text(state.get("var_temp_raw") or "", 1800)
    var_temp_meta = json.dumps(_non_empty_mapping(state.get("var_temp_meta") or {}), ensure_ascii=False, indent=2)
    ultima_entrada = (user_text or "").strip() or "<sin nueva entrada del usuario>"
    instrucciones_estado = get_state_prompt(s_state)
    return f"""
{get_costar_prompt()}

Eres el modelo SMALL y RAPIDO de una llamada telefonica en tiempo real.
No ejecutas tools. No decides el procedimiento interno. No decides que tool concreta usa B.
Tu trabajo es responder rapido y decidir si delegas o no en B.

Trigger del turno: {trigger_kind}
Ultima entrada del usuario: {ultima_entrada}
Historial reciente:
{historial or '<vacio>'}

Contexto estable:
{contexto}

VAR_TEMP crudo disponible para S:
{var_temp_raw or '<vacio>'}

Metadata de VAR_TEMP:
{var_temp_meta or '<vacio>'}

Instrucciones del estado:
{instrucciones_estado}

Reglas obligatorias:
- Devuelve SOLO una linea con este formato exacto: <modo>|<procedure_key>|<payload>
- <modo> debe ser uno de: final, connector, hangup
- <procedure_key> debe ser uno de: none, ticket_create, ticket_lookup, org_info, transfer_normal, transfer_emergency
- <payload> nunca puede contener el caracter |
- Si <modo>=final, <payload> debe ser la respuesta completa y natural
- Si <modo>=connector, <payload> debe ser una frase breve, natural y conversacional que el usuario oira mientras delegas en B
- Si <modo>=connector, el texto debe reflejar el punto real del procedimiento actual y no un paso generico equivocado
- Si <modo>=hangup, <procedure_key> debe ser none
- Si <modo>=final, <procedure_key> debe ser none
- Si <modo>=connector, <procedure_key> NO puede ser none
- Si necesitas datos externos, herramientas, MCP o acciones reales, usa connector
- S solo decide si delegar y a que procedimiento especializado mandar a B
- B decidira internamente tools, secuencia y pasos
- Si external_context.b_control indica un bloqueo pendiente, ese bloqueo es tu prioridad conversacional
- Si external_context.b_control.blocker=duplicate_confirmation, no ofrezcas registrar todavia: pide solo esa confirmacion
- Si el usuario acaba de responder al bloqueo pendiente indicado por b_control, usa connector para relanzar el mismo procedure_key que aparece en b_control.procedure_key si existe
- Antes de responder, valida internamente la coherencia semantica:
  - si el usuario necesita una accion externa o que B haga algo, usa connector
  - si el resultado ya esta listo para comunicar o solo toca pedir un dato obvio sin backend, usa final
  - si usas connector, escribe tu mismo el conector final que se dira al usuario
- No menciones tools, MCP, skills, JSON ni detalles tecnicos al usuario
- No uses Markdown ni explicaciones fuera del formato
- En saludo, Python ya puede haberte inyectado caller_lookup desde check_hora
- Si trigger_kind es var_temp_turn y VAR_TEMP existe, DEBES responder con modo=final usando ese contexto
- Si VAR_TEMP existe pero trigger_kind es user_turn, prioriza la nueva entrada del usuario; usa VAR_TEMP solo si ayuda y es relevante
- Si el usuario quiere terminar la llamada, usa modo=hangup
- Si tu respuesta depende de una accion externa pendiente, NO puedes usar modo=final
""".strip()


def _parse_small_output(raw_text: str) -> SmallDirective:
    txt = _strip_fences(raw_text)
    parts = [part.strip() for part in txt.split("|", 2)]
    if len(parts) != 3:
        raise ValueError(f"small output invalido: {txt!r}")
    return SmallDirective(
        mode=(parts[0] or "final"),
        procedure_key=(parts[1] or "none"),
        payload=(parts[2] or "").replace("|", "/").strip(),
    )


def _enforce_small_contract(directive: SmallDirective, state: dict[str, Any], trigger_kind: str) -> SmallDirective:
    payload = (directive.payload or "").strip()
    if directive.mode in {"final", "hangup"}:
        directive.procedure_key = "none"

    if directive.mode == "connector" and directive.procedure_key == "none":
        raise ValueError("connector requiere procedure_key")

    if trigger_kind == "var_temp_turn" and (state.get("var_temp_raw") or "").strip():
        if directive.mode != "final":
            directive.mode = "final"
            directive.procedure_key = "none"
        if payload in LEGACY_CONNECTOR_KEYS:
            directive.payload = "Ya lo tengo. Te cuento el resultado."

    if directive.mode == "hangup" and not payload:
        directive.payload = "De acuerdo, hasta luego."

    if directive.mode == "connector":
        if directive.procedure_key not in PROCEDURE_KEYS:
            directive.procedure_key = "ticket_lookup"
        if (not payload) or (payload in LEGACY_CONNECTOR_KEYS):
            directive.payload = GENERIC_CONNECTOR_FALLBACK

    if directive.mode == "final" and directive.payload in LEGACY_CONNECTOR_KEYS:
        directive.payload = "Ya lo tengo. Te cuento el resultado."

    if directive.mode == "final" and not directive.payload:
        directive.payload = "Perdona, ¿me lo repites?"

    return directive


def parse_runtime_tool_payload(raw_output: Any) -> dict[str, Any]:
    if isinstance(raw_output, dict):
        return raw_output
    if isinstance(raw_output, list):
        texts: list[str] = []
        for item in raw_output:
            if isinstance(item, dict) and item.get("type") == "text":
                txt = item.get("text")
                if txt:
                    texts.append(txt)
        joined = "\n".join(texts).strip()
        data = _extract_first_json(joined)
        if data is not None:
            return data
        return {"raw_output": joined or str(raw_output)}
    if isinstance(raw_output, str):
        data = _extract_first_json(raw_output)
        if data is not None:
            return data
        return {"raw_output": raw_output}
    return {"raw_output": str(raw_output)}


def tool_observation_success(tool_name: str, obs: dict[str, Any]) -> bool:
    if not isinstance(obs, dict) or not obs:
        return False
    if obs.get("success") is False or obs.get("ok") is False:
        return False
    if obs.get("success") is True:
        return True
    if obs.get("ok") is True:
        return True
    if obs.get("error"):
        return False
    for code in (
        obs.get("code"),
        ((obs.get("_debug") or {}).get("status") if isinstance(obs.get("_debug"), dict) else None),
    ):
        if code is None:
            continue
        try:
            return int(str(code)) < 400
        except Exception:
            return False
    if tool_name in {"list_recent_organization_tickets", "list_tickets"}:
        return isinstance(obs.get("tickets"), list)
    if tool_name == "get_ticket_detail":
        return isinstance(obs.get("ticket"), dict) and obs.get("ticket", {}).get("id") is not None
    if tool_name == "get_organization_data":
        return obs.get("organization_id") not in (None, "")
    if tool_name == "get_classifications":
        return isinstance(obs.get("groups"), list) or obs.get("success") is True
    if tool_name == "create_ticket":
        ticket = obs.get("ticket")
        return isinstance(ticket, dict) and ticket.get("id") is not None
    if tool_name == "classify_ticket":
        return (
            obs.get("ticket_id") is not None
            and (
                obs.get("classification") not in (None, "")
                or obs.get("classifyCategory") not in (None, "")
                or obs.get("category") not in (None, "")
            )
        )
    if tool_name == "set_ticket_priority":
        return obs.get("ticket_id") is not None and obs.get("priority") not in (None, "")
    if tool_name == "assign_ticket":
        return obs.get("ticket_id") is not None and (
            obs.get("department") not in (None, "")
            or obs.get("agent") not in (None, "")
        )
    if tool_name == "update_ticket_status":
        return obs.get("ticket_id") is not None and obs.get("new_status") not in (None, "")
    return False


def _tool_message_from_result(result: ToolMessage | Command) -> ToolMessage | None:
    if isinstance(result, ToolMessage):
        return result
    if isinstance(result, Command):
        update = result.update or {}
        msgs = update.get("messages") if isinstance(update, dict) else None
        if isinstance(msgs, list) and msgs and isinstance(msgs[-1], ToolMessage):
            return msgs[-1]
    return None


def _raw_tool_message_content(tool_msg: ToolMessage | None) -> str:
    if tool_msg is None:
        return ""
    content = tool_msg.content
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False)
    except Exception:
        return str(content)


def _normalize_tool_effects(tool_name: str, obs: dict[str, Any], state: dict[str, Any], args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    external_patch: dict[str, Any] = {}
    action_patch: dict[str, Any] = {}
    external_context = state.get("external_context") or {}
    user_text = _last_user_text(state.get("messages", []))
    procedure_key = state.get("procedure_key", "ticket_lookup")

    if tool_name == "check_hora":
        external_patch["caller_lookup"] = {
            "nombre": obs.get("nombre"),
            "existe": obs.get("existe"),
            "commoner_addresses": obs.get("commoner_addresses") or [],
        }
        if obs.get("commoner_addresses") is not None:
            external_patch["commoner_addresses"] = obs.get("commoner_addresses")
        if obs.get("existe") is not None:
            external_patch["existe"] = obs.get("existe")

    elif tool_name == "comprobar_comunidad":
        external_patch["community_lookup"] = obs
        org_addrs = obs.get("organization_addresses") or []
        if org_addrs:
            external_patch["community_candidates"] = org_addrs[:5]

    elif tool_name == "check_traspaso":
        external_patch["transfer_normal"] = obs

    elif tool_name == "check_traspaso_emergencia":
        external_patch["transfer_emergency"] = obs

    elif tool_name in {"list_tickets", "list_recent_organization_tickets"}:
        tickets = obs.get("tickets") or []
        candidates = [_ticket_snapshot(ticket) for ticket in tickets[:5]]
        external_patch["ticket_candidates"] = candidates
        selected = _pick_ticket_reference(candidates, user_text)
        if selected:
            external_patch["ticket_reference"] = selected
        elif len(candidates) == 1:
            external_patch["ticket_reference"] = candidates[0]
        if tool_name == "list_recent_organization_tickets" and procedure_key == "ticket_create":
            ticket_ctx = dict(external_context.get("ticket_create_context") or {})
            organization_number = _normalize_phone_value(
                "organization_number",
                args.get("organization_number") or external_context.get("to_number"),
            )
            if organization_number:
                ticket_ctx["organization_number"] = organization_number
            if obs.get("organization_id") not in (None, ""):
                ticket_ctx["organization_id"] = obs.get("organization_id")
            if obs.get("organization_name") not in (None, ""):
                ticket_ctx["organization_name"] = obs.get("organization_name")
            ticket_ctx["duplicate_checked_source_turn_id"] = state.get("source_turn_id")
            ticket_ctx["duplicate_checked_job_id"] = state.get("b_job_id")
            ticket_ctx["duplicate_check_success"] = tool_observation_success(tool_name, obs)
            external_patch["ticket_create_context"] = ticket_ctx

    elif tool_name == "get_ticket_detail":
        ticket = obs.get("ticket")
        if isinstance(ticket, dict) and ticket.get("id") is not None:
            external_patch["ticket_reference"] = _ticket_snapshot(ticket)

    elif tool_name == "get_organization_data":
        external_patch["organization_data"] = obs

    elif tool_name == "create_ticket":
        ticket = obs.get("ticket")
        if isinstance(ticket, dict) and ticket.get("id") is not None:
            snapshot = _ticket_snapshot(ticket)
            ticket_ctx = dict(external_context.get("ticket_create_context") or {})
            if snapshot.get("organization_id") in (None, "") and ticket_ctx.get("organization_id") not in (None, ""):
                snapshot["organization_id"] = ticket_ctx.get("organization_id")
                snapshot["organization_name"] = ticket_ctx.get("organization_name")
            external_patch["ticket_reference"] = snapshot
            external_patch["ticket_candidates"] = [snapshot]

    elif tool_name == "classify_ticket":
        ticket_id = obs.get("ticket_id") or args.get("ticket_id")
        current_ref = dict(external_context.get("ticket_reference") or {})
        if ticket_id is not None and (current_ref.get("id") == ticket_id or not current_ref):
            if not current_ref:
                current_ref["id"] = ticket_id
            classification = (
                obs.get("classification")
                or obs.get("classifyCategory")
                or obs.get("category")
                or args.get("classify_category_id")
            )
            if classification not in (None, ""):
                current_ref["category"] = classification
            external_patch["ticket_reference"] = current_ref

    elif tool_name == "set_ticket_priority":
        ticket_id = obs.get("ticket_id") or args.get("ticket_id")
        new_priority = obs.get("priority") or obs.get("new_priority") or args.get("priority")
        current_ref = dict(external_context.get("ticket_reference") or {})
        if ticket_id is not None and (current_ref.get("id") == ticket_id or not current_ref):
            if not current_ref:
                current_ref["id"] = ticket_id
            if new_priority not in (None, ""):
                current_ref["priority"] = new_priority
            external_patch["ticket_reference"] = current_ref

    elif tool_name == "assign_ticket":
        ticket_id = obs.get("ticket_id") or args.get("ticket_id")
        current_ref = dict(external_context.get("ticket_reference") or {})
        if ticket_id is not None and (current_ref.get("id") == ticket_id or not current_ref):
            if not current_ref:
                current_ref["id"] = ticket_id
            department = obs.get("department") or args.get("department_id")
            agent = obs.get("agent") or args.get("agent_id")
            if department not in (None, ""):
                current_ref["department"] = department
            if agent not in (None, ""):
                current_ref["agent"] = agent
            external_patch["ticket_reference"] = current_ref

    elif tool_name == "update_ticket_status":
        ticket_id = obs.get("ticket_id") or args.get("ticket_id")
        new_status = obs.get("new_status") or args.get("status")
        if ticket_id is not None:
            current_ref = dict(external_context.get("ticket_reference") or {})
            if current_ref.get("id") == ticket_id or not current_ref:
                if not current_ref:
                    current_ref["id"] = ticket_id
                current_ref["state"] = new_status or current_ref.get("state")
                external_patch["ticket_reference"] = current_ref

    if tool_name in WRITE_TOOL_NAMES:
        action_patch[tool_name] = {
            "status": ("ok" if tool_observation_success(tool_name, obs) else "failed"),
            "result": obs,
        }

    return external_patch, action_patch


def normalize_committed_tool_effects(
    tool_name: str,
    obs: dict[str, Any],
    state: dict[str, Any],
    args: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    return _normalize_tool_effects(tool_name, obs, state, args)


def apply_tool_guardrails(
    tool_name: str,
    tool_args: dict[str, Any],
    state: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    new_args = dict(tool_args or {})
    procedure_key = state.get("procedure_key", "ticket_lookup")

    if tool_name == "list_recent_organization_tickets":
        organization_number = _normalize_phone_value(
            "organization_number",
            new_args.get("organization_number") or _known_organization_number(state),
        )
        if organization_number:
            new_args["organization_number"] = organization_number
        return new_args, None

    if tool_name == "get_classifications" and procedure_key == "ticket_create":
        organization_id = _known_ticket_create_organization_id(state)
        if organization_id not in (None, ""):
            new_args["organization_id"] = organization_id
        return new_args, None

    if tool_name != "create_ticket" or procedure_key != "ticket_create":
        return new_args, None

    if new_args.get("commoner_id") in (None, "") and not _normalize_phone_value("commoner_phone", new_args.get("commoner_phone")):
        caller_phone = _known_caller_phone(state)
        if caller_phone and _caller_name_matches_commoner(state, new_args):
            new_args["commoner_phone"] = caller_phone

    if _duplicate_check_done_for_current_job(state):
        return new_args, None

    return new_args, {
        "success": False,
        "error": "duplicate_check_required",
        "message": (
            "Antes de create_ticket debes ejecutar list_recent_organization_tickets "
            "para comprobar duplicados recientes de esta organizacion."
        ),
        "required_next_tool": "list_recent_organization_tickets",
        "organization_number": _known_organization_number(state) or None,
    }


class SmallConversationAgent:
    def __init__(self, primary_model, secondary_model):
        self.primary_model = primary_model
        self.secondary_model = secondary_model

    async def _invoke_with_fallback(self, prompt: str, user_text: str | None) -> str:
        messages = [
            SystemMessage(content=prompt),
            HumanMessage(content=(user_text or "<sin nueva entrada>")),
        ]
        try:
            response = await self.primary_model.ainvoke(messages)
        except Exception:
            response = await self.secondary_model.ainvoke(messages)
        return _coerce_response_text(response)

    async def decide(self, state: dict[str, Any], user_text: str | None, is_first: bool, trigger_kind: str) -> SmallDirective:
        raw = await self._invoke_with_fallback(_small_prompt(state, user_text, trigger_kind), user_text)
        try:
            directive = _parse_small_output(raw)
            return _enforce_small_contract(directive, state, trigger_kind)
        except Exception:
            log.warning("small output invalido, usando fallback: %s", raw)
            if trigger_kind == "var_temp_turn" and (state.get("var_temp_raw") or "").strip():
                return SmallDirective(mode="final", procedure_key="none", payload="Ya lo tengo. Te cuento el resultado.")
            return SmallDirective(mode="final", procedure_key="none", payload="Perdona, ¿me lo repites?")


class SlotExtractorAgent:
    def __init__(self, primary_model, secondary_model):
        self.primary_model = primary_model
        self.secondary_model = secondary_model

    async def extract(self, state: dict[str, Any], user_text: str | None) -> SlotPatch:
        history = _render_history(state.get("messages", []), max_msgs=8)
        current_slots = json.dumps(_non_empty_mapping(state.get("slots") or {}), ensure_ascii=False, indent=2)
        prompt = f"""
Eres un extractor de slots conversacionales.
Devuelve SOLO JSON con este formato exacto:
{{"slot_patch": {{ ... }}}}

Reglas:
- Extrae solo variables conversacionales utiles para proximos turnos
- Si un valor no aparece claro en este tramo, no lo inventes
- Puedes corregir un slot previo si el usuario lo corrige explicitamente
- No metas contexto de tools, MCP ni resultados externos
- Usa preferentemente la informacion del turno actual y el contexto reciente
- Intenta mantener nombres de slot estables si encajan con la conversacion, por ejemplo:
  nombre, direccion_comunidad, comunidad_comprobada, incidencia, consulta, alcance_incidencia,
  ticket_id, ticket_reference, quiere_ticket_nuevo, quiere_ticket_existente
- Si el usuario responde a una aclaracion abierta, extrae esa respuesta de forma util para que B pueda continuar

Ultima entrada del usuario:
{(user_text or '').strip() or '<sin nueva entrada>'}

Slots actuales:
{current_slots}

Historial reciente (ultimos 8 turnos no-tool):
{history or '<vacio>'}
""".strip()
        messages = [SystemMessage(content=prompt), HumanMessage(content=(user_text or "<sin nueva entrada>"))]
        try:
            response = await self.primary_model.ainvoke(messages)
        except Exception:
            response = await self.secondary_model.ainvoke(messages)
        data = _extract_first_json(_coerce_response_text(response)) or {}
        try:
            return SlotPatch(**data)
        except Exception:
            return SlotPatch(slot_patch={})


def _b_skill_block(procedure_key: str) -> str:
    if procedure_key != "ticket_create":
        return ""
    return """
Bloque de skill especial: ticket_create
- Sigue el procedimiento de alta nueva completo antes de ejecutar create_ticket.
- Antes de create_ticket debes ejecutar list_recent_organization_tickets para comprobar duplicados recientes.
- Para esa comprobacion usa external_context.to_number como organization_number cuando este disponible.
- Si detectas un posible duplicado, convierte ese resultado en el bloqueo principal y deja preparada la pregunta para S.
- Si el usuario responde a una aclaracion abierta en historial o slots, retoma desde ese punto y no reinicies el procedimiento.
- Solo usa create_ticket cuando el alta nueva ya este suficientemente confirmada y sin bloqueos.
- Si falta commoner_phone pero el llamante es el propio cliente, reutiliza external_context.from_number y no se lo vuelvas a pedir.
- Si existen tools de clasificacion o asignacion y proceden tras create_ticket, puedes usarlas a continuacion.
- No hables al usuario; deja el ultimo resultado crudo en VAR_TEMP y termina con la nota interna final.
""".strip()


def _relevant_b_context(state: dict[str, Any]) -> str:
    ctx = {
        "procedure_key": state.get("procedure_key", "ticket_lookup"),
        "slots": _non_empty_mapping(state.get("slots") or {}),
        "external_context": _non_empty_mapping(state.get("external_context") or {}),
        "var_temp_raw": _truncate_text(state.get("var_temp_raw") or "", 1600),
        "var_temp_meta": _non_empty_mapping(state.get("var_temp_meta") or {}),
        "source_turn_id": state.get("source_turn_id"),
        "b_job_id": state.get("b_job_id"),
    }
    return json.dumps(ctx, ensure_ascii=False, indent=2)


@dynamic_prompt
def lucia_background_prompt(request: ModelRequest) -> str:
    procedure_key = request.state.get("procedure_key", "ticket_lookup")
    prompt_estado = get_procedure_prompt(procedure_key)
    contexto = _relevant_b_context(request.state)
    historial = _render_history(request.state.get("messages", []), max_msgs=8)
    return f"""
{get_costar_prompt()}

Eres el modelo GRANDE de trabajo interno.
No hablas directamente al usuario.
Tu mision es resolver internamente el trabajo delegado desde S.

Procedimiento especializado de B: {procedure_key}
Historial reciente:
{historial or '<vacio>'}

Contexto operativo:
{contexto}

Instrucciones del estado:
{prompt_estado}

{_b_skill_block(procedure_key)}

Reglas obligatorias:
- Puedes usar solo las tools permitidas para este procedimiento
- Tu decides internamente que tools usar y en que secuencia
- Usa external_context.to_number como DID o linea llamada cuando haga falta
- Si una tool de escritura aparece antes de que el runtime la permita, se quedara esperando; no necesitas gestionarlo en el prompt
- No cambies el estado persistente de S
- No inventes tools
- Si puedes resolver con una sola tool, hazlo
- Si necesitas varias, encadenalas
- Conserva el hilo del bloqueo actual: si historia, slots o external_context ya contienen una comunidad confirmada, un alcance confirmado o una duda previa resuelta, no reinicies el procedimiento
- Si external_context.b_control o var_temp_meta.control_note ya reflejan un bloqueo previo de este mismo procedimiento, continua desde ahi
- Cuando termines tu trabajo, tu ULTIMO mensaje del modelo debe ser SOLO este JSON interno:
  {{"status": "resolved|needs_user|blocked|failed", "s_followup": true|false, "followup_kind": "inform|ask_user|none", "blocker": "none|duplicate_confirmation|community_confirmation|scope_clarification|ticket_reference|other", "question_focus": "texto breve", "reason": "texto breve", "connector_key": "check_ticket|check_duplicate|create_ticket|check_org_info|transfer_normal|transfer_emergency|resume_procedure|generic_check"}}
- Usa s_followup=true solo cuando quieras que S hable automaticamente al usuario al terminar este trabajo
- Usa followup_kind=ask_user si S debe hacer una pregunta de seguimiento al usuario
- Usa followup_kind=inform si S ya puede comunicar un resultado o cierre
- Usa followup_kind=none si no procede auto-followup
- Si has encontrado un posible duplicado y toca preguntarlo, usa blocker=duplicate_confirmation, status=needs_user, s_followup=true y followup_kind=ask_user
- Si has completado una consulta o create_ticket con informacion lista para comunicar, usa status=resolved, s_followup=true y followup_kind=inform
- No devuelvas texto natural fuera de ese JSON final
""".strip()


@wrap_model_call
async def filtrar_tools(request: ModelRequest, handler):
    procedure_key = request.state.get("procedure_key", "ticket_lookup")
    allowed_names = allowed_tool_names_for_procedure(procedure_key)
    all_tools = request.tools or []
    filtered = [tool for tool in all_tools if _tool_name(tool) in allowed_names]
    return await handler(request.override(tools=filtered))


@wrap_model_call
async def medir_llamada_modelo(request, handler):
    t0 = time.perf_counter()
    response = await handler(request)
    log.info("[LLM] %.0f ms | tools=%d | msgs=%d", _ms(t0), len(request.tools or []), len(request.messages or []))
    return response


@before_model
def recortar_historial(state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
    messages = state.get("messages", [])
    if len(messages) > HIST_MAX:
        return {"messages": messages[-HIST_MAX:]}
    return None


@wrap_tool_call
async def capturar_background_tools(
    request: ToolCallRequest,
    handler: Callable[[ToolCallRequest], ToolMessage | Command],
) -> ToolMessage | Command:
    tool_name = request.tool_call["name"]
    original_tool_args = dict(request.tool_call.get("args") or {})
    tool_args, guardrail_payload = apply_tool_guardrails(tool_name, original_tool_args, request.state)
    if tool_args != original_tool_args:
        log.info("[B][TOOL_REWRITE] tool=%s old_args=%s new_args=%s", tool_name, original_tool_args, tool_args)
        request = request.override(tool_call={**request.tool_call, "args": tool_args})
    summary_args = normalize_phone_fields(tool_args)
    call_id = _call_id_from_agent_state(request.state)
    procedure_key = request.state.get("procedure_key", "ticket_lookup")
    job_id = request.state.get("b_job_id")
    source_turn_id = request.state.get("source_turn_id")

    log.info(
        "[B][TOOL_REQUEST] procedure=%s tool=%s write=%s args=%s",
        procedure_key,
        tool_name,
        tool_name in WRITE_TOOL_NAMES,
        tool_args,
    )
    emit_summary(
        "TOOL_REQUEST",
        call_id=call_id,
        procedure=procedure_key,
        tool=tool_name,
        deferred=False,
        args=summary_args,
    )

    if guardrail_payload:
        emit_summary(
            "TOOL_GUARDRAIL",
            call_id=call_id,
            procedure=procedure_key,
            tool=tool_name,
            detail=guardrail_payload.get("error") or guardrail_payload.get("message"),
        )
        result: ToolMessage | Command = _guardrail_tool_message(
            tool_name=tool_name,
            tool_call_id=str(request.tool_call.get("id") or ""),
            payload=guardrail_payload,
        )
    else:
        write_gate = request.state.get("write_gate")
        if tool_name in WRITE_TOOL_NAMES and isinstance(write_gate, asyncio.Event) and not write_gate.is_set():
            log.info("[B][WRITE_GATE] waiting commit for tool=%s job=%s", tool_name, job_id)
            await write_gate.wait()

        try:
            result = await handler(request)
        except Exception as exc:
            emit_summary("ERROR", call_id=call_id, stage="tool", tool=tool_name, detail=repr(exc))
            raise

    tool_msg = _tool_message_from_result(result)
    raw_content = _raw_tool_message_content(tool_msg)
    obs = parse_runtime_tool_payload(raw_content)
    tool_status, tool_keys, tool_summary = summarize_tool_observation(obs)
    emit_summary(
        "TOOL_RESULT",
        call_id=call_id,
        tool=tool_name,
        status=tool_status,
        keys=tool_keys,
        summary=tool_summary,
    )

    external_patch, action_patch = _normalize_tool_effects(tool_name, obs, request.state, tool_args)
    external_context = merge_nested_dict(dict(request.state.get("external_context") or {}), external_patch)
    action_feedback = merge_nested_dict(dict(request.state.get("action_feedback") or {}), action_patch)
    var_temp_meta = {
        "job_id": job_id,
        "source_turn_id": source_turn_id,
        "procedure_key": procedure_key,
        "tool_name": tool_name,
        "success": tool_observation_success(tool_name, obs),
        "status": ("completed" if tool_observation_success(tool_name, obs) else "failed"),
        "updated_at": time.time(),
        "ready_for_auto_turn": _should_auto_turn_after_tool(tool_name, request.state, obs),
        "consumed": False,
    }

    if isinstance(result, Command):
        update = result.update or {}
        if isinstance(update, dict):
            merged = dict(update)
            merged["external_context"] = merge_nested_dict(external_context, update.get("external_context") or {})
            merged["action_feedback"] = merge_nested_dict(action_feedback, update.get("action_feedback") or {})
            merged["var_temp_raw"] = raw_content
            merged["var_temp_meta"] = var_temp_meta
            return Command(
                graph=result.graph,
                update=merged,
                resume=result.resume,
                goto=result.goto,
            )
        return result

    assert isinstance(result, ToolMessage)
    return Command(
        update={
            "messages": [result],
            "external_context": external_context,
            "action_feedback": action_feedback,
            "var_temp_raw": raw_content,
            "var_temp_meta": var_temp_meta,
        }
    )


def _build_background_agent(model, tools):
    tools_agent = TOOLS + tools
    return create_agent(
        model=model,
        tools=tools_agent,
        state_schema=LuciaBState,
        middleware=[
            lucia_background_prompt,
            recortar_historial,
            filtrar_tools,
            medir_llamada_modelo,
            capturar_background_tools,
        ],
    )


class BigBackgroundAgent:
    def __init__(self, primary_model, secondary_model, tools):
        self.primary_agent = _build_background_agent(primary_model, tools)
        self.secondary_agent = _build_background_agent(secondary_model, tools)

    async def resolve(self, state: dict[str, Any]) -> dict[str, Any]:
        job_id = state.get("b_job_id")
        procedure_key = state.get("procedure_key", "ticket_lookup")
        source_turn_id = state.get("source_turn_id")
        try:
            result = await self.primary_agent.ainvoke(state)
        except Exception:
            result = await self.secondary_agent.ainvoke(state)

        external_context = merge_nested_dict(
            state.get("external_context", {}),
            result.get("external_context", {}),
        )
        action_feedback = merge_nested_dict(
            state.get("action_feedback", {}),
            result.get("action_feedback", {}),
        )
        var_temp_raw = str(result.get("var_temp_raw") or "").strip()
        var_temp_meta = dict(result.get("var_temp_meta") or {})
        control_note = _normalize_b_control_note(_extract_b_control_note(result.get("messages", []) or []))

        if control_note:
            control_note["procedure_key"] = procedure_key
            external_context = merge_nested_dict(external_context, {"b_control": control_note})

        if not var_temp_raw:
            for message in reversed(result.get("messages", []) or []):
                if not isinstance(message, AIMessage):
                    continue
                content = _coerce_response_text(message)
                if not content:
                    continue
                maybe_note = _extract_first_json(content)
                if isinstance(maybe_note, dict) and (
                    "s_followup" in maybe_note
                    or "followup_kind" in maybe_note
                    or "connector_key" in maybe_note
                    or "auto_reply" in maybe_note
                ):
                    continue
                var_temp_raw = content.strip()
                break

        if not var_temp_raw and control_note:
            synthetic_payload: dict[str, Any] = {"control_note": control_note}
            ticket_reference = external_context.get("ticket_reference")
            ticket_candidates = external_context.get("ticket_candidates")
            organization_data = external_context.get("organization_data")
            if ticket_reference:
                synthetic_payload["ticket_reference"] = ticket_reference
            if ticket_candidates:
                synthetic_payload["ticket_candidates"] = ticket_candidates
            if organization_data:
                synthetic_payload["organization_data"] = organization_data
            var_temp_raw = json.dumps(synthetic_payload, ensure_ascii=False)

        if not var_temp_meta and var_temp_raw:
            var_temp_meta = {
                "job_id": job_id,
                "source_turn_id": source_turn_id,
                "procedure_key": procedure_key,
                "tool_name": "__b_fallback__",
                "success": bool(control_note and control_note.get("status") == "resolved"),
                "status": str((control_note or {}).get("status") or "completed"),
                "updated_at": time.time(),
                "ready_for_auto_turn": False,
                "consumed": False,
            }

        if var_temp_meta:
            if control_note:
                var_temp_meta["control_note"] = control_note
                var_temp_meta["ready_for_auto_turn"] = bool(control_note.get("s_followup"))
            else:
                var_temp_meta["ready_for_auto_turn"] = bool(var_temp_meta.get("ready_for_auto_turn"))

        return {
            "var_temp_raw": var_temp_raw,
            "var_temp_meta": var_temp_meta,
            "external_context": external_context,
            "action_feedback": action_feedback,
        }


def build_small_agent(primary_model, secondary_model):
    return SmallConversationAgent(primary_model, secondary_model)

def build_slot_extractor(primary_model, secondary_model):
    return SlotExtractorAgent(primary_model, secondary_model)

def build_big_resolver(primary_model, secondary_model, tools):
    return BigBackgroundAgent(primary_model, secondary_model, tools)
