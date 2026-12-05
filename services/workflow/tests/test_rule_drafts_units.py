"""SPEC-36 in code, with no database and no model: periods, the checks on a proposed requirement,
the diff, the boundary backtest, the synthetic readings and the saved-unchanged score."""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest
from lanyard_contracts.common import ContractType, DocumentType
from lanyard_contracts.documents import ExtractedField, FieldStatus
from lanyard_contracts.rule_drafts import (
    AgeConversion,
    BacktestOutcome,
    BoundaryKind,
    BoundaryRow,
    DraftCitation,
    DraftRequirement,
    RequirementChange,
    RuleSetDraft,
)
from lanyard_contracts.settings import Requirement, RuleLayer
from lanyard_workflow.rule_drafts import synthetic
from lanyard_workflow.rule_drafts.backtest import boundary, policy_numbers
from lanyard_workflow.rule_drafts.consumer import accepted_share
from lanyard_workflow.rule_drafts.diff import diff, proposed_client_layer
from lanyard_workflow.rule_drafts.layers import Layer, RulesInForce
from lanyard_workflow.rule_drafts.periods import matching_period, periods_in
from lanyard_workflow.rule_drafts.sources import Chunk, PolicySources, SelectedDocument
from lanyard_workflow.rule_drafts.synthetic import WATERMARK, reading
from lanyard_workflow.rule_drafts.validation import (
    CitedQuote,
    DraftBook,
    Outcome,
    Proposal,
    check_proposal,
)

TODAY = date(2026, 12, 4)
DOC = str(uuid.uuid4())

POLICE = (
    "Every placement needs a police clearance certificate issued within 3 months of the "
    "start date. An older certificate is not accepted."
)
MEDICAL = "Contractors provide a medical fitness certificate before their first shift."
BANK = "Bank details may follow by day 30 after the start date."
PASSPORT = "Harbour accepts only a valid passport as photo identification."


def sources() -> PolicySources:
    found = PolicySources(
        documents=(
            SelectedDocument(DOC, "Harbour Health onboarding policy", "2.0", TODAY, "policy_x"),
        )
    )
    for index, (clause, text_) in enumerate(
        (
            ("1", "Scope of this policy."),
            ("2.1", POLICE),
            ("2.2", MEDICAL),
            ("2.3", BANK),
            ("2.4", PASSPORT),
        )
    ):
        found.add(
            Chunk(
                tag=f"P{index + 1}",
                chunk_id=f"chunk:{uuid.uuid5(uuid.NAMESPACE_URL, clause)}",
                document_id=DOC,
                title="Harbour Health onboarding policy",
                version="2.0",
                section_path=("2. Requirements", f"{clause} Item"),
                clause=clause,
                page=1,
                chunk_index=index,
                text=text_,
            )
        )
    return found


def req(rid: str, kind: str, **fields: object) -> Requirement:
    return Requirement.model_validate(
        {
            "requirement_id": rid,
            "title": rid.split(".")[-1].replace("_", " "),
            "document_type": kind,
            **fields,
        }
    )


AGENCY = Layer(
    RuleLayer.AGENCY,
    2,
    date(2026, 1, 1),
    (
        req(
            "agency.photo_id",
            "passport",
            conditions={"accepted_types": ["passport", "nic"]},
            required_checks=["compare_names"],
        ),
        req("agency.contract", "offer_contract"),
        req("agency.bank_details", "bank_details"),
        req("agency.police_clearance", "police_clearance", conditions={"max_age_days": 183}),
    ),
)
COUNTRY = Layer(
    RuleLayer.COUNTRY,
    1,
    date(2026, 1, 1),
    (
        req(
            "lk.identity",
            "nic",
            conditions={"accepted_types": ["nic", "passport"]},
            required_checks=["validate_nic"],
        ),
    ),
)


def rules(client: Layer | None = None, *, agency: Layer = AGENCY) -> RulesInForce:
    return RulesInForce(
        client_id="harbour",
        country="LK",
        as_of=TODAY,
        country_layer=COUNTRY,
        agency=agency,
        client=client,
    )


def propose(**fields: object) -> Proposal:
    base: dict[str, object] = {
        "requirement_id": "harbour.police_clearance",
        "title": "Police clearance issued within 3 months",
        "document_type": DocumentType.POLICE_CLEARANCE,
        "citations": (CitedQuote("P2", ("issued within 3 months of the start date",)),),
    }
    base.update(fields)
    return Proposal(**base)  # type: ignore[arg-type]


NO_POLICE = Layer(RuleLayer.AGENCY, 2, TODAY, AGENCY.requirements[:3])
"""The agency layer without its police clearance item."""


def check(
    proposal: Proposal, in_force: RulesInForce | None = None, book: DraftBook | None = None
) -> Outcome:
    return check_proposal(
        proposal,
        client_id="harbour",
        rules=in_force or rules(agency=NO_POLICE),
        sources=sources(),
        book=book or DraftBook(),
    )


