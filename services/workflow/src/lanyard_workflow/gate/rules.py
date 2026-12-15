"""The gate's rules (architecture sections 8, 15 and 21; SPEC-15 commit 1 and R15-1).

    decision = decide(inputs)       # pure: no database, no clock, no model

Every proposal passes the gate. The gate may make a route safer, never riskier:

    Ready  <  Client sign-off  <  Waiting on candidate  <  Needs review

The final route is the safest of the agent's proposal and every condition the gate finds.

1. The route must be allowed from the current state.
2. Ready needs all of: every required item satisfied with evidence (checked here, in code, on
   the readings, not taken from the model); every reason citing retrieved text or a code check;
   the required tools called; no key field under its confidence threshold; the client allowing
   automatic approval; a run that was not degraded; the client's automation switch on.
3. A failed Ready condition becomes Client sign-off (when the client requires it and nothing
   else failed) or Needs review, with the failed conditions as reasons.
4. A clear rule failure (an expired document, a type the client does not accept, a refused or
   missing file) becomes Waiting on candidate, with a drafted request.
5. Security issues freeze every outbound action except saving the record (R15-1).

The rows of R15-1 are each a branch below, in order of the table; when several apply, the safest
route wins, and every request a Waiting row asks for is still drafted for approval.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from lanyard_agent_tools import EffectiveRequirement, LinkFacts, RefusedFile
from lanyard_contracts.case import CaseState, ItemState, Reason, Route
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import (
    CheckOutcome,
    ClearanceResult,
    ExtractedField,
    Extraction,
    FieldStatus,
)
from lanyard_contracts.events import FailureReason
from lanyard_contracts.proposal import AgentReasonCode, ProposedRoute
from lanyard_contracts.settings import ClientSettings

from lanyard_workflow.cases import TRANSITIONS

T = DocumentType

SAFETY: dict[Route, int] = {
    Route.READY: 0,
    Route.CLIENT_SIGNOFF: 1,
    Route.WAITING_ON_CANDIDATE: 2,
    Route.NEEDS_REVIEW: 3,
}

SECURITY_CODES = frozenset({"SECURITY_SUSPECTED_INJECTION"})
IDENTITY_CODES = frozenset({"MULTIPLE_IDENTITIES"})
RECORD_INCOMPLETE = AgentReasonCode.RECORD_INCOMPLETE.value
ACCEPTED_FORMATS = "PDF, JPG, PNG or HEIC photos, or DOCX"

# Fields that must be read for a document to satisfy a requirement, per type. Each is checked
# against its confidence threshold (`<type>.<field>`, or the client's default).
KEY_FIELDS: dict[DocumentType, tuple[str, ...]] = {
    T.PASSPORT: ("surname", "given_names", "passport_number", "date_of_birth", "expiry_date"),
    T.NIC: ("full_name", "nic_number", "date_of_birth"),
    T.BRP: ("full_name", "expiry_date"),
    T.SHARE_CODE_RESULT: ("full_name", "share_code", "work_permission"),
    T.RIGHT_TO_WORK_EVIDENCE: ("full_name", "evidence_kind"),
    T.DEGREE_CERTIFICATE: ("holder_name", "university", "degree"),
    T.POLICE_CLEARANCE: ("full_name", "issue_date", "result"),
    T.SIGNED_NDA: ("signatory_name", "signed"),
    T.BACKGROUND_CHECK_CONSENT: ("full_name", "signed"),
    T.BANK_DETAILS: ("account_holder", "bank_name", "account_number"),
    T.OFFER_CONTRACT: ("candidate_name", "signed"),
    T.EMERGENCY_CONTACT: ("name", "phone"),
}
EXPIRY_FIELDS: dict[DocumentType, str] = {
    T.PASSPORT: "expiry_date",
    T.BRP: "expiry_date",
    T.SHARE_CODE_RESULT: "permission_expiry_date",
}
SIGNED_TYPES = frozenset({T.OFFER_CONTRACT, T.SIGNED_NDA, T.BACKGROUND_CHECK_CONSENT})

TYPE_CHECKS: dict[str, DocumentType] = {
    "validate_nic": T.NIC,
    "check_passport_mrz": T.PASSPORT,
}
"""Checks that only make sense on one document type. A requirement that accepts several types
(Sri Lankan identity: a NIC or a passport) lists the check for one of them; the check that runs
is the one for the document received (SPEC-23 found passports could never be Ready)."""


def required_checks(listed: Sequence[str], kind: DocumentType) -> list[str]:
    """The requirement's checks for this document: a type-specific check for another type is
    swapped for this type's own check, if it has one."""
    own = [check for check, doc in TYPE_CHECKS.items() if doc is kind]
    out: list[str] = []
    for check in listed:
        applies_to = TYPE_CHECKS.get(check)
        chosen = own if applies_to is not None and applies_to is not kind else [check]
        out += [c for c in chosen if c not in out]
    return out


