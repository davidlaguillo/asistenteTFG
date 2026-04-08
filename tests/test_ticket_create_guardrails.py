from core.agent import (
    apply_tool_guardrails,
    normalize_committed_tool_effects,
    tool_observation_success,
)
from core.summary_log import normalize_phone_fields, summarize_tool_observation


def test_apply_tool_guardrails_uses_known_caller_phone_once_duplicates_checked():
    state = {
        "procedure_key": "ticket_create",
        "source_turn_id": 11,
        "external_context": {
            "from_number": "+34620744633",
            "caller_lookup": {"nombre": "David"},
            "ticket_create_context": {
                "duplicate_check_success": True,
                "duplicate_checked_source_turn_id": 11,
            },
        },
        "slots": {},
    }
    args = {
        "summary": "No tengo agua en casa",
        "commoner_name": "David",
        "category": "INCIDENCE",
    }

    new_args, guardrail = apply_tool_guardrails("create_ticket", args, state)

    assert guardrail is None
    assert new_args["commoner_phone"] == "620744633"


def test_apply_tool_guardrails_blocks_create_ticket_until_duplicate_check():
    state = {
        "procedure_key": "ticket_create",
        "source_turn_id": 22,
        "external_context": {
            "from_number": "+34620744633",
            "to_number": "+34843722387",
            "caller_lookup": {"nombre": "David"},
        },
        "slots": {},
    }
    args = {
        "summary": "No tengo agua en casa",
        "commoner_name": "David",
        "category": "INCIDENCE",
    }

    new_args, guardrail = apply_tool_guardrails("create_ticket", args, state)

    assert new_args["commoner_phone"] == "620744633"
    assert guardrail is not None
    assert guardrail["error"] == "duplicate_check_required"
    assert guardrail["organization_number"] == "843722387"


def test_apply_tool_guardrails_fills_organization_number_for_duplicate_lookup():
    state = {
        "procedure_key": "ticket_create",
        "external_context": {"to_number": "+34843722387"},
    }

    new_args, guardrail = apply_tool_guardrails("list_recent_organization_tickets", {}, state)

    assert guardrail is None
    assert new_args["organization_number"] == "843722387"


def test_apply_tool_guardrails_rewrites_get_classifications_with_known_org_id():
    state = {
        "procedure_key": "ticket_create",
        "external_context": {
            "ticket_create_context": {"organization_id": 326},
        },
    }

    new_args, guardrail = apply_tool_guardrails(
        "get_classifications",
        {"organization_id": 9323},
        state,
    )

    assert guardrail is None
    assert new_args["organization_id"] == 326


def test_normalize_tool_effects_tracks_duplicate_check_context():
    state = {
        "procedure_key": "ticket_create",
        "source_turn_id": 7,
        "b_job_id": "job-1",
        "external_context": {},
        "messages": [],
    }
    obs = {
        "organization_id": 326,
        "organization_name": "Desarrollo",
        "tickets": [
            {
                "id": 90001,
                "summary": "No tengo agua en casa",
                "state": "OPEN",
                "created_at": "2026-04-01 09:00:00",
                "commoner": {
                    "id": 274414,
                    "phone_number": "620744633",
                    "organization": {"id": 326, "nombre": "Desarrollo"},
                },
                "community_ticket": {"id": 9323, "nombre": "Mirador de Montepinar"},
            }
        ],
    }

    external_patch, _ = normalize_committed_tool_effects(
        "list_recent_organization_tickets",
        obs,
        state,
        {"organization_number": "843722387"},
    )

    ticket_ctx = external_patch["ticket_create_context"]
    assert ticket_ctx["organization_id"] == 326
    assert ticket_ctx["organization_name"] == "Desarrollo"
    assert ticket_ctx["organization_number"] == "843722387"
    assert ticket_ctx["duplicate_check_success"] is True
    assert ticket_ctx["duplicate_checked_source_turn_id"] == 7
    assert external_patch["ticket_candidates"][0]["organization_id"] == 326
    assert external_patch["ticket_candidates"][0]["commoner_phone"] == "620744633"


def test_failed_create_ticket_is_not_reported_as_success():
    obs = {
        "success": False,
        "message": "Se encontraron múltiples vecinos con ese nombre. Por favor especifica el commoner_id.",
        "_debug": {"status": 400},
    }

    assert tool_observation_success("create_ticket", obs) is False
    assert normalize_phone_fields({"commoner_phone": "+34620744633"})["commoner_phone"] == "620744633"

    status, _, summary = summarize_tool_observation(obs)
    assert status == "failed"
    assert "múltiples vecinos" in summary