# ------------------------------------------------------------------------------- periods


@pytest.mark.parametrize(
    ("text_", "days"),
    [
        ("issued within 3 months of the start", 90),
        ("within the last six months", 183),
        ("no older than 1 year", 365),
        ("within 12 months", 365),
        ("within ninety days", 90),
        ("within 2 weeks", 14),
        ("may arrive by day 14 after the start", 14),
    ],
)
def test_periods_convert_by_the_fixed_table(text_: str, days: int) -> None:
    assert [p.days for p in periods_in(text_)] == [days]


def test_working_days_and_odd_months_are_not_converted() -> None:
    assert [p.days for p in periods_in("within 10 working days or 7 months")] == [None, None]
    assert matching_period(9, ["issued within 3 months"]) is None


# ------------------------------------------------------------------------------ validation


def test_three_months_yields_ninety_days_with_the_conversion_shown() -> None:
    outcome = check(propose(max_age_days=90))
    assert outcome.kind == "accepted"
    assert outcome.requirement is not None
    assert outcome.requirement.requirement.conditions.max_age_days == 90
    assert outcome.requirement.conversions == [
        AgeConversion(field="max_age_days", phrase="3 months", days=90)
    ]
    assert outcome.requirement.citations[0].clause == "2.1"
    assert "3 months = 90 days" in outcome.message


def test_a_number_not_in_the_cited_text_is_refused() -> None:
    outcome = check(propose(max_age_days=9))
    assert outcome.kind == "refused"
    assert "max_age_days 9 is not a period in the cited text" in outcome.message
    assert "3 months = 90 days" in outcome.message


def test_a_quote_that_is_not_in_its_clause_is_refused() -> None:
    outcome = check(
        propose(citations=(CitedQuote("P2", ("issued within 6 months",)),), max_age_days=90)
    )
    assert outcome.kind == "refused"
    assert "is not in P2" in outcome.message
    outcome = check(propose(citations=(CitedQuote("P9", ("anything",)),)))
    assert outcome.kind == "refused"
    assert "P9 is not a passage" in outcome.message


def test_quotes_ignore_case_and_punctuation() -> None:
    outcome = check(
        propose(citations=(CitedQuote("P2", ("ISSUED WITHIN 3 MONTHS, of the start date",)),))
    )
    assert outcome.kind == "accepted"


def test_an_age_limit_on_a_document_with_no_issue_date_is_refused() -> None:
    outcome = check(
        propose(
            requirement_id="harbour.bank_details",
            document_type=DocumentType.BANK_DETAILS,
            max_age_days=30,
            citations=(CitedQuote("P4", ("by day 30",)),),
        )
    )
    assert outcome.kind == "refused"
    assert "the gate counts age from the issue date" in outcome.message


def test_an_unknown_check_is_refused() -> None:
    outcome = check(propose(required_checks=("check_horoscope",)))
    assert outcome.kind == "refused"
    assert "check_dates" in outcome.message


def test_a_draft_that_omits_an_agency_item_is_valid() -> None:
    accepted = check(propose(max_age_days=90))
    assert accepted.requirement is not None
    draft = RuleSetDraft(client_id="harbour", requirements=[accepted.requirement])
    assert [d.requirement.requirement_id for d in draft.requirements] == [
        "harbour.police_clearance"
    ]


def test_a_new_id_for_a_document_an_inherited_item_covers_is_refused() -> None:
    outcome = check(
        propose(
            requirement_id="harbour.passport",
            title="Passport",
            document_type=DocumentType.PASSPORT,
            citations=(CitedQuote("P5", ("only a valid passport",)),),
        )
    )
    assert outcome.kind == "refused"
    assert "agency.photo_id" in outcome.message
    assert "the inherited ID" in outcome.message


def test_tightening_an_inherited_item_reuses_its_id() -> None:
    outcome = check(
        propose(
            requirement_id="agency.photo_id",
            title="Passport",
            document_type=DocumentType.PASSPORT,
            citations=(CitedQuote("P5", ("only a valid passport",)),),
        )
    )
    assert outcome.kind == "accepted"
    assert outcome.requirement is not None
    drafted = outcome.requirement
    assert drafted.tightens is not None
    assert drafted.tightens.layer is RuleLayer.AGENCY
    assert drafted.requirement.required_checks == ["compare_names"]  # kept, not dropped