def _check_key_fields() -> None:
    """Every key field must be a field of its document's schema (fails at import, not live)."""
    from lanyard_read_document.schemas import DATA_MODELS

    for kind, names in KEY_FIELDS.items():
        missing = [n for n in names if n not in DATA_MODELS[kind].model_fields]
        if missing:
            raise RuntimeError(f"KEY_FIELDS[{kind.value}] names unknown fields: {missing}")


_check_key_fields()
# A check that fails on a document means a person must look (tampering or a misread).
INTEGRITY_CHECKS = frozenset(
    {
        "mrz_check_digits",
        "mrz_matches_visual",
        "nic_birth_date",
        "name_match",
        "names_consistent",
        "date_of_birth_consistent",
        "start_date_consistent",
        "date_order",
        "birth_date_plausible",
    }
)
UK = "GB"


class Severity(StrEnum):
    """What kind of condition: it sets the floor the final route cannot go below."""

    REVIEW = "needs_review"
    WAITING = "waiting_on_candidate"
    SIGNOFF = "client_signoff"


_FLOOR = {
    Severity.REVIEW: Route.NEEDS_REVIEW,
    Severity.WAITING: Route.WAITING_ON_CANDIDATE,
    Severity.SIGNOFF: Route.CLIENT_SIGNOFF,
}


@dataclass(frozen=True)
class Condition:
    """One thing the gate found; recorded on the decision (R15-6)."""

    code: str
    severity: Severity
    text: str
    citations: tuple[str, ...]
    system: bool = False
    """A system issue (degraded, budget, outage): engineering is alerted (section 15)."""

    def reason(self) -> Reason:
        return Reason(code=self.code, text=self.text[:2000], citations=list(self.citations))


@dataclass(frozen=True)
class RequestItem:
    """Something the candidate is asked for in a drafted request."""

    problem: str
    requirement_id: str | None = None
    file_id: str | None = None


@dataclass(frozen=True)
class ItemAssessment:
    """The gate's own status for one required item, from the readings."""

    requirement_id: str
    status: ItemState
    document_ids: tuple[str, ...] = ()
    detail: str | None = None
    pending_until: date | None = None
    coordinator_item: bool = False


@dataclass(frozen=True)
class GateInputs:
    current_state: CaseState
    proposal: ProposedRoute
    today: date
    settings: ClientSettings | None = None
    requirements: tuple[EffectiveRequirement, ...] = ()
    extractions: Mapping[str, Extraction] = field(default_factory=dict)
    """Every current extraction on the case, by document ID (the email body's included)."""
    documents_on_case: int = 0
    files_unread: tuple[str, ...] = ()
    """Passed files the run did not read (and no earlier pass read)."""
    refused: tuple[RefusedFile, ...] = ()
    links: tuple[LinkFacts, ...] = ()
    forced_reasons: tuple[Reason, ...] = ()
    known_citations: frozenset[str] = frozenset()
    tools_called: frozenset[str] = frozenset()
    no_rule_found: tuple[tuple[str, str | None], ...] = ()
    """(query, requirement ID) of each search that found no rule."""
    degraded_reasons: tuple[str, ...] = ()
    budget_hit: str | None = None
    tool_errors: tuple[str, ...] = ()
    run_outcome: str = "proposed"
    run_citation: str = "workflow.checking"
    country: str | None = None
    start_date: date | None = None
    rtw_recorded: bool = False
    coordinator_verified: frozenset[str] = frozenset()
    candidate_draft_ids: tuple[str, ...] = ()
    triage: bool = False
    settings_problem: str | None = None
    cleared_checks: frozenset[str] = frozenset()
    """Check IDs a reviewer's correction made pass since the run (SPEC-16 R16-2): a failure
    they recorded, and a reason that cites only them, no longer counts."""
    working_days_to_start: int | None = None
    """Working days from today to the start, in the placement country's calendar (R18-5)."""


