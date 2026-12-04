"""The case copilot's pure parts (SPEC-35): grounding, the action rules and the what-if.

No database and no model: the rules that decide what a card may do, what it will cause, and
which sentences of an answer survive, are plain code. The agent loop and the stores run against
a real Postgres in `test_case_chat.py`.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from lanyard_agent_tools.facts import EffectiveRequirement
from lanyard_contracts.case import Reason
from lanyard_contracts.case_chat import CaseCitation, CaseCitationKind, DecideReasonCard
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import Extraction
from lanyard_contracts.review import (
    ApprovalDecision,
    RejectCase,
    ReopenCase,
    RescanCase,
    RescanDocument,
    RescanMode,
    SetDocumentType,
)
from lanyard_contracts.settings import Requirement, RequirementConditions, RuleLayer
from lanyard_workflow.case_chat.actions import available, check_action
from lanyard_workflow.case_chat.agent import NOT_FOUND, CopilotAgent
from lanyard_workflow.case_chat.case_data import (
    CaseDocument,
    CaseSnapshot,
    PendingMessage,
    Reading,
)
from lanyard_workflow.case_chat.store import NewCard
from lanyard_workflow.case_chat.tools import TAG_LETTERS, CopilotState, Fact
from lanyard_workflow.case_chat.whatif import compare
from lanyard_workflow.chat.citations import check_answer

REPO = Path(__file__).resolve().parents[3]
DOC = uuid.UUID("0193a1b2-0000-7000-8000-0000000000d1")
UNKNOWN_DOC = uuid.UUID("0193a1b2-0000-7000-8000-0000000000d2")
APPROVAL = uuid.UUID("0193a1b2-0000-7000-8000-0000000000b1")


def snapshot(**changes: Any) -> CaseSnapshot:
    base: dict[str, Any] = {
        "case_id": "TB-2026-0142",
        "tenant_id": "talentbridge",
        "client_id": "orbit",
        "client_name": "Orbit",
        "state": "needs_review",
        "version": 7,
        "triage": False,
        "security_flag": False,
        "priority": "normal",
        "closed_reason": None,
        "rule_set_version": 1,
        "opened_at": datetime(2026, 11, 20, tzinfo=UTC),
        "candidate_name": "Nimal Silva",
        "role": "Analyst",
        "contract_type": "contractor",
        "country": "LK",
        "start_date": date(2026, 12, 1),
        "reasons": (
            Reason(code="NAMES_DIFFER", text="Names differ", citations=["document:x"]),
            Reason(
                code="POLICE_CLEARANCE_TOO_OLD", text="Too old", citations=["check:chk-age-0160"]
            ),
        ),
        "items": (),
        "final_route": "needs_review",
        "documents": (
            CaseDocument(DOC, uuid.uuid4(), "police_clearance", "clearance.pdf", (1,)),
            CaseDocument(UNKNOWN_DOC, uuid.uuid4(), "unknown", "scan.pdf", (1,)),
        ),
        "pending_messages": (
            PendingMessage(APPROVAL, "send_email", "candidate_request", "candidate", None, None),
        ),
    }
    base.update(changes)
    return CaseSnapshot(**base)


# ---------------------------------------------------------------------------- grounding


def test_an_uncited_sentence_is_dropped_and_tags_are_renumbered() -> None:
    sources = {"Q2": "POLICE_CLEARANCE_TOO_OLD: Too old", "D4": "issue date 2026-04-02"}
    checked = check_answer(
        "The clearance was issued on 2 April [D4]. It is probably fine. "
        "That is why reason 2 is there [Q2].",
        sources,
        letters=TAG_LETTERS,
    )
    assert (
        checked.answer
        == "The clearance was issued on 2 April [1]. That is why reason 2 is there [2]."
    )
    assert checked.cited == ["D4", "Q2"]
    assert checked.removed == 1


def test_a_bullet_keeps_its_marker_when_its_first_sentence_is_dropped() -> None:
    sources = {"D1": "issued 2025-12-01", "D2": "start 2027-03-01", "Q1": "too old"}
    checked = check_answer(
        "The clearance is too old [Q1].\n"
        "- It looks fine to me. It was issued on 1 December 2025 [D1].\n"
        "- The placement starts on 1 March 2027 [D2].",
        sources,
        letters=TAG_LETTERS,
    )
    assert checked.answer == (
        "The clearance is too old [1].\n"
        "- It was issued on 1 December 2025 [2].\n"
        "- The placement starts on 1 March 2027 [3]."
    )
    assert checked.removed == 1


def test_a_numbered_list_keeps_its_numbers() -> None:
    sources = {"W1": "issue_age fail", "W2": "issue_date_plausible pass"}
    checked = check_answer(
        "1. The age check would fail [W1].\n2. The date check would still pass [W2].",
        sources,
        letters=TAG_LETTERS,
    )
    assert checked.answer == (
        "1. The age check would fail [1].\n2. The date check would still pass [2]."
    )
    assert checked.removed == 0


def test_a_tag_this_turn_never_produced_is_not_a_citation() -> None:
    checked = check_answer("It expired [C9].", {"C1": "expired"}, letters=TAG_LETTERS)
    assert checked.answer is None


def test_a_quote_not_in_the_cited_text_is_dropped() -> None:
    checked = check_answer(
        'The policy says "any clearance will do" [P1].',
        {"P1": "A police clearance must be less than six months old."},
        letters=TAG_LETTERS,
    )
    assert checked.answer is None


def ground(text_out: str, state: CopilotState, cards: list[NewCard] | None = None) -> Any:
    agent = CopilotAgent.__new__(CopilotAgent)

    class Writer:
        def __init__(self) -> None:
            self.cards = [(uuid.uuid4(), c) for c in cards or []]

    return agent._ground(state, Writer(), text_out)  # type: ignore[arg-type]


def test_an_answer_with_nothing_grounded_becomes_the_fixed_text() -> None:
    citations, cards, answer = ground("I think it is fine.", CopilotState())
    assert answer == NOT_FOUND
    assert citations == [] and cards == {}


def test_a_card_with_no_grounded_text_gets_the_fixed_cards_answer_and_its_citations() -> None:
    state = CopilotState()
    tag = state.tag(
        "Q",
        "reason:1",
        "POLICE_CLEARANCE_TOO_OLD",
        CaseCitation(kind=CaseCitationKind.REASON, label="Reason 2"),
    )
    card = NewCard("rescan_document", {}, "Read it again", ("e",), (tag,), 7)
    citations, numbers, answer = ground("Done.", state, [card])
    assert answer.startswith("I prepared 1 card")
    assert [c.label for c in citations] == ["Reason 2"]
    assert list(numbers.values()) == [[1]]


def test_a_fact_shown_twice_keeps_its_tag() -> None:
    state = CopilotState()
    citation = CaseCitation(kind=CaseCitationKind.CHECK, label="Check")
    first = state.tag("C", "check:a", "x", citation)
    again = state.tag("C", "check:a", "x", citation)
    other = state.tag("C", "check:b", "y", citation)
    assert (first, again, other) == ("C1", "C1", "C2")
    assert isinstance(state.facts["C1"], Fact)


# ----------------------------------------------------------------------- action rules


def test_reopen_is_for_admins_and_closed_cases_only() -> None:
    action = ReopenCase(reason="The client asked.")
    assert not check_action(snapshot(state="closed"), "coordinator", action).allowed
    assert not check_action(snapshot(), "admin", action).allowed
    assert not check_action(
        snapshot(state="closed", closed_reason="retention"), "admin", action
    ).allowed
    assert check_action(snapshot(state="closed"), "admin", action).allowed


@pytest.mark.parametrize("state", ["checking", "received", "client_signoff", "closed"])
def test_a_rescan_is_refused_while_a_run_is_due_a_client_decides_or_the_case_is_closed(
    state: str,
) -> None:
    verdict = check_action(
        snapshot(state=state), "coordinator", RescanCase(mode=RescanMode.RECHECK, reason="again")
    )
    assert not verdict.allowed and verdict.why


def test_a_frozen_case_is_decided_by_a_lead_only() -> None:
    frozen = snapshot(security_flag=True)
    action = RescanDocument(document_id=DOC, reason="wrong page")
    assert not check_action(frozen, "coordinator", action).allowed
    assert check_action(frozen, "compliance_lead", action).allowed


def test_effects_come_from_code_and_say_what_the_run_replaces() -> None:
    verdict = check_action(
        snapshot(), "coordinator", RescanDocument(document_id=DOC, reason="wrong page")
    )
    assert verdict.allowed
    text = " ".join(verdict.effects)
    assert "clearance.pdf" in text and "the other 1 reading stay" in text
    assert "back to Checking from Needs review" in text
    assert "1 pending message" in text


def test_only_an_unknown_document_can_be_named() -> None:
    assert not check_action(
        snapshot(),
        "coordinator",
        SetDocumentType(document_id=DOC, document_type=DocumentType.BANK_DETAILS),
    ).allowed
    assert check_action(
        snapshot(),
        "coordinator",
        SetDocumentType(document_id=UNKNOWN_DOC, document_type=DocumentType.BANK_DETAILS),
    ).allowed


def test_a_decision_card_must_match_its_reason_and_never_decides() -> None:
    wrong = DecideReasonCard(reason_code="NAMES_DIFFER", reason_index=1, decision="approve")
    assert not check_action(snapshot(), "coordinator", wrong).allowed
    reject_without_code = DecideReasonCard(
        reason_code="POLICE_CLEARANCE_TOO_OLD", reason_index=1, decision="reject"
    )
    assert not check_action(snapshot(), "coordinator", reject_without_code).allowed
    good = DecideReasonCard(
        reason_code="POLICE_CLEARANCE_TOO_OLD",
        reason_index=1,
        decision="reject",
        reject_reason_code="DOC_EXPIRED",
    )
    verdict = check_action(snapshot(), "coordinator", good)
    assert verdict.allowed
    assert "Nothing is decided until you submit the review form yourself." in verdict.effects


def test_a_message_card_acts_on_this_cases_pending_messages_only() -> None:
    from lanyard_contracts.case_chat import DecideMessageCard

    approve = ApprovalDecision(decision="approve")
    assert check_action(
        snapshot(), "coordinator", DecideMessageCard(approval_id=APPROVAL, decision=approve)
    ).allowed
    assert not check_action(
        snapshot(), "coordinator", DecideMessageCard(approval_id=uuid.uuid4(), decision=approve)
    ).allowed


def test_available_lists_only_what_the_asker_may_do_now() -> None:
    kinds = available(snapshot(), "coordinator")
    assert "decide_reason" in kinds and "rescan_document" in kinds
    assert "reopen" not in kinds and "assign_placement" not in kinds
    assert available(snapshot(state="checking"), "coordinator").count("rescan_case") == 0
    assert available(snapshot(state="closed"), "admin") == ["reopen"]


def test_closing_a_case_needs_an_open_case() -> None:
    action = RejectCase(reason_code="WRONG_PERSON")
    assert check_action(snapshot(state="ready"), "coordinator", action).allowed
    assert not check_action(snapshot(state="closed"), "coordinator", action).allowed


# ---------------------------------------------------------------------------- what if


def clearance(issued: date) -> Reading:
    data = json.loads(
        (
            REPO / "packages/contracts/tests/fixtures/Extraction/orbit-police-clearance.json"
        ).read_text()
    )
    data["data"]["issue_date"]["value"] = issued.isoformat()
    extraction = Extraction.model_validate(data)
    document = CaseDocument(
        extraction.document_id, extraction.file_id, "police_clearance", "pcc.pdf", (1,)
    )
    return Reading(document=document, extraction=extraction, summary=None, quotes={})  # type: ignore[arg-type]


def ninety_days() -> tuple[EffectiveRequirement, ...]:
    requirement = Requirement(
        requirement_id="orbit.police_clearance",
        title="Police clearance",
        document_type=DocumentType.POLICE_CLEARANCE,
        conditions=RequirementConditions(max_age_days=90),
    )
    return (EffectiveRequirement(requirement, RuleLayer.CLIENT, "orbit", 1),)


def test_what_if_a_later_start_turns_a_passing_age_check_into_a_fail() -> None:
    reading = clearance(date(2026, 10, 1))
    start = date(2026, 12, 1)  # 61 days after issue: within 90
    results = compare(
        [reading],
        today=date(2026, 12, 2),
        start_now=start,
        start_then=date(2027, 1, 15),  # 106 days after issue
        requirements_now=ninety_days(),
        requirements_then=ninety_days(),
    )
    age = next(r for r in results if r.check == "issue_age")
    assert age.today is not None and age.today.outcome.value == "pass"
    assert age.hypothetical is not None and age.hypothetical.outcome.value == "fail"
    assert age.changed
    # The reading itself is untouched: the what-if never writes.
    assert reading.extraction.data.issue_date.value == date(2026, 10, 1)  # type: ignore[union-attr]
