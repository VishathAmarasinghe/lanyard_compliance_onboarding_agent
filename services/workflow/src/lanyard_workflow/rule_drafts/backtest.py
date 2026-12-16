"""What the draft would change, with no model calls (SPEC-36 §4).

**Boundary (part A).** For each drafted requirement that is new or changes something, code
builds synthetic readings at its edges (`synthetic`) and judges them with the gate's own item
rules (`gate.rules.item_status`) under the rules in force and under the draft:

- the accepted type, issued one day inside the age limit → satisfied; one day outside → not
  accepted (with no age limit: received → satisfied); each other accepted type → satisfied;
- a type the requirement does not accept → still missing (the gate ignores it);
- nothing received → missing, or pending when it may arrive after the start;
- a contract-type rule: a placement in scope needs it, one out of scope does not;
- a coordinator item: received but not verified → uncertain; verified → satisfied.

Every row must give what is expected under the draft, or the draft is flagged "a rule does not
behave as written" (a 90-day rule drafted as 9 fails its inside-age row).

**Replay (part B).** The client's past cases with stored readings (the latest reading of each
document) are re-judged item by item: their rules as they were (pinned version and shared
layers), against the same shared layers with the draft's client layer. Only the requirements
the draft adds or changes are compared, the required checks are taken as run, and nothing is
written: the result lists the cases whose item outcome would change.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from lanyard_agent_tools import EffectiveRequirement
from lanyard_contracts.case import CaseState, ItemState, Reason, Route
from lanyard_contracts.common import ContractType, DocumentType
from lanyard_contracts.documents import Extraction
from lanyard_contracts.proposal import ProposedRoute
from lanyard_contracts.rule_drafts import (
    BacktestOutcome,
    BoundaryKind,
    BoundaryRow,
    DiffEntry,
    DraftRequirement,
    ReplayChange,
    ReplayResult,
    RequirementChange,
)
from lanyard_contracts.settings import Requirement, RuleLayer
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.agent.facts import load_coordinator_records, load_requirements
from lanyard_workflow.gate.rules import GateInputs, item_status
from lanyard_workflow.rule_drafts.layers import RulesInForce, accepted
from lanyard_workflow.rule_drafts.periods import periods_in
from lanyard_workflow.rule_drafts.synthetic import reading
from lanyard_workflow.rule_drafts.validation import AGE_TYPES, KNOWN_CHECKS

START_IN_DAYS = 30
"""The synthetic placement starts this many days after the draft runs."""

_PROPOSAL = ProposedRoute(
    route=Route.NEEDS_REVIEW,
    items=[],
    reasons=[Reason(code="RULE_DRAFT_BACKTEST", text="Synthetic backtest.", citations=["x"])],
)

OTHER_TYPES = (
    DocumentType.PASSPORT,
    DocumentType.NIC,
    DocumentType.POLICE_CLEARANCE,
    DocumentType.BANK_DETAILS,
    DocumentType.OFFER_CONTRACT,
    DocumentType.EMERGENCY_CONTACT,
)


@dataclass(frozen=True)
class Versioned:
    """A requirement with the layer and version it would come from."""

    requirement: Requirement
    layer: RuleLayer
    scope: str
    version: int

    def effective(self) -> EffectiveRequirement:
        return EffectiveRequirement(self.requirement, self.layer, self.scope, self.version)


def _words(kind: DocumentType) -> str:
    return kind.value.replace("_", " ")


def _outcome(state: ItemState, pending: bool) -> BacktestOutcome:
    if state is ItemState.MISSING and pending:
        return BacktestOutcome.PENDING
    return BacktestOutcome(state.value)


def judge(
    item: Versioned | None,
    *,
    country: str | None,
    today: date,
    start: date | None,
    contract: ContractType | None,
    extractions: dict[str, Extraction],
    verified: frozenset[str] = frozenset(),
) -> tuple[BacktestOutcome, str | None]:
    """The gate's own status for one item on these readings, or `not_required`."""
    if item is None:
        return BacktestOutcome.NOT_REQUIRED, None
    req = item.requirement
    if req.contract_types and (contract is None or contract not in req.contract_types):
        return BacktestOutcome.NOT_REQUIRED, None
    effective = item.effective()
    inputs = GateInputs(
        current_state=CaseState.CHECKING,
        proposal=_PROPOSAL,
        today=today,
        requirements=(effective,),
        extractions=extractions,
        documents_on_case=len(extractions),
        tools_called=KNOWN_CHECKS | frozenset(req.required_checks),
        country=country,
        start_date=start,
        coordinator_verified=verified,
    )
    assessed = item_status(effective, inputs)
    return _outcome(assessed.status, assessed.pending_until is not None), assessed.detail