def test_a_policy_looser_than_an_inherited_rule_is_a_conflict_not_a_requirement() -> None:
    in_force = rules()  # the agency asks for a police clearance under 183 days
    outcome = check(
        propose(
            requirement_id="agency.bank_details",
            title="Bank details",
            document_type=DocumentType.BANK_DETAILS,
            pending_allowed_until_day=30,
            citations=(CitedQuote("P4", ("by day 30 after the start date",)),),
        ),
        in_force,
    )
    assert outcome.kind == "conflict"
    assert outcome.requirement is None
    assert [c.field for c in outcome.conflicts] == ["conditions.pending_allowed_until_day"]
    assert outcome.conflicts[0].layer is RuleLayer.AGENCY
    assert "The agency rule stays" in outcome.conflicts[0].text


def test_an_inherited_age_limit_is_kept_when_silent_and_tightened_when_stated() -> None:
    in_force = rules()
    tighter = check(propose(requirement_id="agency.police_clearance", max_age_days=90), in_force)
    assert tighter.kind == "accepted"
    assert tighter.requirement is not None
    assert tighter.requirement.requirement.conditions.max_age_days == 90
    silent = check(
        propose(
            requirement_id="agency.police_clearance",
            citations=(CitedQuote("P2", ("police clearance certificate",)),),
        ),
        in_force,
    )
    assert silent.kind == "repeats"
    assert silent.repeat is not None
    assert silent.repeat.change is RequirementChange.REPEATS


def test_a_new_requirement_must_reuse_the_clients_own_id_for_the_same_document() -> None:
    own = Layer(RuleLayer.CLIENT, 1, TODAY, (req("harbour.police", "police_clearance"),))
    outcome = check(
        propose(max_age_days=90),
        rules(own, agency=NO_POLICE),
    )
    assert outcome.kind == "refused"
    assert "harbour.police" in outcome.message


def test_contract_scoped_requirements_and_pending_days_come_from_the_text() -> None:
    outcome = check(
        propose(
            requirement_id="harbour.nda",
            title="NDA",
            document_type=DocumentType.SIGNED_NDA,
            contract_types=(ContractType.CONTRACTOR,),
            pending_allowed_until_day=30,
            citations=(CitedQuote("P4", ("may follow by day 30",)),),
        )
    )
    assert outcome.kind == "accepted"
    assert outcome.requirement is not None
    assert outcome.requirement.requirement.contract_types == [ContractType.CONTRACTOR]
    assert outcome.requirement.conversions[0].field == "pending_allowed_until_day"


# ------------------------------------------------------------------------------------ diff


def test_the_diff_shows_added_tightened_kept_and_repeated_items() -> None:
    own = Layer(RuleLayer.CLIENT, 3, TODAY, (req("harbour.nda", "signed_nda"),))
    in_force = rules(own, agency=NO_POLICE)
    book = DraftBook()
    for outcome in (
        check(propose(max_age_days=90), in_force),
        check(
            propose(
                requirement_id="agency.photo_id",
                title="Passport",
                document_type=DocumentType.PASSPORT,
                citations=(CitedQuote("P5", ("only a valid passport",)),),
            ),
            in_force,
        ),
    ):
        assert outcome.requirement is not None, outcome.message
        book.requirements[outcome.requirement.requirement.requirement_id] = outcome.requirement
    repeat = check(
        propose(
            requirement_id="agency.contract",
            title="Signed contract",
            document_type=DocumentType.OFFER_CONTRACT,
            citations=(CitedQuote("P1", ("Scope of this policy",)),),
        ),
        in_force,
    )
    assert repeat.repeat is not None
    book.repeats["agency.contract"] = repeat.repeat
    entries = {d.requirement_id: d for d in diff(book, in_force)}
    assert entries["harbour.police_clearance"].change is RequirementChange.ADDED
    tightened = entries["agency.photo_id"]
    assert tightened.change is RequirementChange.TIGHTENS
    assert tightened.layer is RuleLayer.AGENCY
    assert [f.field for f in tightened.fields] == ["title", "conditions.accepted_types"]
    assert entries["harbour.nda"].change is RequirementChange.KEPT
    assert entries["agency.contract"].change is RequirementChange.REPEATS
    layer = [r.requirement_id for r in proposed_client_layer(book, in_force)]
    assert layer == ["harbour.police_clearance", "agency.photo_id", "harbour.nda"]


# -------------------------------------------------------------------------------- backtest


def _drafted(max_age: int, conversions: list[AgeConversion] | None = None) -> DraftRequirement:
    return DraftRequirement(
        requirement=req(
            "harbour.police_clearance",
            "police_clearance",
            conditions={"max_age_days": max_age},
            required_checks=["check_dates"],
        ),
        citations=[
            DraftCitation(
                chunk_id="chunk:1",
                document_title="Harbour Health onboarding policy",
                document_version="2.0",
                quotes=["issued within 3 months of the start date"],
                text=POLICE,
            )
        ],
        conversions=conversions or [],
    )


def _rows(drafted: DraftRequirement, in_force: RulesInForce | None = None) -> list[BoundaryRow]:
    in_force = in_force or rules(agency=NO_POLICE)
    book = DraftBook(requirements={drafted.requirement.requirement_id: drafted})
    return boundary([drafted], diff(book, in_force), in_force, today=TODAY)