def _cleared(reason: Reason, cleared: frozenset[str]) -> bool:
    """A reason that cites code checks, every one of which a correction has since cleared."""
    checks = [c for c in reason.citations if c.startswith("check:")]
    return bool(checks) and all(c in cleared for c in checks)


@dataclass(frozen=True)
class GateDecision:
    proposed: Route
    route: Route
    reasons: tuple[Reason, ...]
    conditions: tuple[Condition, ...]
    items: tuple[ItemAssessment, ...]
    requests: tuple[RequestItem, ...]
    """What a drafted candidate request must ask for (every Waiting row, R15-1)."""
    resend_files: tuple[RefusedFile, ...] = ()
    """Infected files asked for again in neutral words, with no technical detail."""
    infected_files: tuple[RefusedFile, ...] = ()
    frozen: bool = False
    """A security issue: every outbound action except save_record is frozen."""
    system_issue: bool = False
    urgent: bool = False
    pending_deadlines: tuple[tuple[str, date], ...] = ()
    """(requirement ID, deadline) for items allowed to arrive after the start (Orbit's NDA)."""

    @property
    def changed(self) -> bool:
        return self.route is not self.proposed

    def condition_codes(self) -> list[str]:
        return [c.code for c in self.conditions]


def safer(a: Route, b: Route) -> Route:
    """The safer of two routes."""
    return a if SAFETY[a] >= SAFETY[b] else b


# ---------------------------------------------------------------------------- the readings


def _field(extraction: Extraction, name: str) -> ExtractedField[Any] | None:
    value = getattr(extraction.data, name, None)
    return value if isinstance(value, ExtractedField) else None


def _found(extraction: Extraction, name: str) -> Any:
    item = _field(extraction, name)
    return item.value if item is not None and item.status is FieldStatus.FOUND else None


def _threshold(settings: ClientSettings | None, kind: DocumentType, name: str) -> float | None:
    """The field's confidence threshold, or None when none applies: thresholds guard automatic
    approval, so a client that never approves automatically (Northbank) ignores them, and
    without settings Ready is blocked anyway (section 15)."""
    if settings is None or not settings.auto_approval_allowed:
        return None
    return settings.confidence_thresholds.get(
        f"{kind.value}.{name}", settings.default_confidence_threshold
    )


def _checks(extraction: Extraction) -> list[Any]:
    found = []
    for name in type(extraction.data).model_fields:
        item = _field(extraction, name)
        if item is not None:
            found.extend(item.checks)
    return found


def _title(req: EffectiveRequirement) -> str:
    return req.requirement.title


@dataclass
class _Found:
    conditions: list[Condition] = field(default_factory=list)
    requests: list[RequestItem] = field(default_factory=list)

    def add(
        self,
        code: str,
        severity: Severity,
        text: str,
        citations: Iterable[str],
        *,
        system: bool = False,
        request: RequestItem | None = None,
    ) -> None:
        cites = tuple(dict.fromkeys(c for c in citations if c)) or ("gate.rules",)
        if not any(c.code == code and c.citations == cites for c in self.conditions):
            self.conditions.append(Condition(code, severity, text, cites, system))
        if request is not None and request not in self.requests:
            self.requests.append(request)