# ------------------------------------------------------------------------------- boundary


@dataclass(frozen=True)
class _Case:
    kind: BoundaryKind
    label: str
    expected: BacktestOutcome
    document: DocumentType | None = None
    issued_days_before_start: int = 10
    contract: ContractType | None = None
    verified: bool = False


def policy_numbers(draft: DraftRequirement) -> tuple[int | None, int | None]:
    """The age limit and pending day the policy states, from the cited text itself: the period
    a conversion names when it is in a cited clause, else the first period there, else the
    drafted number (a field the policy is silent on, such as an inherited age limit kept).
    The boundary rows are built on these, so a number drafted wrongly fails its rows."""
    texts = [c.text for c in draft.citations if c.text]
    conditions = draft.requirement.conditions

    def stated(field: str, drafted: int | None) -> int | None:
        if drafted is None:
            return None
        for conversion in draft.conversions:
            if conversion.field == field and any(
                conversion.phrase.casefold() in t.casefold() for t in texts
            ):
                return conversion.days
        for text_ in texts:
            for period in periods_in(text_):
                if period.days is not None:
                    return period.days
        return drafted

    return (
        stated("max_age_days", conditions.max_age_days),
        stated("pending_allowed_until_day", conditions.pending_allowed_until_day),
    )


def _cases(req: Requirement, age: int | None, pending: int | None) -> list[_Case]:
    kinds = accepted(req)
    contract = req.contract_types[0] if req.contract_types else ContractType.PERMANENT
    absent = BacktestOutcome.PENDING if pending else BacktestOutcome.MISSING
    title = _words(req.document_type)
    out: list[_Case] = []
    if req.coordinator_verification:
        out += [
            _Case(
                BoundaryKind.COORDINATOR_UNVERIFIED,
                f"A {title} received, not yet verified by a coordinator",
                BacktestOutcome.UNCERTAIN,
                req.document_type,
                contract=contract,
            ),
            _Case(
                BoundaryKind.COORDINATOR_VERIFIED,
                "Verified by a coordinator",
                BacktestOutcome.SATISFIED,
                req.document_type,
                contract=contract,
                verified=True,
            ),
        ]
    else:
        if age and req.document_type in AGE_TYPES:
            out += [
                _Case(
                    BoundaryKind.INSIDE_AGE,
                    f"A {title} issued {age - 1} days before the start",
                    BacktestOutcome.SATISFIED,
                    req.document_type,
                    age - 1,
                    contract,
                ),
                _Case(
                    BoundaryKind.OUTSIDE_AGE,
                    f"A {title} issued {age + 1} days before the start",
                    BacktestOutcome.NOT_ACCEPTED,
                    req.document_type,
                    age + 1,
                    contract,
                ),
            ]
        else:
            out.append(
                _Case(
                    BoundaryKind.ACCEPTED,
                    f"A {title} received",
                    BacktestOutcome.SATISFIED,
                    req.document_type,
                    contract=contract,
                )
            )
        for other in sorted(kinds - {req.document_type}, key=lambda k: k.value)[:3]:
            inside = age - 1 if age and other in AGE_TYPES else 10
            out.append(
                _Case(
                    BoundaryKind.ACCEPTED,
                    f"A {_words(other)} instead (also accepted)",
                    BacktestOutcome.SATISFIED,
                    other,
                    inside,
                    contract,
                )
            )
        wrong = next((k for k in OTHER_TYPES if k not in kinds), None)
        if wrong is not None:
            out.append(
                _Case(
                    BoundaryKind.WRONG_TYPE,
                    f"Only a {_words(wrong)}, which it does not accept",
                    absent,
                    wrong,
                    contract=contract,
                )
            )
        out.append(
            _Case(
                BoundaryKind.PENDING if pending else BoundaryKind.MISSING,
                f"Nothing received by the start; it may arrive by day {pending}"
                if pending
                else "Nothing received",
                absent,
                contract=contract,
            )
        )
    if req.contract_types:
        out.append(
            _Case(
                BoundaryKind.CONTRACT_IN,
                f"A {contract.value.replace('_', ' ')} placement with nothing received",
                BacktestOutcome.UNCERTAIN if req.coordinator_verification else absent,
                contract=contract,
            )
        )
        outside = next((c for c in ContractType if c not in req.contract_types), None)
        if outside is not None:
            out.append(
                _Case(
                    BoundaryKind.CONTRACT_OUT,
                    f"A {outside.value.replace('_', ' ')} placement (out of scope)",
                    BacktestOutcome.NOT_REQUIRED,
                    contract=outside,
                )
            )
    return out


