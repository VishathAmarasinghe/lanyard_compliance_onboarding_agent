"""SPEC-38: the agent's final review decides which review requests stand.

A review request made during the run is provisional: `propose_route` may withdraw it with why.
Security and several-identities reasons can never be withdrawn. A gap in Lanyard's own record
(RECORD_INCOMPLETE) can never be Ready, is never a review request, and never outranks what the
candidate must still send.
"""

from __future__ import annotations

from typing import Any

import pytest
from agent_testkit import NOW, FakeReader, kasun_facts
from agent_testkit import services as make_services
from lanyard_agent_tools import REGISTRY, CaseFacts, ProposalInput, RunRecorder, validate_proposal
from lanyard_agent_tools.proposal import standing_reviews, withdrawn_reviews
from lanyard_agent_tools.recorder import Draft
from lanyard_contracts.case import Reason
from lanyard_contracts.common import EmailPurpose
from lanyard_tool_registry import ToolContext, ToolError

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


def _with_candidate_draft(recorder: RunRecorder) -> RunRecorder:
    recorder.drafts["draft-1"] = Draft(
        draft_id="draft-1",
        purpose=EmailPurpose.CANDIDATE_REQUEST,
        recipient="candidate",
        to=("candidate@example.test",),
        subject="Documents",
        body="Please send your bank confirmation.",
        items=(),
        template="candidate_request",
    )
    return recorder


async def test_a_record_gap_is_never_a_review_request() -> None:
    ctx = _ctx(kasun_facts())
    with pytest.raises(ToolError, match="RECORD_INCOMPLETE is not a review request"):
        await _ask(ctx, "RECORD_INCOMPLETE", "The placement record has no pay.")


def test_a_record_gap_never_outranks_what_the_candidate_must_send() -> None:
    # TB-2026-0013: the bank confirmation is missing and the record has no site or pay.
    recorder = _with_candidate_draft(RunRecorder())
    codes = ("ITEM_MISSING", "RECORD_INCOMPLETE", "RECORD_INCOMPLETE")
    review = _proposal("needs_review", withdrawn=[], codes=codes)
    assert any(
        "choose waiting_on_candidate" in p
        for p in validate_proposal(review, recorder, kasun_facts())
    )
    waiting = _proposal("waiting_on_candidate", withdrawn=[], codes=codes)
    assert not any(
        "choose waiting_on_candidate" in p
        for p in validate_proposal(waiting, recorder, kasun_facts())
    )


def test_needs_review_stands_when_a_person_must_decide_or_nothing_is_asked() -> None:
    codes = ("ITEM_MISSING", "RECORD_INCOMPLETE")
    # A reason a person must decide.
    recorder = _with_candidate_draft(RunRecorder())
    mixed = _proposal("needs_review", withdrawn=[], codes=(*codes, "NAME_MISMATCH"))
    assert not any("choose waiting" in p for p in validate_proposal(mixed, recorder, kasun_facts()))
    # A review request that still stands.
    recorder = _with_candidate_draft(_recorder("FIELD_UNREADABLE"))
    review = _proposal("needs_review", withdrawn=[], codes=codes)
    assert not any(
        "choose waiting" in p for p in validate_proposal(review, recorder, kasun_facts())
    )
    # Only the record is incomplete: needs_review is right.
    alone = _proposal("needs_review", withdrawn=[], codes=("RECORD_INCOMPLETE",))
    assert not any(
        "choose waiting" in p for p in validate_proposal(alone, RunRecorder(), kasun_facts())
    )