def test_a_ninety_day_police_clearance_is_satisfied_at_89_days_and_not_accepted_at_91() -> None:
    rows = {
        r.kind: r
        for r in _rows(
            _drafted(90, [AgeConversion(field="max_age_days", phrase="3 months", days=90)])
        )
    }
    inside, outside = rows[BoundaryKind.INSIDE_AGE], rows[BoundaryKind.OUTSIDE_AGE]
    assert "89 days" in inside.case
    assert inside.draft is BacktestOutcome.SATISFIED
    assert inside.current is BacktestOutcome.NOT_REQUIRED
    assert "91 days" in outside.case
    assert outside.draft is BacktestOutcome.NOT_ACCEPTED
    assert rows[BoundaryKind.WRONG_TYPE].draft is BacktestOutcome.MISSING
    assert rows[BoundaryKind.MISSING].draft is BacktestOutcome.MISSING
    assert all(r.passed for r in rows.values())


def test_a_mis_drafted_rule_fails_its_row() -> None:
    drafted = _drafted(9)  # "3 months" drafted as 9 days
    assert policy_numbers(drafted) == (90, None)
    rows = {r.kind: r for r in _rows(drafted)}
    assert rows[BoundaryKind.INSIDE_AGE].passed is False
    assert rows[BoundaryKind.INSIDE_AGE].draft is BacktestOutcome.NOT_ACCEPTED


def test_the_current_column_judges_the_rule_in_force() -> None:
    in_force = rules()  # the agency asks for a police clearance under 183 days
    tightened = check(propose(requirement_id="agency.police_clearance", max_age_days=90), in_force)
    assert tightened.requirement is not None
    rows = {r.kind: r for r in _rows(tightened.requirement, in_force)}
    assert rows[BoundaryKind.OUTSIDE_AGE].current is BacktestOutcome.SATISFIED
    assert rows[BoundaryKind.OUTSIDE_AGE].draft is BacktestOutcome.NOT_ACCEPTED


def test_contract_pending_and_coordinator_rows() -> None:
    nda = DraftRequirement(
        requirement=req(
            "harbour.nda",
            "signed_nda",
            contract_types=["contractor"],
            conditions={"pending_allowed_until_day": 30},
        ),
        citations=[
            DraftCitation(
                chunk_id="c",
                document_title="P",
                document_version="1",
                quotes=["by day 30"],
                text=BANK,
            )
        ],
    )
    rows = {r.kind: r for r in _rows(nda)}
    assert rows[BoundaryKind.PENDING].draft is BacktestOutcome.PENDING
    assert rows[BoundaryKind.CONTRACT_IN].draft is BacktestOutcome.PENDING
    assert rows[BoundaryKind.CONTRACT_OUT].draft is BacktestOutcome.NOT_REQUIRED
    assert all(r.passed for r in rows.values())
    degree = DraftRequirement(
        requirement=req("harbour.degree", "degree_certificate", coordinator_verification=True),
        citations=nda.citations,
    )
    rows = {r.kind: r for r in _rows(degree)}
    assert rows[BoundaryKind.COORDINATOR_UNVERIFIED].draft is BacktestOutcome.UNCERTAIN
    assert rows[BoundaryKind.COORDINATOR_VERIFIED].draft is BacktestOutcome.SATISFIED


def test_synthetic_readings_are_watermarked_and_built_in_memory() -> None:
    for kind in (DocumentType.POLICE_CLEARANCE, DocumentType.PASSPORT, DocumentType.SIGNED_NDA):
        found = reading(kind, issued=date(2026, 10, 1), today=TODAY)
        fields = [
            getattr(found.data, name)
            for name in type(found.data).model_fields
            if isinstance(getattr(found.data, name), ExtractedField)
        ]
        quotes = [f.evidence.quote for f in fields if f.status is FieldStatus.FOUND and f.evidence]
        assert quotes
        assert all(WATERMARK in q for q in quotes)
    source = Path(synthetic.__file__).read_text(encoding="utf-8")
    assert "insert" not in source.lower()
    assert "sqlalchemy" not in source


# ----------------------------------------------------------------------------------- score


def test_the_share_of_drafted_requirements_saved_unchanged() -> None:
    police = req("harbour.police_clearance", "police_clearance", conditions={"max_age_days": 90})
    nda = req("harbour.nda", "signed_nda")
    edited = police.model_copy(
        update={"conditions": police.conditions.model_copy(update={"max_age_days": 60})}
    )
    assert accepted_share([police, nda], [police, nda]) == 1.0
    assert accepted_share([police, nda], [edited, nda]) == 0.5
    assert accepted_share([police], []) == 0.0
    assert accepted_share([], [police]) is None