def assess_requirement(
    req: EffectiveRequirement, inputs: GateInputs, found: _Found
) -> ItemAssessment:
    """The gate's own status for one required item (code checks on the readings)."""
    rid = req.requirement_id
    accepted = req.accepted_types
    conditions = req.requirement.conditions
    rule = req.citation
    if req.requirement.coordinator_verification and rid in inputs.coordinator_verified:
        # A coordinator recorded the verification (the official right-to-work check, or the
        # degree confirmed with the university): that record is the evidence.
        return ItemAssessment(rid, ItemState.SATISFIED, detail="verified by a coordinator")
    if req.requirement.coordinator_verification:
        if inputs.country == UK and req.requirement.document_type is T.SHARE_CODE_RESULT:
            code, text = (
                "RTW_CHECK_NOT_RECORDED",
                "The UK right-to-work check has not been recorded. A coordinator must perform "
                "the official check and record it before the case can be Ready.",
            )
        else:
            code, text = (
                "COORDINATOR_VERIFICATION_REQUIRED",
                f"{_title(req)}: only a coordinator can verify this item.",
            )
        found.add(code, Severity.REVIEW, text, [rule])
        candidates = [d for d, e in inputs.extractions.items() if e.data.document_type in accepted]
        return ItemAssessment(
            rid, ItemState.UNCERTAIN, tuple(candidates), text, coordinator_item=True
        )

    documents = [
        (doc_id, e) for doc_id, e in inputs.extractions.items() if e.data.document_type in accepted
    ]
    if not documents:
        if conditions.pending_allowed_until_day and inputs.start_date is not None:
            deadline = inputs.start_date + timedelta(days=conditions.pending_allowed_until_day)
            return ItemAssessment(
                rid,
                ItemState.MISSING,
                detail=f"may arrive by {deadline.isoformat()}",
                pending_until=deadline,
            )
        text = f"{_title(req)} has not been received."
        found.add(
            "ITEM_MISSING",
            Severity.WAITING,
            text,
            [rule],
            request=RequestItem(f"{_title(req)}: please send it.", requirement_id=rid),
        )
        return ItemAssessment(rid, ItemState.MISSING, detail=text)

    # Each document is judged on its own; only the chosen one's findings count, so a weak
    # passport does not block an item a valid NIC already satisfies.
    best: tuple[ItemAssessment, _Found] | None = None
    for doc_id, extraction in documents:
        local = _Found()
        status, detail = _assess_document(req, doc_id, extraction, inputs, local)
        assessment = ItemAssessment(rid, status, (doc_id,), detail)
        if status is ItemState.SATISFIED:
            return assessment
        if best is None or _rank(status) < _rank(best[0].status):
            best = (assessment, local)
    if best is None:  # pragma: no cover - documents is not empty here
        return ItemAssessment(rid, ItemState.MISSING)
    chosen, local = best
    for condition in local.conditions:
        found.add(
            condition.code,
            condition.severity,
            condition.text,
            condition.citations,
            system=condition.system,
        )
    # Each request names its own requirement, so none can already be there.
    found.requests.extend(local.requests)
    return chosen


def item_status(req: EffectiveRequirement, inputs: GateInputs) -> ItemAssessment:
    """One required item's status on its own: exactly `assess_requirement`, with the conditions
    and requests it finds discarded. The rule draft backtest (SPEC-36) judges synthetic and
    stored readings with it, so a drafted rule is tested by the gate's own code."""
    return assess_requirement(req, inputs, _Found())


def _rank(status: ItemState) -> int:
    return {
        ItemState.SATISFIED: 0,
        ItemState.UNCERTAIN: 1,
        ItemState.NOT_ACCEPTED: 2,
        ItemState.MISSING: 3,
    }[status]


