"""The policy gate's rules (SPEC-15 commit 2): every client, every R15-1 row, degraded runs,
and the one promise: a route is made safer, never riskier."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date

import pytest
from agent_harness_kit import kit
from gate_kit import (
    drive_link,
    edited,
    found,
    kasun_extractions,
    lumio,
    northbank,
    orbit,
    priya_extractions,
    ready_proposal,
    refused,
    with_route,
)
from lanyard_contracts.case import CaseState, ItemState, ItemStatus, Reason, Route
from lanyard_contracts.events import FailureReason
from lanyard_workflow.gate import GateInputs, decide, safer
from lanyard_workflow.gate.rules import SAFETY, item_status, required_checks

ROUTES = list(Route)


def codes(inputs: GateInputs) -> list[str]:
    return decide(inputs).condition_codes()


# ------------------------------------------------------------------------------- baselines


def test_kasun_for_lumio_is_ready() -> None:
    decision = decide(lumio())
    assert decision.route is Route.READY, decision.condition_codes()
    assert decision.conditions == ()
    assert {i.status for i in decision.items} == {ItemState.SATISFIED}
    assert decision.requests == () and not decision.frozen and not decision.system_issue


def test_a_complete_northbank_case_goes_to_signoff_never_ready() -> None:
    decision = decide(northbank())
    assert decision.route is Route.CLIENT_SIGNOFF
    assert decision.condition_codes() == ["CLIENT_SIGNOFF_REQUIRED"]


def test_orbit_may_be_ready_with_the_nda_pending_and_a_deadline() -> None:
    decision = decide(orbit())
    assert decision.route is Route.READY, decision.condition_codes()
    nda = next(i for i in decision.items if i.requirement_id == "orbit.nda")
    assert nda.status is ItemState.MISSING and nda.pending_until == date(2026, 9, 15)
    assert decision.pending_deadlines == (("orbit.nda", date(2026, 9, 15)),)


@pytest.mark.parametrize("case", [lumio, northbank, orbit], ids=["lumio", "northbank", "orbit"])
def test_item_status_matches_the_gates_own_item_statuses(case: Callable[[], GateInputs]) -> None:
    """The rule-draft backtest (SPEC-36) judges one item with `item_status`: it must agree with
    the status `decide` gives the same item."""
    inputs = case()
    decided = {i.requirement_id: i.status for i in decide(inputs).items}
    alone = {r.requirement_id: item_status(r, inputs).status for r in inputs.requirements}
    assert alone == decided


# ---------------------------------------------------------------------- never riskier


MUTATIONS = {
    "none": lambda i: i,
    "degraded": lambda i: replace(i, degraded_reasons=("fallback model",)),
    "refused_file": lambda i: replace(i, refused=(refused(FailureReason.ENCRYPTED),)),
    "security": lambda i: replace(
        i,
        forced_reasons=(
            Reason(code="SECURITY_SUSPECTED_INJECTION", text="x" * 6, citations=["document:x"]),
        ),
    ),
    "automation_off": lambda i: replace(
        i, settings=i.settings.model_copy(update={"automation_enabled": False})
    ),
}


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mutation", sorted(MUTATIONS))
@pytest.mark.parametrize("client", ["lumio", "northbank", "orbit"])
def test_the_gate_never_upgrades(route: Route, mutation: str, client: str) -> None:
    base = {"lumio": lumio, "northbank": northbank, "orbit": orbit}[client]()
    inputs = MUTATIONS[mutation](with_route(base, route))
    decision = decide(inputs)
    assert SAFETY[decision.route] >= SAFETY[route]
    if client == "northbank":
        assert decision.route is not Route.READY  # never without sign-off
    if mutation == "degraded":
        assert decision.route is Route.NEEDS_REVIEW and decision.system_issue


def test_safer_picks_the_safer_route() -> None:
    assert safer(Route.READY, Route.NEEDS_REVIEW) is Route.NEEDS_REVIEW
    assert safer(Route.WAITING_ON_CANDIDATE, Route.CLIENT_SIGNOFF) is Route.WAITING_ON_CANDIDATE


# --------------------------------------------------------------------------- R15-1 rows


@pytest.mark.parametrize(
    "reason",
    [
        FailureReason.CORRUPT,
        FailureReason.ENCRYPTED,
        FailureReason.UNSUPPORTED,
        FailureReason.TOO_LARGE,
        FailureReason.ARCHIVE_LIMIT,
        FailureReason.MACRO,
        FailureReason.ACTIVE_CONTENT,
        FailureReason.REJECTED_AT_INTAKE,
    ],
)
def test_a_refused_file_waits_on_the_candidate_with_a_request_naming_it(
    reason: FailureReason,
) -> None:
    decision = decide(lumio(refused=(refused(reason, "payslip.pdf"),)))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert "FILE_REFUSED" in decision.condition_codes()
    assert any("payslip.pdf" in r.problem for r in decision.requests)


def test_a_link_instead_of_a_file_asks_for_attachments() -> None:
    decision = decide(lumio(links=(drive_link(),)))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert any("drive.google.com" in r.problem for r in decision.requests)


def test_zero_files_waits_with_a_request_naming_the_formats() -> None:
    inputs = lumio(extractions={}, documents_on_case=0)
    decision = decide(replace(inputs, proposal=ready_proposal({}, inputs.requirements)))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert "NO_DOCUMENTS" in decision.condition_codes()
    assert any("PDF" in r.problem for r in decision.requests)


def test_an_infected_file_is_set_aside_with_a_neutral_resend() -> None:
    infected = refused(FailureReason.INFECTED, "passport.pdf")
    decision = decide(lumio(refused=(infected,)))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert decision.resend_files == (infected,) and decision.infected_files == (infected,)
    assert not any("passport.pdf" in r.problem for r in decision.requests)  # neutral, via resend


def test_a_security_reason_freezes_outbound_actions() -> None:
    hidden = kit.extraction("hidden-instructions")
    extractions = {**kasun_extractions(), str(hidden.document_id): hidden}
    decision = decide(lumio(extractions=extractions, refused=(refused(FailureReason.ENCRYPTED),)))
    assert decision.route is Route.NEEDS_REVIEW
    assert decision.frozen and "SECURITY_SUSPECTED_INJECTION" in decision.condition_codes()
    assert decision.requests == () and decision.resend_files == ()


def test_several_identities_need_review() -> None:
    two = kit.extraction("two-people-in-one-file")
    decision = decide(lumio(extractions={**kasun_extractions(), str(two.document_id): two}))
    assert decision.route is Route.NEEDS_REVIEW
    assert "MULTIPLE_IDENTITIES" in decision.condition_codes()


def test_a_forced_identities_reason_alone_needs_review() -> None:
    reason = Reason(code="MULTIPLE_IDENTITIES", text="Two people.", citations=["document:z"])
    assert "MULTIPLE_IDENTITIES" in codes(lumio(forced_reasons=(reason,)))


def test_a_uk_placement_without_a_recorded_rtw_check_is_never_ready() -> None:
    decision = decide(northbank(rtw_recorded=False, coordinator_verified=frozenset()))
    assert decision.route is Route.NEEDS_REVIEW
    assert "RTW_CHECK_NOT_RECORDED" in decision.condition_codes()


def test_northbank_degree_verification_is_a_coordinator_item() -> None:
    decision = decide(northbank(coordinator_verified=frozenset({"gb.right_to_work"})))
    assert decision.route is Route.NEEDS_REVIEW
    degree = next(i for i in decision.items if i.requirement_id == "northbank.degree_verification")
    assert degree.coordinator_item and degree.status is ItemState.UNCERTAIN
    assert "COORDINATOR_VERIFICATION_REQUIRED" in decision.condition_codes()


def test_a_pending_item_without_a_start_date_is_missing() -> None:
    decision = decide(orbit(start_date=None))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert decision.pending_deadlines == ()


def test_a_brp_instead_of_a_share_code_asks_for_one_quoting_the_rule() -> None:
    extractions = priya_extractions(share_code=False, brp=True)
    inputs = northbank(
        extractions=extractions,
        coordinator_verified=frozenset({"northbank.degree_verification"}),
        rtw_recorded=False,
    )
    proposal = ready_proposal(extractions, inputs.requirements)
    items = [
        ItemStatus(requirement_id=i.requirement_id, status=ItemState.NOT_ACCEPTED)
        if i.requirement_id == "gb.right_to_work"
        else i
        for i in proposal.items
    ]
    rule = Reason(
        code="DOC_NOT_ACCEPTED",
        text="A BRP is no longer accepted as proof of the right to work; a share code is needed.",
        citations=["chunk:uk-2-2"],
    )
    proposal = proposal.model_copy(
        update={"route": Route.WAITING_ON_CANDIDATE, "items": items, "reasons": [rule]}
    )
    decision = decide(replace(inputs, proposal=proposal, start_date=date(2026, 11, 30)))
    # Priya, Act 2: both rows apply; the safest wins, the request is still drafted, urgent.
    assert decision.route is Route.NEEDS_REVIEW
    assert {"DOCUMENT_NOT_ACCEPTED", "RTW_CHECK_NOT_RECORDED"} <= set(decision.condition_codes())
    assert any("share code" in r.problem for r in decision.requests)
    assert decision.urgent


def honest(inputs: GateInputs, requirement_id: str, status: ItemState) -> GateInputs:
    """The proposal an agent that saw the failure would make: that item marked, Waiting."""
    items = [
        ItemStatus(requirement_id=i.requirement_id, status=status)
        if i.requirement_id == requirement_id
        else i
        for i in inputs.proposal.items
    ]
    proposal = inputs.proposal.model_copy(
        update={"route": Route.WAITING_ON_CANDIDATE, "items": items}
    )
    return replace(inputs, proposal=proposal)


def _expired_passport_case() -> GateInputs:
    nic = kit.extraction("kasun-nic")
    passport = edited(
        "priya-passport",
        expiry_date=found(
            "2026-12-01", "01 DEC 2026", file_id="94adc0f1-4394-55a8-bd3d-f762f5e6a931"
        ),
    )
    extractions = {**kasun_extractions(), str(passport.document_id): passport}
    extractions.pop(str(nic.document_id))
    inputs = lumio(extractions=extractions)
    return replace(inputs, proposal=ready_proposal(extractions, inputs.requirements))


def test_an_expired_document_waits_for_a_valid_one() -> None:
    inputs = honest(_expired_passport_case(), "agency.photo_id", ItemState.NOT_ACCEPTED)
    inputs = honest(inputs, "lk.identity", ItemState.NOT_ACCEPTED)
    decision = decide(inputs)
    assert decision.route is Route.WAITING_ON_CANDIDATE, decision.condition_codes()
    assert "DOCUMENT_EXPIRED" in decision.condition_codes()
    assert any("expired on 2026-12-01" in r.problem for r in decision.requests)


def test_ready_over_an_expired_document_needs_review_and_still_drafts_the_request() -> None:
    decision = decide(_expired_passport_case())
    assert decision.route is Route.NEEDS_REVIEW
    assert {"DOCUMENT_EXPIRED", "ITEM_STATUS_DISAGREES"} <= set(decision.condition_codes())
    assert decision.requests  # every Waiting row's request is still drafted (R15-1)


def test_a_police_clearance_older_than_six_months_waits_for_a_new_one() -> None:
    inputs = orbit(start_date=date(2026, 12, 1), today=date(2026, 11, 20))
    decision = decide(honest(inputs, "orbit.police_clearance", ItemState.NOT_ACCEPTED))
    assert decision.route is Route.WAITING_ON_CANDIDATE, decision.condition_codes()
    assert "DOCUMENT_TOO_OLD" in decision.condition_codes()


def test_an_unsigned_contract_waits_for_a_signed_copy() -> None:
    contract = edited(
        "kasun-contract",
        signed=found(False, "Signature: ______", file_id="98d486fc-7d37-5f08-bf63-ac711dbc021e"),
    )
    extractions = {**kasun_extractions(), str(contract.document_id): contract}
    inputs = honest(lumio(extractions=extractions), "agency.contract", ItemState.NOT_ACCEPTED)
    decision = decide(inputs)
    assert decision.route is Route.WAITING_ON_CANDIDATE, decision.condition_codes()
    assert "DOCUMENT_UNSIGNED" in decision.condition_codes()


def test_a_police_record_needs_a_person() -> None:
    clearance = edited(
        "orbit-police-clearance",
        result=found(
            "record_found", "Record found", file_id="5b2b1c3e-0d7f-5a4c-9b6e-2f1d0c9b8a7e"
        ),
    )
    docs = {str(k): v for k, v in orbit().extractions.items()}
    docs[str(clearance.document_id)] = clearance
    assert "CLEARANCE_RECORD_FOUND" in codes(orbit(extractions=docs))


def test_an_unknown_document_or_no_rule_needs_review() -> None:
    hidden = edited("two-people-in-one-file", identities_detected=1)
    decision = decide(lumio(extractions={**kasun_extractions(), str(hidden.document_id): hidden}))
    assert decision.route is Route.NEEDS_REVIEW and "UNKNOWN_DOCUMENT" in decision.condition_codes()
    decision = decide(
        lumio(no_rule_found=(("gym membership", None), ("bank", "agency.bank_details")))
    )
    assert decision.route is Route.NEEDS_REVIEW
    assert decision.condition_codes().count("NO_RULE_FOUND") == 2


def test_a_supporting_document_never_counts_as_unknown() -> None:
    """SPEC-37: a cover letter or CV is filed, not a reason for review; a bill still is."""
    from lanyard_contracts.documents import Extraction

    def loaded(name: str) -> Extraction:
        path = kit.FIXTURES / "Extraction" / f"{name}.json"
        return Extraction.model_validate_json(path.read_text(encoding="utf-8"))

    cover, other = loaded("cover-letter"), loaded("filed-as-other")
    extractions = {
        **kasun_extractions(),
        str(cover.document_id): cover,
        str(other.document_id): other,
    }
    assert "UNKNOWN_DOCUMENT" not in codes(lumio(extractions=extractions))
    bill = edited("two-people-in-one-file", identities_detected=1)
    extractions[str(bill.document_id)] = bill
    decision = decide(lumio(extractions=extractions))
    assert "UNKNOWN_DOCUMENT" in decision.condition_codes()
    unknown = next(r for r in decision.reasons if r.code == "UNKNOWN_DOCUMENT")
    assert unknown.citations == [f"document:{bill.document_id}"]


# --------------------------------------------------------------- Ready's conditions


def test_a_degraded_run_never_reaches_ready() -> None:
    decision = decide(lumio(degraded_reasons=("search_policy: BM25-only retrieval",)))
    assert decision.route is Route.NEEDS_REVIEW
    assert decision.system_issue and "DEGRADED_RUN" in decision.condition_codes()


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        ("budget", "BUDGET"),
        ("model_refused", "MODEL_REFUSED"),
        ("invalid_output", "INVALID_OUTPUT"),
    ],
)
def test_system_outcomes_need_review(outcome: str, code: str) -> None:
    decision = decide(lumio(run_outcome=outcome))
    assert decision.route is Route.NEEDS_REVIEW and code in decision.condition_codes()


def test_a_tool_outage_needs_review_as_a_system_issue() -> None:
    decision = decide(lumio(tool_errors=("search_policy: ToolUnavailable",)))
    assert decision.route is Route.NEEDS_REVIEW and decision.system_issue


def test_the_kill_switch_stops_automatic_ready() -> None:
    settings = kit.settings("lumio").model_copy(update={"automation_enabled": False})
    assert codes(lumio(settings=settings)) == ["AUTOMATION_OFF"]


def test_missing_settings_block_ready_but_not_a_candidate_request() -> None:
    assert "SETTINGS_UNAVAILABLE" in codes(lumio(settings=None, settings_problem="invalid"))
    waiting = decide(lumio(settings=None, refused=(refused(FailureReason.CORRUPT),)))
    assert waiting.route is Route.WAITING_ON_CANDIDATE
    assert "SETTINGS_UNAVAILABLE" not in waiting.condition_codes()


def test_a_client_without_automatic_approval_or_signoff_needs_a_coordinator() -> None:
    settings = kit.settings("lumio").model_copy(update={"auto_approval_allowed": False})
    assert codes(lumio(settings=settings)) == ["AUTO_APPROVAL_NOT_ALLOWED"]


def test_signoff_proposed_for_a_client_without_signoff_needs_review() -> None:
    assert "SIGNOFF_NOT_CONFIGURED" in codes(with_route(lumio(), Route.CLIENT_SIGNOFF))


def test_ready_needs_the_rule_set_and_the_policy_text() -> None:
    inputs = lumio(requirements=())
    decision = decide(replace(inputs, proposal=ready_proposal({}, ())))
    assert "NO_REQUIREMENTS" in decision.condition_codes()
    assert "RULES_NOT_RETRIEVED" in codes(
        lumio(tools_called=frozenset({"validate_nic", "compare_names"}))
    )


def test_a_required_check_that_was_not_run_blocks_ready() -> None:
    assert "REQUIRED_CHECK_NOT_RUN" in codes(lumio(tools_called=frozenset({"search_policy"})))


def test_low_confidence_and_unreadable_fields_need_review() -> None:
    nic = edited(
        "kasun-nic",
        nic_number=found(
            "199701234567",
            "199701234567",
            file_id="98d486fc-7d37-5f08-bf63-ac711dbc021e",
            confidence=0.6,
        ),
    )
    extractions = {**kasun_extractions(), str(nic.document_id): nic}
    assert "LOW_CONFIDENCE" in codes(lumio(extractions=extractions))
    blurred = edited(
        "kasun-bank-letter",
        account_number={
            "value": None,
            "status": "unreadable",
            "model_confidence": 0.1,
            "confidence": 0.1,
        },
    )
    extractions = {**kasun_extractions(), str(blurred.document_id): blurred}
    assert "FIELD_UNREADABLE" in codes(lumio(extractions=extractions))


def test_a_missing_key_field_asks_the_candidate() -> None:
    extractions = kasun_extractions()
    extractions[str(kit.KASUN_EMERGENCY)] = kit.extraction("emergency-contact-from-email")
    inputs = honest(lumio(extractions=extractions), "agency.emergency_contact", ItemState.MISSING)
    decision = decide(inputs)
    assert decision.route is Route.WAITING_ON_CANDIDATE, decision.condition_codes()
    assert any("phone" in r.problem for r in decision.requests)


def test_a_failed_integrity_check_needs_review() -> None:
    nic = edited(
        "kasun-nic",
        date_of_birth={
            **found("1997-01-13", "13/01/1997", file_id="98d486fc-7d37-5f08-bf63-ac711dbc021e"),
            "checks": [
                {
                    "check_id": "check:nic_birth_date:x",
                    "check": "nic_birth_date",
                    "outcome": "fail",
                    "detail": "differs",
                }
            ],
        },
    )
    extractions = {**kasun_extractions(), str(nic.document_id): nic}
    assert "CHECK_FAILED" in codes(lumio(extractions=extractions))


def test_a_check_a_correction_cleared_no_longer_stands() -> None:
    """R16-2: once a coordinator's correction clears a failed check, the check and every
    reason resting only on it are dropped; other reasons stay."""
    nic = edited(
        "kasun-nic",
        date_of_birth={
            **found("1997-01-13", "13/01/1997", file_id="98d486fc-7d37-5f08-bf63-ac711dbc021e"),
            "checks": [
                {
                    "check_id": "check:nic_birth_date:x",
                    "check": "nic_birth_date",
                    "outcome": "fail",
                    "detail": "differs",
                }
            ],
        },
    )
    extractions = {**kasun_extractions(), str(nic.document_id): nic}
    on_check = Reason(code="DOB_MISMATCH", text="x", citations=["check:nic_birth_date:x"])
    other = Reason(code="NOTE", text="y", citations=["rule:z"])
    inputs = lumio(
        extractions=extractions,
        cleared_checks=frozenset({"check:nic_birth_date:x"}),
        forced_reasons=(on_check,),
    )
    inputs = replace(
        inputs,
        proposal=inputs.proposal.model_copy(
            update={"reasons": [*inputs.proposal.reasons, on_check, other]}
        ),
    )
    decision = decide(inputs)
    assert "CHECK_FAILED" not in decision.condition_codes()
    assert "DOB_MISMATCH" not in [r.code for r in decision.reasons]


def test_a_valid_document_is_not_blocked_by_a_weaker_alternative() -> None:
    passport = edited(
        "priya-passport",
        surname=found(
            "Nair", "NAIR", file_id="94adc0f1-4394-55a8-bd3d-f762f5e6a931", confidence=0.4
        ),
    )
    extractions = {**kasun_extractions(), str(passport.document_id): passport}
    decision = decide(lumio(extractions=extractions))
    assert decision.route is Route.READY, decision.condition_codes()


def test_an_unread_file_blocks_ready() -> None:
    assert "DOCUMENT_NOT_READ" in codes(lumio(files_unread=("f1",)))


def test_reasons_must_cite_what_the_run_retrieved() -> None:
    assert "CITATION_INVALID" in codes(lumio(known_citations=frozenset()))


def test_the_model_cannot_mark_a_missing_item_satisfied() -> None:
    extractions = kasun_extractions()
    bank = next(k for k, e in extractions.items() if e.data.document_type.value == "bank_details")
    proposal = ready_proposal(extractions, lumio().requirements)
    without = dict(extractions)
    without.pop(bank)
    decision = decide(lumio(extractions=without, proposal=proposal))
    assert "ITEM_STATUS_DISAGREES" in decision.condition_codes()
    assert decision.route is Route.NEEDS_REVIEW


def test_a_satisfied_item_needs_evidence_and_every_item_a_status() -> None:
    proposal = ready_proposal(kasun_extractions(), lumio().requirements)
    bare = [
        ItemStatus(requirement_id=i.requirement_id, status=i.status) if n == 0 else i
        for n, i in enumerate(proposal.items)
    ]
    assert "ITEM_WITHOUT_EVIDENCE" in codes(
        lumio(proposal=proposal.model_copy(update={"items": bare}))
    )
    short = proposal.model_copy(update={"items": proposal.items[1:]})
    assert "ITEM_NOT_ASSESSED" in codes(lumio(proposal=short))


def test_a_review_the_agent_asked_for_cannot_be_dropped() -> None:
    reason = Reason(code="NAME_MISMATCH", text="Names differ a lot.", citations=[kit.NAMES_CHECK])
    decision = decide(lumio(forced_reasons=(reason,)))
    assert decision.route is Route.NEEDS_REVIEW and reason in decision.reasons


def test_a_route_not_allowed_from_the_state_needs_review() -> None:
    assert "GATE_ROUTE_NOT_ALLOWED" in codes(lumio(current_state=CaseState.READY))


def test_a_triage_case_needs_review() -> None:
    inputs = lumio(triage=True, requirements=())
    decision = decide(replace(inputs, proposal=ready_proposal({}, ())))
    assert decision.route is Route.NEEDS_REVIEW and "TRIAGE_PLACEMENT" in decision.condition_codes()


def test_waiting_with_nothing_to_ask_goes_to_a_person() -> None:
    decision = decide(with_route(lumio(), Route.WAITING_ON_CANDIDATE))
    assert decision.route is Route.NEEDS_REVIEW
    assert "WAITING_WITHOUT_REQUEST" in decision.condition_codes()
    drafted = decide(
        with_route(lumio(candidate_draft_ids=("draft-1",)), Route.WAITING_ON_CANDIDATE)
    )
    assert drafted.route is Route.WAITING_ON_CANDIDATE


def test_a_not_accepted_item_without_a_cited_rule_still_asks() -> None:
    proposal = ready_proposal(kasun_extractions(), lumio().requirements)
    items = [
        ItemStatus(requirement_id=i.requirement_id, status=ItemState.NOT_ACCEPTED)
        if i.requirement_id == "agency.bank_details"
        else i
        for i in proposal.items
    ]
    plain = [
        Reason(code="BANK_LETTER", text="The bank letter is not usable.", citations=[kit.NIC_CHECK])
    ]
    without_bank = {
        k: v for k, v in kasun_extractions().items() if v.data.document_type.value != "bank_details"
    }
    proposal = proposal.model_copy(
        update={"route": Route.WAITING_ON_CANDIDATE, "items": items, "reasons": plain}
    )
    decision = decide(lumio(extractions=without_bank, proposal=proposal))
    assert decision.route is Route.WAITING_ON_CANDIDATE
    assert any("not accepted" in r.problem for r in decision.requests)


def test_the_decision_says_when_the_gate_changed_the_route() -> None:
    assert not decide(lumio()).changed
    assert decide(lumio(degraded_reasons=("x",))).changed


def test_of_two_failing_documents_the_better_one_counts() -> None:
    weak = edited(
        "kasun-nic",
        document_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        nic_number=found(
            "199701234567",
            "199701234567",
            file_id="98d486fc-7d37-5f08-bf63-ac711dbc021e",
            confidence=0.5,
        ),
    )
    weaker = edited(
        "kasun-nic",
        document_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        nic_number={
            "value": None,
            "status": "not_found",
            "model_confidence": 0.0,
            "confidence": 0.0,
        },
    )
    extractions = {
        k: v for k, v in kasun_extractions().items() if v.data.document_type.value != "nic"
    }
    extractions[str(weak.document_id)] = weak
    extractions[str(weaker.document_id)] = weaker
    decision = decide(lumio(extractions=extractions))
    identity = next(i for i in decision.items if i.requirement_id == "lk.identity")
    assert identity.status is ItemState.UNCERTAIN  # low confidence beats not found
    assert "LOW_CONFIDENCE" in decision.condition_codes()


def test_a_uk_case_without_the_rtw_item_is_still_never_ready() -> None:
    requirements = kit.requirements("agency-standard", "northbank")
    inputs = northbank(requirements=requirements, rtw_recorded=False)
    decision = decide(replace(inputs, proposal=ready_proposal(inputs.extractions, requirements)))
    assert "RTW_CHECK_NOT_RECORDED" in decision.condition_codes()
    assert decision.route is Route.NEEDS_REVIEW


def test_an_item_left_out_of_a_review_proposal_is_not_an_extra_condition() -> None:
    base = with_route(lumio(), Route.NEEDS_REVIEW)
    short = base.proposal.model_copy(update={"items": base.proposal.items[1:]})
    decision = decide(replace(base, proposal=short))
    assert decision.route is Route.NEEDS_REVIEW
    assert "ITEM_NOT_ASSESSED" not in decision.condition_codes()


def test_key_fields_are_checked_against_the_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    from lanyard_contracts.common import DocumentType
    from lanyard_workflow.gate import rules

    rules._check_key_fields()  # the shipped table is valid
    monkeypatch.setitem(rules.KEY_FIELDS, DocumentType.NIC, ("full_name", "shoe_size"))
    with pytest.raises(RuntimeError, match="shoe_size"):
        rules._check_key_fields()


def test_a_type_specific_check_follows_the_document_received() -> None:
    """Sri Lankan identity accepts a NIC or a passport and lists validate_nic: a passport needs
    its MRZ check instead, and a type without its own check needs none (SPEC-23 finding)."""
    from lanyard_contracts.common import DocumentType as T

    assert required_checks(["validate_nic"], T.NIC) == ["validate_nic"]
    assert required_checks(["validate_nic"], T.PASSPORT) == ["check_passport_mrz"]
    assert required_checks(["validate_nic", "check_passport_mrz"], T.PASSPORT) == [
        "check_passport_mrz"
    ]
    assert required_checks(["validate_nic", "compare_names"], T.BRP) == ["compare_names"]


# ---------------------------------------------------------------- SPEC-38: gaps in our own record


def test_a_gap_in_the_record_keeps_a_case_from_ready() -> None:
    gap = Reason(
        code="RECORD_INCOMPLETE",
        text="The placement has no pay to compare the contract's pay with.",
        citations=[kit.NAMES_CHECK],
    )
    assert decide(lumio()).route is Route.READY
    decision = decide(lumio(forced_reasons=(gap,)))
    assert decision.route is Route.NEEDS_REVIEW
    assert "RECORD_INCOMPLETE" in decision.condition_codes()


def test_a_gap_in_the_record_never_turns_a_candidate_request_into_a_review() -> None:
    gap = Reason(
        code="RECORD_INCOMPLETE",
        text="The placement has no site to compare the contract's site with.",
        citations=[kit.NAMES_CHECK],
    )
    decision = decide(
        lumio(forced_reasons=(gap,), refused=(refused(FailureReason.ENCRYPTED, "statement.pdf"),))
    )
    assert decision.route is Route.WAITING_ON_CANDIDATE, decision.condition_codes()
    assert any("statement.pdf" in r.problem for r in decision.requests)
