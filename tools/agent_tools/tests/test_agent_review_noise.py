"""Fixes for cases sent to review by noise rather than by a real problem (found 2026-11-30):

- a tool refusing a wrong call (`ToolError`) is the model's mistake, not an outage;
- `check_dates` reports what it can instead of raising when a rule sets no age limit or no date
  was read;
- reason codes come from one closed list, and "this item is fine" is not a reason a reviewer
  must decide on a non-Ready case.
"""

from __future__ import annotations

import json
from typing import Any

from agent_testkit import FIXTURES, KASUN_FILE, KASUN_FILE_DOC, NOW, FakeReader, kasun_facts
from agent_testkit import services as make_services
from lanyard_agent_tools import REGISTRY, CaseFacts, ProposalInput, RunRecorder
from lanyard_agent_tools.proposal import proposal_reasons
from lanyard_contracts.documents import Extraction
from lanyard_contracts.proposal import AgentReasonCode, normalise_agent_reason_code
from lanyard_tool_registry import ToolContext, ToolError


def _extraction(name: str, **status: str) -> Extraction:
    """A fixture extraction, with the named fields set to the given status and no value."""
    data = json.loads((FIXTURES / "Extraction" / f"{name}.json").read_text(encoding="utf-8"))
    for field_name, value in status.items():
        data["data"][field_name] = {
            "value": None,
            "status": value,
            "model_confidence": 0.2,
            "confidence": 0.2,
        }
    return Extraction.model_validate(data)


def _ctx(facts: CaseFacts, reader: FakeReader) -> ToolContext:
    placement = facts.placement
    return ToolContext(
        tenant_id=facts.tenant_id,
        client_id=facts.client_id,
        case_id=facts.case_id,
        case_version=facts.case_version,
        country=placement.country if placement else None,
        contract_type=placement.contract_type if placement else None,
        start_date=placement.start_date if placement else None,
        clock=lambda: NOW,
        services=make_services(facts, reader=reader),
        run=RunRecorder(),
    )


async def _read_one(extraction: Extraction) -> tuple[ToolContext, str]:
    ctx = _ctx(kasun_facts(), FakeReader(files={KASUN_FILE: [extraction]}))
    read = await REGISTRY.call("read_document", {"document_id": str(KASUN_FILE_DOC)}, ctx)
    return ctx, read.documents[0].document_id


# ------------------------------------------------------------------------------- check_dates


async def test_a_police_clearance_with_no_age_rule_gets_an_issue_date_check() -> None:
    # Harbour's case: the clearance's issue date was read, but the rule set had no age limit
    # for it, so check_dates raised "no dates to check" and the case went to TOOL_OUTAGE.
    ctx, document_id = await _read_one(_extraction("orbit-police-clearance"))
    out = await REGISTRY.call("check_dates", {"document_id": document_id}, ctx)
    (check,) = out.checks
    assert check.check == "issue_date_plausible" and check.outcome == "pass"
    assert "no age limit" in (check.detail or "")
    assert ctx.run.tool_errors == [] and ctx.run.tool_mistakes == []


async def test_a_nic_with_no_readable_dates_is_inconclusive_not_an_error() -> None:
    nic = _extraction("kasun-nic", date_of_birth="unreadable", issue_date="not_found")
    ctx, document_id = await _read_one(nic)
    out = await REGISTRY.call("check_dates", {"document_id": document_id}, ctx)
    (check,) = out.checks
    assert check.check == "dates_read" and check.outcome == "inconclusive"
    assert check.check_id in ctx.run.checks  # citable by a reason
    assert ctx.run.tool_errors == []


async def test_a_document_without_date_fields_returns_a_note() -> None:
    ctx, document_id = await _read_one(_extraction("kasun-bank-letter"))
    out = await REGISTRY.call("check_dates", {"document_id": document_id}, ctx)
    assert out.checks == [] and "nothing to check" in (out.note or "")
    assert ctx.run.tool_errors == []


# ------------------------------------------------------------------------------- outages