def current_item(draft: DraftRequirement, rules: RulesInForce) -> Versioned | None:
    """The item with the same ID that applies today: the client's own, else the inherited one."""
    rid = draft.requirement.requirement_id
    if rules.client is not None:
        own = rules.client.get(rid)
        if own is not None:
            return Versioned(own, RuleLayer.CLIENT, rules.client_id, rules.client.version)
    inherited = rules.inherited(rid)
    if inherited:
        layer, req = inherited[-1]
        return Versioned(req, layer.layer, "shared", layer.version)
    return None


def boundary(
    drafts: Iterable[DraftRequirement],
    diff: list[DiffEntry],
    rules: RulesInForce,
    *,
    today: date,
) -> list[BoundaryRow]:
    """Part A, for the requirements the draft adds or changes."""
    touched = touched_ids(diff)
    version = (rules.client.version + 1) if rules.client is not None else 1
    start = today + timedelta(days=START_IN_DAYS)
    rows: list[BoundaryRow] = []
    for draft in drafts:
        req = draft.requirement
        if req.requirement_id not in touched:
            continue
        mine = Versioned(req, RuleLayer.CLIENT, rules.client_id, version)
        before = current_item(draft, rules)
        age, pending = policy_numbers(draft)
        for case in _cases(req, age, pending):
            extractions: dict[str, Extraction] = {}
            if case.document is not None:
                found = reading(
                    case.document,
                    issued=start - timedelta(days=case.issued_days_before_start),
                    today=today,
                    contract_type=case.contract,
                    label=f"{req.requirement_id}:{case.kind.value}",
                )
                extractions[str(found.document_id)] = found
            verified = frozenset({req.requirement_id}) if case.verified else frozenset()
            settings = {
                "country": rules.country,
                "today": today,
                "start": start,
                "contract": case.contract,
                "extractions": extractions,
                "verified": verified,
            }
            now, _ = judge(before, **settings)  # type: ignore[arg-type]
            then, detail = judge(mine, **settings)  # type: ignore[arg-type]
            rows.append(
                BoundaryRow(
                    requirement_id=req.requirement_id,
                    kind=case.kind,
                    case=case.label[:200],
                    expected=case.expected,
                    current=now,
                    draft=then,
                    passed=then is case.expected,
                    detail=detail[:2000] if detail else None,
                )
            )
    return rows


# ------------------------------------------------------------------------------- replay


@dataclass(frozen=True)
class _PastCase:
    case_id: str
    created_at: datetime
    pinned: int | None
    country: str
    contract_type: str | None
    start_date: date | None


async def _latest_readings(conn: AsyncConnection, case_id: str) -> dict[str, Extraction]:
    rows = (
        await conn.execute(
            text(
                """
                SELECT DISTINCT ON (x.document_id) x.document_id, x.data
                  FROM extractions x JOIN documents d ON d.id = x.document_id
                 WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL
                 ORDER BY x.document_id, x.created_at DESC
                """
            ),
            {"case": case_id},
        )
    ).all()
    out: dict[str, Extraction] = {}
    for row in rows:
        try:
            out[str(row.document_id)] = Extraction.model_validate(row.data)
        except ValidationError:
            continue  # a reading of an older schema is skipped, as the case agent does
    return out


def _merged(
    shared: tuple[EffectiveRequirement, ...], client: list[Versioned], contract: str | None
) -> dict[str, EffectiveRequirement]:
    found = {r.requirement_id: r for r in shared}
    for item in client:
        req = item.requirement
        if req.contract_types and (contract is None or contract not in req.contract_types):
            continue
        found[req.requirement_id] = item.effective()
    return found