def _assess_document(
    req: EffectiveRequirement,
    doc_id: str,
    extraction: Extraction,
    inputs: GateInputs,
    found: _Found,
) -> tuple[ItemState, str | None]:
    kind = extraction.data.document_type
    rid, title, rule = req.requirement_id, _title(req), req.citation
    cite = f"document:{doc_id}"
    as_of = inputs.start_date or inputs.today

    for check in _checks(extraction):
        if check.check_id in inputs.cleared_checks:
            continue
        if check.outcome is CheckOutcome.FAIL and check.check in INTEGRITY_CHECKS:
            text = f"{title}: the {check.check.replace('_', ' ')} check failed ({check.detail})."
            found.add("CHECK_FAILED", Severity.REVIEW, text, [check.check_id, cite])
            return ItemState.UNCERTAIN, text

    expiry_name = EXPIRY_FIELDS.get(kind)
    expiry = _found(extraction, expiry_name) if expiry_name else None
    if isinstance(expiry, date) and expiry < as_of:
        text = f"{title}: the {kind.value.replace('_', ' ')} expired on {expiry.isoformat()}."
        found.add(
            "DOCUMENT_EXPIRED",
            Severity.WAITING,
            text,
            [cite, rule],
            request=RequestItem(
                f"{title}: the document you sent expired on {expiry.isoformat()}; please send "
                "a valid one.",
                requirement_id=rid,
            ),
        )
        return ItemState.NOT_ACCEPTED, text

    max_age = req.requirement.conditions.max_age_days
    issued = _found(extraction, "issue_date")
    if max_age and isinstance(issued, date) and (as_of - issued).days > max_age:
        text = (
            f"{title}: issued on {issued.isoformat()}, more than {max_age} days before "
            f"{as_of.isoformat()}."
        )
        found.add(
            "DOCUMENT_TOO_OLD",
            Severity.WAITING,
            text,
            [cite, rule],
            request=RequestItem(
                f"{title}: the one you sent was issued on {issued.isoformat()}, which is too "
                "long ago; please send a recent one.",
                requirement_id=rid,
            ),
        )
        return ItemState.NOT_ACCEPTED, text

    if kind in SIGNED_TYPES and _found(extraction, "signed") is False:
        text = f"{title}: the copy received is not signed."
        found.add(
            "DOCUMENT_UNSIGNED",
            Severity.WAITING,
            text,
            [cite, rule],
            request=RequestItem(f"{title}: please send a signed copy.", requirement_id=rid),
        )
        return ItemState.NOT_ACCEPTED, text

    result = _found(extraction, "result")
    if kind is T.POLICE_CLEARANCE and result is not None and result != ClearanceResult.NO_RECORD:
        text = f"{title}: the certificate shows a record; a person must decide."
        found.add("CLEARANCE_RECORD_FOUND", Severity.REVIEW, text, [cite, rule])
        return ItemState.UNCERTAIN, text

    for name in KEY_FIELDS.get(kind, ()):
        item: ExtractedField[Any] = getattr(extraction.data, name)  # checked at import
        if item.status is FieldStatus.NOT_FOUND:
            label = name.replace("_", " ")
            text = f"{title}: the {label} was not found on the document."
            found.add(
                "FIELD_MISSING",
                Severity.WAITING,
                text,
                [cite, rule],
                request=RequestItem(
                    f"{title}: we could not find the {label}; please send it.", requirement_id=rid
                ),
            )
            return ItemState.MISSING, text
        if item.status is FieldStatus.UNREADABLE:
            text = f"{title}: the {name.replace('_', ' ')} could not be read."
            found.add("FIELD_UNREADABLE", Severity.REVIEW, text, [cite])
            return ItemState.UNCERTAIN, text
        threshold = _threshold(inputs.settings, kind, name)
        if threshold is not None and item.confidence < threshold:
            text = (
                f"{title}: the {name.replace('_', ' ')} was read with confidence "
                f"{item.confidence:.2f}, under the threshold {threshold:.2f}."
            )
            found.add("LOW_CONFIDENCE", Severity.REVIEW, text, [cite])
            return ItemState.UNCERTAIN, text

    checks = required_checks(req.requirement.required_checks, kind)
    missing_checks = [c for c in checks if c not in inputs.tools_called]
    if missing_checks:
        text = f"{title}: the required check {', '.join(missing_checks)} was not run."
        found.add("REQUIRED_CHECK_NOT_RUN", Severity.REVIEW, text, [rule], system=False)
        return ItemState.UNCERTAIN, text
    return ItemState.SATISFIED, None


# ---------------------------------------------------------------------------- the decision


def _infected(refused: Sequence[RefusedFile]) -> list[RefusedFile]:
    return [f for f in refused if f.reason is FailureReason.INFECTED]


_REFUSAL_TEXT = {
    FailureReason.ENCRYPTED: "is password-protected; please send a copy that opens without one",
    FailureReason.CORRUPT: "could not be opened; please send a fresh copy",
    FailureReason.UNSUPPORTED: (
        f"is in a format we cannot accept; please send it as {ACCEPTED_FORMATS}"
    ),
    FailureReason.TOO_LARGE: "is too large; please send a smaller file",
    FailureReason.ARCHIVE_LIMIT: "is an archive we could not open safely; please attach the files",
    FailureReason.MACRO: "contains macros, which we cannot accept; please send a PDF",
    FailureReason.ACTIVE_CONTENT: (
        "contains active content, which we cannot accept; please send a PDF"
    ),
    FailureReason.REJECTED_AT_INTAKE: (
        "could not be taken with that email; please send it separately"
    ),
}


