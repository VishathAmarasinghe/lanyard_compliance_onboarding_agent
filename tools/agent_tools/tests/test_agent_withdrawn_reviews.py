"""SPEC-38: the agent's final review decides which review requests stand.

A review request made during the run is provisional: `propose_route` may withdraw it with why.
Security and several-identities reasons can never be withdrawn. A gap in Lanyard's own record
(RECORD_INCOMPLETE) can never be Ready.
"""

from __future__ import annotations

from typing import Any

from agent_testkit import NOW, FakeReader, kasun_facts
from agent_testkit import services as make_services
from lanyard_agent_tools import REGISTRY, CaseFacts, ProposalInput, RunRecorder, validate_proposal
from lanyard_agent_tools.proposal import standing_reviews, withdrawn_reviews
from lanyard_contracts.case import Reason
from lanyard_tool_registry import ToolContext

CITE = "rule:agency.photo_id"


def _ctx(facts: CaseFacts) -> ToolContext:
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
        services=make_services(facts, reader=FakeReader(files={})),
        run=RunRecorder(),
    )


async def _ask(ctx: ToolContext, code: str, text: str) -> str:
    out = await REGISTRY.call(
        "request_human_review", {"code": code, "text": text, "citations": [CITE]}, ctx
    )
    return str(out.review_id)


def _proposal(
    route: str, *, withdrawn: list[dict[str, Any]], codes: tuple[str, ...] = ("OTHER",)
) -> ProposalInput:
    return ProposalInput.model_validate(
        {
            "route": route,
            "items": [],
            "reasons": [{"code": c, "text": f"Reason {c}.", "citations": [CITE]} for c in codes],
            "withdrawn_reviews": withdrawn,
        }
    )


def _recorder(*codes: str) -> RunRecorder:
    recorder = RunRecorder()
    recorder.review_requests = [
        Reason(code=c, text=f"Review {n}: {c}.", citations=[CITE]) for n, c in enumerate(codes, 1)
    ]
    return recorder


async def test_each_review_request_gets_an_id_and_a_repeat_keeps_its_id() -> None:
    ctx = _ctx(kasun_facts())
    first = await _ask(ctx, "FIELD_UNREADABLE", "The e-signature certificate is unreadable.")
    second = await _ask(ctx, "OTHER", "Site and pay are not on the record.")
    again = await _ask(ctx, "FIELD_UNREADABLE", "The e-signature certificate is unreadable.")
    assert (first, second, again) == ("review:1", "review:2", "review:1")


def test_a_withdrawn_request_no_longer_forces_review_and_the_rest_still_do() -> None:
    recorder = _recorder("FIELD_UNREADABLE", "NAME_MISMATCH")
    why = "The contract is signed by hand on page 5; there is no e-signature to certify."
    recorder.proposals.append(
        _proposal("needs_review", withdrawn=[{"review_id": "review:1", "why": why}])
    )
    assert [r.code for r in standing_reviews(recorder)] == ["NAME_MISMATCH"]


def test_without_a_proposal_every_request_stands() -> None:
    recorder = _recorder("FIELD_UNREADABLE", "OTHER")
    assert len(standing_reviews(recorder)) == 2


def test_security_and_identity_reasons_can_never_be_withdrawn() -> None:
    recorder = _recorder("SECURITY_SUSPECTED_INJECTION", "MULTIPLE_IDENTITIES")
    withdrawn = [
        {"review_id": "review:1", "why": "It looked like a template, nothing more."},
        {"review_id": "review:2", "why": "The second person is a referee, it seems."},
    ]
    proposal = _proposal("needs_review", withdrawn=withdrawn)
    problems = validate_proposal(proposal, recorder, kasun_facts())
    assert sum("only a person can clear" in p for p in problems) == 2
    # Even if such a proposal were stored, both reasons still stand.
    recorder.proposals.append(proposal)
    assert len(standing_reviews(recorder)) == 2


def test_unknown_and_repeated_withdrawals_are_refused() -> None:
    recorder = _recorder("OTHER")
    why = "Answered by the start-date check, which passed."
    proposal = _proposal(
        "needs_review",
        withdrawn=[
            {"review_id": "review:1", "why": why},
            {"review_id": "review:1", "why": why},
            {"review_id": "review:7", "why": why},
        ],
    )
    problems = validate_proposal(proposal, recorder, kasun_facts())
    assert any("withdrawn twice" in p for p in problems)
    assert any("review:7 is not a review request" in p for p in problems)


def test_the_proposal_keeps_what_was_withdrawn_and_why_for_the_audit() -> None:
    recorder = _recorder("FIELD_UNREADABLE")
    why = "Signed by hand on page 5 and initialled on all six pages."
    proposal = _proposal("needs_review", withdrawn=[{"review_id": "review:1", "why": why}])
    (kept,) = withdrawn_reviews(proposal, recorder)
    assert kept.reason.code == "FIELD_UNREADABLE" and kept.why == why


def test_a_gap_in_the_record_cannot_be_proposed_as_ready() -> None:
    proposal = _proposal("ready", withdrawn=[], codes=("RECORD_INCOMPLETE",))
    problems = validate_proposal(proposal, RunRecorder(), kasun_facts())
    assert any("RECORD_INCOMPLETE cannot be Ready" in p for p in problems)
