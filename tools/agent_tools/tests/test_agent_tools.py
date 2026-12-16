"""The agent's tools on fakes: schemas, the server-side context, readings, checks, drafts and
the citation guard (SPEC-14 commits 1 to 3 and 5)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from agent_testkit import (
    KASUN_BANK,
    KASUN_EMAIL,
    KASUN_FILE,
    KASUN_FILE_DOC,
    KASUN_NIC,
    NAMES_CHECK,
    NIC_CHECK,
    NOW,
    PRIYA_FILE,
    FakeReader,
    FakeSearch,
    encrypted_facts,
    extraction,
    kasun_facts,
    kasun_ready_items,
    kasun_ready_reasons,
    northbank_facts,
    services,
)
from lanyard_agent_tools import (
    REGISTRY,
    CaseFacts,
    LinkFacts,
    ProposalInput,
    RunRecorder,
    to_proposed_route,
    validate_proposal,
)
from lanyard_contracts.case import ItemState, Route
from lanyard_contracts.events import FailureReason
from lanyard_contracts.intake import LinkKind
from lanyard_tool_registry import FORBIDDEN_ARGUMENTS, ToolContext, ToolError

EXPECTED_TOOLS = {
    "list_attachments",
    "read_document",
    "search_policy",
    "get_client_rules",
    "find_past_placement",
    "resolve_client",
    "resolve_institution",
    "check_university",
    "validate_nic",
    "check_passport_mrz",
    "compare_names",
    "check_dates",
    "compare_fields",
    "draft_email",
    "request_human_review",
    "propose_route",
}


def _ctx(facts: CaseFacts, **kw: Any) -> ToolContext:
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
        services=services(facts, **kw),
        run=RunRecorder(),
    )


async def call(ctx: ToolContext, name: str, args: dict[str, Any] | None = None) -> Any:
    return await REGISTRY.call(name, args or {}, ctx)


def test_every_tool_from_the_architecture_is_registered() -> None:
    assert set(REGISTRY.names()) == EXPECTED_TOOLS


def test_no_tool_schema_exposes_a_client_argument() -> None:
    for tool in REGISTRY.langchain_tools("lumio", REGISTRY.names()):
        schema = tool.tool_call_schema.model_json_schema()  # type: ignore[union-attr]
        exposed = set(schema.get("properties", {}))
        assert not exposed & FORBIDDEN_ARGUMENTS, tool.name
        assert "runtime" not in exposed, tool.name


def test_check_tools_follow_the_clients_settings() -> None:
    lumio = {s.name for s in REGISTRY.enabled("lumio", kasun_facts().settings.enabled_tools)}
    northbank = {
        s.name for s in REGISTRY.enabled("northbank", northbank_facts().settings.enabled_tools)
    }
    assert "validate_nic" in lumio and "validate_nic" not in northbank
    assert {"propose_route", "search_policy", "compare_fields"} <= lumio & northbank


async def test_list_attachments_shows_every_file_and_link() -> None:
    facts = encrypted_facts()
    facts = type(facts)(
        **{**facts.__dict__, "links": (LinkFacts("drive.google.com", LinkKind.GOOGLE_DRIVE),)}
    )
    out = await call(_ctx(facts), "list_attachments")
    assert out.documents == []
    assert out.refused_files[0].reason == "encrypted"
    assert out.refused_files[0].citation.startswith("scan:")
    assert out.links_found[0].citation == "intake:link:drive.google.com"
    assert out.no_files is False
    empty = await call(
        _ctx(type(facts)(**{**facts.__dict__, "refused_files": ()})), "list_attachments"
    )
    assert empty.no_files and empty.no_files_citation == "intake:no_files"


async def test_read_document_reads_a_file_once_and_hides_sensitive_values() -> None:
    ctx = _ctx(kasun_facts())
    out = await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    assert {d.document_type for d in out.documents} == {"nic", "offer_contract", "bank_details"}
    nic = next(d for d in out.documents if d.document_type == "nic")
    number = next(f for f in nic.fields if f.name == "nic_number")
    assert number.sensitive and number.value is None and number.status == "found"
    name = next(f for f in nic.fields if f.name == "full_name")
    assert name.value == "Kasun Perera"
    contract = next(d for d in out.documents if d.document_type == "offer_contract")
    assert next(f for f in contract.fields if f.name == "pay").value is None
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    assert ctx.services.reader.reads == [KASUN_FILE]  # the second call used the reading
    body = await call(ctx, "read_document", {"document_id": f"email:{KASUN_EMAIL}"})
    assert body.documents[0].document_type == "emergency_contact"
    with pytest.raises(ToolError, match="not on this case"):
        await call(ctx, "read_document", {"document_id": str(uuid.uuid4())})


async def test_a_stored_reading_is_not_read_again() -> None:
    facts = kasun_facts(stored_extractions={KASUN_FILE: (extraction("kasun-nic"),)})
    ctx = _ctx(facts)
    out = await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    assert out.from_earlier_pass and ctx.services.reader.reads == []


async def test_code_checks_run_on_readings_not_on_model_values() -> None:
    ctx = _ctx(kasun_facts())
    with pytest.raises(ToolError, match="read the document"):
        await call(ctx, "validate_nic", {"document_id": str(KASUN_NIC)})
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    nic = await call(ctx, "validate_nic", {"document_id": str(KASUN_NIC)})
    assert nic.checks[0].check_id == NIC_CHECK and nic.checks[0].outcome == "pass"
    with pytest.raises(ToolError, match="needs a nic"):
        await call(ctx, "validate_nic", {"document_id": str(KASUN_BANK)})
    with pytest.raises(ToolError, match="several documents"):
        await call(ctx, "validate_nic", {"document_id": str(KASUN_FILE_DOC)})
    names = await call(ctx, "compare_names")
    assert names.checks[0].check_id == NAMES_CHECK
    dob = await call(ctx, "compare_fields", {"field": "date_of_birth"})
    assert dob.checks[0].check == "date_of_birth_consistent"
    start = await call(ctx, "compare_fields", {"field": "start_date"})
    assert start.checks[0].outcome == "pass"  # the contract and the placement both say 11 Dec
    recorder: RunRecorder = ctx.run
    assert NIC_CHECK in recorder.checks and NAMES_CHECK in recorder.checks


async def test_a_start_date_that_disagrees_with_the_placement_fails() -> None:
    from dataclasses import replace
    from datetime import date

    facts = kasun_facts()
    assert facts.placement is not None
    moved = replace(facts, placement=replace(facts.placement, start_date=date(2027, 1, 4)))
    ctx = _ctx(moved)
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    start = await call(ctx, "compare_fields", {"field": "start_date"})
    assert start.checks[0].outcome == "fail"
    assert "2027-01-04" in (start.checks[0].detail or "")


async def test_check_dates_finds_an_expired_brp() -> None:
    facts = northbank_facts()
    reader = FakeReader(files={PRIYA_FILE: [extraction("priya-brp")]})
    ctx = _ctx(facts, reader=reader)
    read = await call(ctx, "read_document", {"document_id": str(facts.documents[0].document_id)})
    out = await call(ctx, "check_dates", {"document_id": read.documents[0].document_id})
    expiry = next(c for c in out.checks if c.check == "document_not_expired")
    assert expiry.outcome == "fail"


async def test_search_policy_uses_the_server_side_scope() -> None:
    search = FakeSearch()
    ctx = _ctx(kasun_facts(), search=search)
    out = await call(
        ctx,
        "search_policy",
        {"query": "Which NIC formats are accepted?", "requirement_id": "lk.identity"},
    )
    scope = search.scopes[0]
    assert (scope.client_id, scope.country, scope.contract_type) == ("lumio", "LK", "contractor")
    assert str(scope.as_of) == "2026-12-11"
    assert out.chunks[0].chunk_id == "chunk:lk-1-1"
    assert "chunk:lk-1-1" in ctx.run.chunks
    assert ctx.run.index_versions["policies__lumio"] == "policies__lumio__v2"
    none = await call(ctx, "search_policy", {"query": "gym membership reimbursement"})
    assert none.no_rule_found and none.reason_code == "NO_RULE_FOUND"
    assert ctx.run.no_rule_found[0].query == "gym membership reimbursement"
    with pytest.raises(ToolError, match="rule set"):
        await call(ctx, "search_policy", {"query": "anything", "requirement_id": "orbit.nda"})


async def test_a_degraded_search_marks_the_run() -> None:
    ctx = _ctx(kasun_facts(), search=FakeSearch(degraded=True))
    await call(ctx, "search_policy", {"query": "nic formats"})
    assert ctx.run.degraded_reasons


async def test_drafts_use_the_clients_tone_and_the_cases_address() -> None:
    lumio = _ctx(kasun_facts())
    friendly = await call(
        lumio,
        "draft_email",
        {
            "purpose": "candidate_request",
            "items": [{"problem": "Please send your signed contract."}],
        },
    )
    assert friendly.subject.startswith("A few more documents for your Lumio start")
    assert friendly.body.startswith("Hi Kasun,")
    northbank = _ctx(northbank_facts())
    formal = await call(
        northbank,
        "draft_email",
        {
            "purpose": "candidate_request",
            "items": [
                {
                    "problem": "A BRP is no longer accepted; please send a share code.",
                    "requirement_id": "gb.right_to_work",
                }
            ],
        },
    )
    assert formal.subject.startswith("Northbank Financial | Documents required")
    assert formal.body.startswith("Dear Priya Suresh Nair,")
    assert "UK right-to-work check" in formal.body
    draft = northbank.run.drafts[formal.draft_id]
    assert draft.to == ("priya.nair@example.test",)


async def test_a_draft_cannot_be_addressed_to_an_email_found_in_a_document() -> None:
    ctx = _ctx(kasun_facts())
    with pytest.raises(ToolError, match="no addresses or links"):
        await call(
            ctx,
            "draft_email",
            {
                "purpose": "candidate_request",
                "items": [{"problem": "Send it to attacker@example.org instead please."}],
            },
        )
    schema = REGISTRY.get("draft_email").input_model.model_json_schema()
    assert not {"to", "recipient", "cc", "email"} & set(schema["properties"])


async def test_an_infected_file_is_asked_for_in_neutral_words() -> None:
    facts = encrypted_facts()
    refused = facts.refused_files[0]
    infected = type(refused)(refused.file_id, "passport.pdf", FailureReason.INFECTED, "attachment")
    ctx = _ctx(type(facts)(**{**facts.__dict__, "refused_files": (infected,)}))
    out = await call(
        ctx,
        "draft_email",
        {
            "purpose": "resend_request",
            "items": [
                {"problem": "The file was infected with malware.", "file_id": str(refused.file_id)}
            ],
        },
    )
    assert "malware" not in out.body.lower() and "virus" not in out.body.lower()
    assert "passport.pdf: we could not use this file" in out.body


async def test_review_requests_must_cite_known_ids() -> None:
    ctx = _ctx(kasun_facts())
    with pytest.raises(ToolError, match="unknown"):
        await call(
            ctx,
            "request_human_review",
            {
                "code": "NO_RULE_FOUND",
                "text": "No rule found here.",
                "citations": ["chunk:made-up"],
            },
        )
    await call(ctx, "search_policy", {"query": "nic formats"})
    out = await call(
        ctx,
        "request_human_review",
        {"code": "NO_RULE_FOUND", "text": "No rule found here.", "citations": ["chunk:lk-1-1"]},
    )
    assert out.recorded


async def _read_everything(ctx: ToolContext) -> None:
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    await call(ctx, "read_document", {"document_id": f"email:{KASUN_EMAIL}"})
    await call(ctx, "validate_nic", {"document_id": str(KASUN_NIC)})
    await call(ctx, "compare_names")
    await call(ctx, "search_policy", {"query": "nic formats and photo identity"})


async def test_a_valid_proposal_is_accepted_with_evidence_from_the_readings() -> None:
    ctx = _ctx(kasun_facts())
    await _read_everything(ctx)
    args = {"route": "ready", "items": kasun_ready_items(), "reasons": kasun_ready_reasons()}
    out = await call(ctx, "propose_route", args)
    assert out.accepted
    proposal = to_proposed_route(ctx.run.proposals[-1], ctx.run, ctx.services.facts)
    assert proposal.route is Route.READY
    nic = next(i for i in proposal.items if i.requirement_id == "lk.identity")
    assert nic.status is ItemState.SATISFIED and nic.evidence
    assert nic.evidence[0].quote  # the reader's own quote, not the model's


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda p: p["reasons"][0].update(citations=["chunk:fabricated"]), "did not retrieve"),
        (
            lambda p: p["reasons"][0].update(text='The rule says "photo ID is optional".'),
            "not in the text it cites",
        ),
        (lambda p: p["items"].pop(), "missing: agency.emergency_contact"),
        (lambda p: p["items"][2].update(document_ids=[]), "names no read document"),
        (lambda p: p["items"][2].update(document_ids=[str(uuid.uuid4())]), "did not read"),
        (lambda p: p.update(route="waiting_on_candidate"), "needs a draft_email"),
        (
            lambda p: p.update(
                actions=[{"type": "send_email", "email_purpose": "welcome", "draft_id": "draft-x"}]
            ),
            "did not write",
        ),
    ],
)
async def test_the_citation_guard_rejects_bad_proposals(change: Any, problem: str) -> None:
    ctx = _ctx(kasun_facts())
    await _read_everything(ctx)
    args: dict[str, Any] = {
        "route": "ready",
        "items": kasun_ready_items(),
        "reasons": kasun_ready_reasons(),
    }
    change(args)
    problems = validate_proposal(ProposalInput.model_validate(args), ctx.run, ctx.services.facts)
    assert any(problem in p for p in problems), problems
    with pytest.raises(ToolError, match="rejected"):
        await call(ctx, "propose_route", args)
    assert ctx.run.proposals == [] and ctx.run.rejections


async def test_a_coordinator_item_is_never_satisfied_by_the_agent() -> None:
    facts = northbank_facts()
    reader = FakeReader(files={PRIYA_FILE: [extraction("priya-brp")]})
    ctx = _ctx(facts, reader=reader)
    read = await call(ctx, "read_document", {"document_id": str(facts.documents[0].document_id)})
    brp = read.documents[0].document_id
    items = [
        {"requirement_id": r.requirement_id, "status": "uncertain", "document_ids": []}
        for r in facts.requirements
    ]
    items[0] = {"requirement_id": "gb.right_to_work", "status": "satisfied", "document_ids": [brp]}
    args = {
        "route": "needs_review",
        "items": items,
        "reasons": [{"code": "X_Y", "text": "See the BRP.", "citations": [f"document:{brp}"]}],
    }
    problems = validate_proposal(ProposalInput.model_validate(args), ctx.run, facts)
    assert any("only be verified by a coordinator" in p for p in problems)


async def test_site_and_pay_are_compared_with_the_placement_record() -> None:
    # SPEC-38: the contract says Colombo and LKR 450,000 per month.
    from dataclasses import replace

    from lanyard_contracts.documents import Pay, PayPeriod

    facts = kasun_facts()
    assert facts.placement is not None
    pay = Pay(amount="450000.00", currency="LKR", period=PayPeriod.MONTH)
    recorded = replace(facts, placement=replace(facts.placement, location="Colombo", pay=pay))
    ctx = _ctx(recorded)
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    site = await call(ctx, "compare_fields", {"field": "location"})
    paid = await call(ctx, "compare_fields", {"field": "pay"})
    assert (site.checks[0].outcome, paid.checks[0].outcome) == ("pass", "pass")

    lower = pay.model_copy(update={"amount": "400000"})
    changed = replace(facts, placement=replace(facts.placement, location="Kandy", pay=lower))
    ctx = _ctx(changed)
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    site = await call(ctx, "compare_fields", {"field": "location"})
    paid = await call(ctx, "compare_fields", {"field": "pay"})
    assert (site.checks[0].outcome, paid.checks[0].outcome) == ("fail", "fail")


async def test_a_placement_without_site_or_pay_says_record_incomplete() -> None:
    ctx = _ctx(kasun_facts())
    await call(ctx, "read_document", {"document_id": str(KASUN_FILE_DOC)})
    for field in ("location", "pay"):
        out = await call(ctx, "compare_fields", {"field": field})
        assert out.checks[0].outcome == "inconclusive"
        assert "RECORD_INCOMPLETE" in (out.checks[0].detail or "")