async def test_a_refused_call_is_a_mistake_and_never_an_outage() -> None:
    ctx, document_id = await _read_one(_extraction("kasun-nic"))
    try:
        await REGISTRY.call("check_university", {"document_id": document_id}, ctx)
    except ToolError:
        pass
    else:  # pragma: no cover - the call must be refused
        raise AssertionError("check_university accepted a NIC")
    recorder: RunRecorder = ctx.run
    assert recorder.tool_mistakes == ["check_university: ToolError"]
    assert recorder.tool_errors == [] and recorder.outages() == []


def test_timeouts_unavailable_services_and_crashes_are_outages() -> None:
    recorder = RunRecorder()
    recorder.tool_called("search_policy", "1.0.0", "timeout", 30_000)
    recorder.tool_called("find_past_placement", "1.0.0", "ToolUnavailable", 5)
    recorder.tool_called("check_dates", "1.1.0", "KeyError", 1)
    recorder.tool_called("check_dates", "1.1.0", "ToolError", 1)
    assert recorder.outages() == [
        "search_policy: timeout",
        "find_past_placement: ToolUnavailable",
        "check_dates: KeyError",
    ]


def test_a_review_request_that_never_got_through_still_counts() -> None:
    recorder = RunRecorder()
    recorder.tool_called("request_human_review", "1.1.0", "ToolError", 1)
    assert recorder.outages() == ["request_human_review: never recorded"]
    recorder.tool_called("request_human_review", "1.1.0", "ok", 1)
    assert recorder.outages() == []


# ------------------------------------------------------------------------------- reason codes


def test_stray_codes_map_onto_the_closed_list() -> None:
    expected = {
        "MISSING_EMERGENCY_CONTACT": AgentReasonCode.ITEM_MISSING,
        "BANK_DETAILS_MISSING": AgentReasonCode.ITEM_MISSING,
        "IDENTITY_CHECKS_PASSED": AgentReasonCode.ALL_ITEMS_SATISFIED,
        "DOC_NOT_ACCEPTED": AgentReasonCode.DOCUMENT_NOT_ACCEPTED,
        "POLICE_CLEARANCE_TOO_OLD": AgentReasonCode.DOCUMENT_TOO_OLD,
        "CLIENT_MATCH_AMBIGUOUS": AgentReasonCode.CLIENT_NOT_CONFIRMED,
        "RULESET_DISCREPANCY": AgentReasonCode.RULES_POLICY_CONFLICT,
        "DEGREE_VERIFICATION_PENDING": AgentReasonCode.COORDINATOR_VERIFICATION_REQUIRED,
        "RIGHT_TO_WORK_OUTSTANDING": AgentReasonCode.RTW_CHECK_NOT_RECORDED,
        "no_rule_found": AgentReasonCode.NO_RULE_FOUND,
        "SOMETHING_NEW": AgentReasonCode.OTHER,
    }
    for raw, code in expected.items():
        assert normalise_agent_reason_code(raw) is code, raw


def _proposal(route: str, *codes: str) -> ProposalInput:
    reasons: list[dict[str, Any]] = [
        {"code": c, "text": f"Reason {c}.", "citations": ["rule:agency.photo_id"]} for c in codes
    ]
    return ProposalInput.model_validate({"route": route, "items": [], "reasons": reasons})


def test_satisfied_reasons_are_dropped_from_a_case_a_person_reviews() -> None:
    proposal = _proposal("needs_review", "IDENTITY_CHECKS_PASSED", "START_DATE_MISMATCH")
    assert [r.code for r in proposal_reasons(proposal)] == ["START_DATE_MISMATCH"]


def test_a_ready_proposal_keeps_its_satisfied_reason() -> None:
    proposal = _proposal("ready", "ALL_ITEMS_SATISFIED")
    assert [r.code for r in proposal_reasons(proposal)] == ["ALL_ITEMS_SATISFIED"]


def test_the_tool_schema_offers_the_model_the_closed_list() -> None:
    tools = REGISTRY.langchain_tools("lumio", ["propose_route"])
    (tool,) = [t for t in tools if t.name == "propose_route"]
    schema = json.dumps(tool.tool_call_schema.model_json_schema())  # type: ignore[union-attr]
    assert "ALL_ITEMS_SATISFIED" in schema and "START_DATE_MISMATCH" in schema