async def replay(
    conn: AsyncConnection,
    *,
    rules: RulesInForce,
    proposed: list[Requirement],
    touched: set[str],
    today: date,
    max_cases: int,
) -> ReplayResult:
    """Part B: the client's past cases on their stored readings (nothing is written)."""
    if not touched:
        return ReplayResult(
            cases_checked=0, readings=0, note="The draft adds or changes nothing to replay."
        )
    if max_cases <= 0:
        return ReplayResult(
            cases_checked=0,
            readings=0,
            note="The replay of past cases is switched off (RULE_DRAFT_REPLAY_MAX_CASES=0).",
        )
    rows = (
        await conn.execute(
            text(
                """
                SELECT c.id, c.created_at, c.rule_set_version, p.country, p.contract_type,
                       p.start_date
                  FROM cases c JOIN placements p ON p.id = c.placement_id
                 WHERE c.client_id = :client
                   AND EXISTS (SELECT 1 FROM extractions x WHERE x.case_id = c.id
                                AND x.superseded_at IS NULL)
                 ORDER BY c.created_at DESC
                 LIMIT :limit
                """
            ),
            {"client": rules.client_id, "limit": max_cases + 1},
        )
    ).all()
    limited = len(rows) > max_cases
    cases = [
        _PastCase(
            case_id=str(r.id),
            created_at=r.created_at,
            pinned=int(r.rule_set_version) if r.rule_set_version is not None else None,
            country=str(r.country),
            contract_type=r.contract_type,
            start_date=r.start_date,
        )
        for r in rows[:max_cases]
    ]
    if not cases:
        return ReplayResult(
            cases_checked=0,
            readings=0,
            note="This client has no past cases with stored readings yet, so there is nothing "
            "to replay. The boundary cases above show how each rule behaves.",
        )
    version = (rules.client.version + 1) if rules.client is not None else 1
    draft_layer = [Versioned(r, RuleLayer.CLIENT, rules.client_id, version) for r in proposed]
    changes: list[ReplayChange] = []
    readings = 0
    for case in cases:
        as_of = case.created_at.date()
        before, _ = await load_requirements(
            conn,
            rules.client_id,
            case.country,
            case.contract_type,
            as_of,
            client_version=case.pinned,
            opened_at=case.created_at,
        )
        shared, _ = await load_requirements(
            conn, "", case.country, case.contract_type, as_of, opened_at=case.created_at
        )
        after = _merged(shared, draft_layer, case.contract_type)
        now = {r.requirement_id: r for r in before}
        extractions = await _latest_readings(conn, case.case_id)
        readings += len(extractions)
        _, verified = await load_coordinator_records(conn, case.case_id, (*before, *after.values()))
        contract = ContractType(case.contract_type) if case.contract_type else None
        for rid in sorted(touched):
            old, new = now.get(rid), after.get(rid)
            common = {
                "country": case.country,
                "today": today,
                "start": case.start_date,
                "contract": contract,
                "extractions": extractions,
                "verified": verified,
            }
            was, _ = judge(_versioned(old), **common)  # type: ignore[arg-type]
            becomes, detail = judge(_versioned(new), **common)  # type: ignore[arg-type]
            if was is becomes:
                continue
            known = new or old
            title = known.requirement.title if known is not None else rid
            changes.append(
                ReplayChange(
                    case_id=case.case_id,
                    requirement_id=rid,
                    title=title[:200],
                    before=was,
                    after=becomes,
                    detail=detail[:2000] if detail else None,
                )
            )
            if len(changes) >= 500:
                break
    return ReplayResult(
        cases_checked=len(cases),
        readings=readings,
        changes=changes,
        limited=limited,
        note=(f"Only the {max_cases} most recent cases were checked." if limited else None),
    )


def _versioned(item: EffectiveRequirement | None) -> Versioned | None:
    if item is None:
        return None
    return Versioned(item.requirement, item.layer, item.scope, item.rule_set_version)


CHANGES = frozenset(
    {RequirementChange.ADDED, RequirementChange.CHANGED, RequirementChange.TIGHTENS}
)


def touched_ids(diff: list[DiffEntry]) -> set[str]:
    """The requirements the draft adds or changes (the only ones a backtest compares)."""
    return {d.requirement_id for d in diff if d.change in CHANGES}


__all__ = ["Versioned", "boundary", "current_item", "judge", "replay", "touched_ids"]