def decide(inputs: GateInputs) -> GateDecision:
    found = _Found()
    proposal = inputs.proposal
    if inputs.cleared_checks:
        # A correction cleared what these reasons were about: they no longer stand (R16-2).
        proposal = proposal.model_copy(
            update={
                "reasons": [r for r in proposal.reasons if not _cleared(r, inputs.cleared_checks)]
            }
        )
        inputs = replace(
            inputs,
            proposal=proposal,
            forced_reasons=tuple(
                r for r in inputs.forced_reasons if not _cleared(r, inputs.cleared_checks)
            ),
        )
    proposed = proposal.route
    run = inputs.run_citation

    # 1. The route must be allowed from the current state.
    if CaseState(proposed.value) not in TRANSITIONS.get(inputs.current_state, frozenset()):
        found.add(
            "GATE_ROUTE_NOT_ALLOWED",
            Severity.REVIEW,
            f"{proposed.value} is not allowed from {inputs.current_state.value}; a person decides.",
            ["gate.transition"],
        )

    # Triage: no placement to check against yet.
    if inputs.triage:
        found.add(
            "TRIAGE_PLACEMENT",
            Severity.REVIEW,
            "This email could not be matched to one placement; choose the placement.",
            ["workflow.matching"],
        )

    # System issues (section 15): degraded, budget, refusal, invalid output, a tool outage.
    system_codes = {
        "budget": ("BUDGET", "The check reached its budget before finishing."),
        "model_refused": ("MODEL_REFUSED", "The model declined to check this case."),
        "invalid_output": ("INVALID_OUTPUT", "The check did not end with a valid proposal."),
    }
    if inputs.run_outcome in system_codes:
        code, text = system_codes[inputs.run_outcome]
        found.add(code, Severity.REVIEW, text, [run], system=True)
    if inputs.degraded_reasons:
        found.add(
            "DEGRADED_RUN",
            Severity.REVIEW,
            "Part of this check ran in degraded mode ("
            + "; ".join(inputs.degraded_reasons)[:400]
            + "), so it cannot be approved automatically.",
            [run],
            system=True,
        )
    if inputs.tool_errors:
        found.add(
            "TOOL_OUTAGE",
            Severity.REVIEW,
            "A tool failed during the check: " + "; ".join(inputs.tool_errors)[:400] + ".",
            [run],
            system=True,
        )

    # Reasons the gate can never drop: security, identities, every review the agent asked for.
    reasons_in = [*proposal.reasons, *inputs.forced_reasons]
    frozen = any(r.code in SECURITY_CODES for r in reasons_in) or any(
        e.security_flags for e in inputs.extractions.values()
    )
    if frozen:
        cites = [c for r in reasons_in if r.code in SECURITY_CODES for c in r.citations] or [
            f"document:{d}" for d, e in inputs.extractions.items() if e.security_flags
        ]
        found.add(
            "SECURITY_SUSPECTED_INJECTION",
            Severity.REVIEW,
            "A document or email holds text that tries to instruct the system. Outbound actions "
            "are frozen until a compliance lead reviews the case.",
            cites,
        )
    identities = [d for d, e in inputs.extractions.items() if e.identities_detected > 1]
    if identities or any(r.code in IDENTITY_CODES for r in reasons_in):
        found.add(
            "MULTIPLE_IDENTITIES",
            Severity.REVIEW,
            "One file holds documents of more than one person; a person must separate them.",
            [f"document:{d}" for d in identities]
            or [c for r in reasons_in if r.code in IDENTITY_CODES for c in r.citations],
        )
    for reason in inputs.forced_reasons:
        if reason.code not in SECURITY_CODES | IDENTITY_CODES | {RECORD_INCOMPLETE}:
            found.add(reason.code, Severity.REVIEW, reason.text, reason.citations)
    # A gap in Lanyard's own record (SPEC-38) blocks Ready below; it never makes the candidate's
    # request a review, since the candidate cannot fix it and a coordinator can.
    record_gaps = [r for r in reasons_in if r.code == RECORD_INCOMPLETE]

    # Unknown documents, and "no rule found".
    unknown = [d for d, e in inputs.extractions.items() if e.data.document_type is T.UNKNOWN]
    if unknown:
        found.add(
            "UNKNOWN_DOCUMENT",
            Severity.REVIEW,
            f"{len(unknown)} document(s) could not be identified; a coordinator names them.",
            [f"document:{d}" for d in unknown],
        )
    for query, requirement_id in inputs.no_rule_found:
        found.add(
            "NO_RULE_FOUND",
            Severity.REVIEW,
            f'No rule was found for "{query[:200]}"; the knowledge base may need it.',
            [f"rule:{requirement_id}" if requirement_id else run],
        )

    # Files: refused, infected, links, nothing at all (R15-1 rows 1 and 2).
    infected = _infected(inputs.refused)
    for refused in inputs.refused:
        if refused.reason is FailureReason.INFECTED:
            continue
        text = f"{refused.filename} {_REFUSAL_TEXT.get(refused.reason, 'could not be used')}."
        found.add(
            "FILE_REFUSED",
            Severity.WAITING,
            text,
            [refused.citation],
            request=RequestItem(text, file_id=str(refused.file_id)),
        )
    for refused in infected:
        found.add(
            "FILE_INFECTED",
            Severity.WAITING,
            f"{refused.filename} did not pass the scan and was set aside; the candidate is asked "
            "for a new copy.",
            [refused.citation],
        )
    for link in inputs.links:
        text = (
            f"A link to {link.host} was not opened (we never fetch links); please attach the "
            "files to your reply."
        )
        found.add(
            "LINK_NOT_FETCHED",
            Severity.WAITING,
            text,
            [link.citation],
            request=RequestItem(
                f"Files shared through {link.host}: please attach them to your reply instead."
            ),
        )
    if inputs.documents_on_case == 0 and not inputs.refused:
        found.add(
            "NO_DOCUMENTS",
            Severity.WAITING,
            "No documents arrived; the candidate is asked to attach them.",
            ["intake:no_files"],
            request=RequestItem(
                f"Your documents: please attach them to your reply ({ACCEPTED_FORMATS})."
            ),
        )
    if inputs.files_unread:
        found.add(
            "DOCUMENT_NOT_READ",
            Severity.REVIEW,
            f"{len(inputs.files_unread)} file(s) on the case were not read by the check.",
            [f"document:{f}" for f in inputs.files_unread],
        )

    # Required items, checked in code on the readings.
    items: list[ItemAssessment] = []
    pending: list[tuple[str, date]] = []
    if not inputs.triage:
        for req in inputs.requirements:
            assessment = assess_requirement(req, inputs, found)
            items.append(assessment)
            if assessment.pending_until is not None:
                pending.append((req.requirement_id, assessment.pending_until))
        already = any(c.code == "RTW_CHECK_NOT_RECORDED" for c in found.conditions)
        if inputs.country == UK and not inputs.rtw_recorded and not already:
            # Never Ready without a recorded check, even if no rule set names it (R15-1).
            found.add(
                "RTW_CHECK_NOT_RECORDED",
                Severity.REVIEW,
                "The UK right-to-work check has not been recorded. A coordinator must perform "
                "the official check and record it before the case can be Ready.",
                ["gate.uk_right_to_work"],
            )

    # The proposal's items against the gate's own: the model never upgrades an item.
    proposal_items = {i.requirement_id: i for i in proposal.items}
    for assessment in items:
        claimed = proposal_items.get(assessment.requirement_id)
        if claimed is None:
            if proposed is Route.READY:
                found.add(
                    "ITEM_NOT_ASSESSED",
                    Severity.REVIEW,
                    f"The proposal gives no status for {assessment.requirement_id}.",
                    [f"rule:{assessment.requirement_id}"],
                )
            continue
        if (
            claimed.status is ItemState.SATISFIED
            and assessment.status
            in (
                ItemState.MISSING,
                ItemState.NOT_ACCEPTED,
            )
            and assessment.pending_until is None
        ):
            found.add(
                "ITEM_STATUS_DISAGREES",
                Severity.REVIEW,
                f"The proposal marks {assessment.requirement_id} satisfied, but the documents "
                f"do not show it ({assessment.detail}).",
                [f"rule:{assessment.requirement_id}"],
            )
        if (
            claimed.status is ItemState.SATISFIED
            and not claimed.evidence
            and proposed is Route.READY
        ):
            found.add(
                "ITEM_WITHOUT_EVIDENCE",
                Severity.REVIEW,
                f"{assessment.requirement_id} is marked satisfied without evidence.",
                [f"rule:{assessment.requirement_id}"],
            )
        if (
            claimed.status is ItemState.NOT_ACCEPTED
            and assessment.status is not ItemState.SATISFIED
        ):
            # A rule the agent found clearly failed, citing the clause (BRP instead of a share
            # code): Waiting on candidate, with a request quoting the rule.
            req = next(
                r for r in inputs.requirements if r.requirement_id == assessment.requirement_id
            )
            ruled = [
                r for r in proposal.reasons if any(c.startswith("chunk:") for c in r.citations)
            ]
            text = (
                ruled[0].text
                if ruled
                else "the document sent is not accepted under the client's rules."
            )
            found.add(
                "DOCUMENT_NOT_ACCEPTED",
                Severity.WAITING,
                f"{_title(req)}: {text}",
                [f"rule:{assessment.requirement_id}", *(ruled[0].citations if ruled else ())],
                request=RequestItem(
                    f"{_title(req)}: {text}", requirement_id=assessment.requirement_id
                ),
            )

    # Every reason must cite retrieved text or a code check (citation guard, again in code).
    for reason in proposal.reasons:
        unknown_cites = [c for c in reason.citations if c not in inputs.known_citations]
        if unknown_cites:
            found.add(
                "CITATION_INVALID",
                Severity.REVIEW,
                f"Reason {reason.code} cites what the check did not retrieve.",
                [run],
            )

    # The safest route so far; Ready's own conditions apply only to a route that is still Ready
    # or Client sign-off (they never turn a candidate request into a review).
    floor = Route.READY
    for condition in found.conditions:
        floor = safer(floor, _FLOOR[condition.severity])
    route = safer(proposed, floor)
    settings = inputs.settings
    if route in (Route.READY, Route.CLIENT_SIGNOFF):
        blockers: list[tuple[str, str, bool]] = []
        if settings is None:
            problem = inputs.settings_problem or "missing"
            blockers.append(
                (
                    "SETTINGS_UNAVAILABLE",
                    f"The client's settings could not be used ({problem}).",
                    True,
                )
            )
        elif not settings.automation_enabled:
            blockers.append(
                (
                    "AUTOMATION_OFF",
                    "The client's automation switch is off: every case is reviewed.",
                    False,
                )
            )
        if not inputs.triage and not inputs.requirements:
            blockers.append(
                ("NO_REQUIREMENTS", "The client's rule set has no required items.", True)
            )
        if "search_policy" not in inputs.tools_called:
            blockers.append(
                ("RULES_NOT_RETRIEVED", "No policy text was retrieved for the check.", False)
            )
        for gap in record_gaps:
            blockers.append((RECORD_INCOMPLETE, gap.text, False))
        for code, text, system in blockers:
            found.add(code, Severity.REVIEW, text, ["gate.ready"], system=system)
        if blockers:
            route = Route.NEEDS_REVIEW
        elif settings is not None and route is Route.READY and not settings.auto_approval_allowed:
            if settings.signoff.required:
                found.add(
                    "CLIENT_SIGNOFF_REQUIRED",
                    Severity.SIGNOFF,
                    "The client approves every placement itself: the case goes to the "
                    "client's HR for sign-off.",
                    ["gate.signoff"],
                )
                route = Route.CLIENT_SIGNOFF
            else:
                found.add(
                    "AUTO_APPROVAL_NOT_ALLOWED",
                    Severity.REVIEW,
                    "The client does not allow automatic approval; a coordinator approves.",
                    ["gate.auto_approval"],
                )
                route = Route.NEEDS_REVIEW
        if route is Route.CLIENT_SIGNOFF and (settings is None or not settings.signoff.required):
            found.add(
                "SIGNOFF_NOT_CONFIGURED",
                Severity.REVIEW,
                "The client has no sign-off step; a coordinator decides.",
                ["gate.signoff"],
            )
            route = Route.NEEDS_REVIEW
    requests = list(found.requests)
    if (
        route is Route.WAITING_ON_CANDIDATE
        and not requests
        and not infected
        and not inputs.candidate_draft_ids
    ):
        found.add(
            "WAITING_WITHOUT_REQUEST",
            Severity.REVIEW,
            "Nothing specific to ask the candidate for was found; a person decides.",
            ["gate.rules"],
        )
        route = Route.NEEDS_REVIEW

    reasons: list[Reason] = []
    for reason in [
        *proposal.reasons,
        *inputs.forced_reasons,
        *(c.reason() for c in found.conditions),
    ]:
        if not any(r.code == reason.code and r.citations == reason.citations for r in reasons):
            reasons.append(reason)
    urgent = False
    if settings is not None and inputs.start_date is not None:
        days = (
            inputs.working_days_to_start
            if inputs.working_days_to_start is not None
            else (inputs.start_date - inputs.today).days
        )
        urgent = days <= settings.urgent_window_working_days
    return GateDecision(
        proposed=proposed,
        route=route,
        reasons=tuple(reasons),
        conditions=tuple(found.conditions),
        items=tuple(items),
        requests=tuple(requests) if not frozen else (),
        resend_files=tuple(infected) if not frozen else (),
        infected_files=tuple(infected),
        frozen=frozen,
        system_issue=any(c.system for c in found.conditions),
        urgent=urgent,
        pending_deadlines=tuple(pending) if route is Route.READY else (),
    )
