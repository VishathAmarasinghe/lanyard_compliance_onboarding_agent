"""The checks on one proposed requirement, in code, as the agent proposes it (SPEC-36 §3).

`check_proposal` accepts a requirement only when:

1. every citation is a tag of the selected policy and every quoted phrase is in that clause
   (case and punctuation ignored, as the case agent's quote check);
2. every number (`max_age_days`, `pending_allowed_until_day`) is a period in the cited text,
   in days or converted by the fixed table (`periods`), and an age limit is on a document type
   the gate can date (one with an issue date);
3. every required check is a code check the case agent runs;
4. it removes and loosens nothing inherited: a requirement for a document an inherited item
   already covers must reuse that item's ID (ADR-0055), and is checked field by field
   (`weakened_fields`); a looser field is recorded as a conflict for the reviewer, never
   drafted; a requirement that only repeats the inherited item is dropped with a note;
5. it reuses the ID of the client's own item for the same document, and fits the contract.

Anything else comes back as a refusal the model can act on. Nothing here talks to a model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Literal

from lanyard_agent_tools import REGISTRY
from lanyard_contracts.api import ToolRisk
from lanyard_contracts.common import NOT_REQUIREMENT_TYPES, ContractType, DocumentType
from lanyard_contracts.rule_drafts import (
    AgeConversion,
    DiffEntry,
    DraftCitation,
    DraftConflict,
    DraftRequirement,
    InheritedItem,
    RequirementChange,
)
from lanyard_contracts.settings import (
    Requirement,
    RequirementConditions,
    RuleLayer,
    weakened_fields,
)
from lanyard_read_document.schemas import DATA_MODELS
from pydantic import ValidationError

from lanyard_workflow.rule_drafts.layers import Layer, RulesInForce, accepted, contracts_overlap
from lanyard_workflow.rule_drafts.periods import matching_period, periods_listed
from lanyard_workflow.rule_drafts.sources import PolicySources

KNOWN_CHECKS: frozenset[str] = frozenset(
    spec.name
    for spec in REGISTRY
    if spec.risk is ToolRisk.CODE_CHECK or spec.name.startswith("check_")
)
"""The checks a requirement may require: the case agent's code checks (the gate requires each
to have run before the item can be satisfied, so an unknown name would block every case)."""

AGE_TYPES: frozenset[DocumentType] = frozenset(
    kind for kind, model in DATA_MODELS.items() if "issue_date" in model.model_fields
)
"""The document types the gate can date: an age limit counts from the issue date."""

NOT_DOCUMENTS = NOT_REQUIREMENT_TYPES  # unknown, joiner roster, supporting (SPEC-37)

_NORMAL = re.compile(r"[^\w]+")


def normal(value: str) -> str:
    """Case and punctuation ignored, as the case agent's quote check."""
    return " ".join(_NORMAL.sub(" ", value.casefold()).split())


@dataclass(frozen=True)
class CitedQuote:
    tag: str
    quotes: tuple[str, ...]


@dataclass(frozen=True)
class Proposal:
    """What the model proposed with `draft_requirement`, already shaped by its arguments."""

    requirement_id: str
    title: str
    document_type: DocumentType
    citations: tuple[CitedQuote, ...]
    accepted_types: tuple[DocumentType, ...] = ()
    contract_types: tuple[ContractType, ...] = ()
    max_age_days: int | None = None
    pending_allowed_until_day: int | None = None
    required_checks: tuple[str, ...] = ()
    rationale: str | None = None


@dataclass(frozen=True)
class Outcome:
    kind: Literal["accepted", "refused", "conflict", "repeats"]
    message: str
    requirement: DraftRequirement | None = None
    conflicts: tuple[DraftConflict, ...] = ()
    repeat: DiffEntry | None = None


@dataclass
class DraftBook:
    """What the agent has drafted so far in this run (held in memory; stored at the end)."""

    requirements: dict[str, DraftRequirement] = field(default_factory=dict)
    conflicts: list[DraftConflict] = field(default_factory=list)
    repeats: dict[str, DiffEntry] = field(default_factory=dict)


def _refused(message: str) -> Outcome:
    return Outcome(kind="refused", message=message)


def _layer_name(layer: Layer) -> str:
    return "country" if layer.layer is RuleLayer.COUNTRY else layer.layer.value


def resolve_citations(
    citations: tuple[CitedQuote, ...], sources: PolicySources
) -> tuple[list[DraftCitation], list[str]] | str:
    """The citations as stored, and the cited texts; or why they are refused: every tag is a
    passage of the selected policy and every quote is in that passage."""
    out: list[DraftCitation] = []
    texts: list[str] = []
    if not citations:
        return "Cite at least one clause of the selected policy (its P# tag) with its words."
    for cited in citations:
        chunk = sources.chunks.get(cited.tag)
        if chunk is None:
            return (
                f"{cited.tag} is not a passage of the selected policy; cite a P# tag from "
                "list_policy_sections or search_policy."
            )
        body = normal(chunk.text)
        quotes = [q.strip() for q in cited.quotes if q.strip()]
        if not quotes:
            return f"Quote the words of {cited.tag} the requirement rests on."
        for quote in quotes:
            if not normal(quote) or normal(quote) not in body:
                return (
                    f"The quote “{quote[:120]}” is not in {cited.tag}. Quote the clause's own "
                    "words exactly."
                )
        out.append(chunk.citation(quotes))
        texts.append(chunk.text)
    return out, texts


def _numbers(
    proposal: Proposal, kinds: frozenset[DocumentType], texts: list[str]
) -> list[AgeConversion] | str:
    conversions: list[AgeConversion] = []
    if proposal.max_age_days is not None:
        undated = sorted(k.value for k in kinds - AGE_TYPES)
        if undated:
            return (
                f"An age limit cannot be checked on {', '.join(undated)}: the gate counts age "
                "from the issue date, and that document has none. Leave max_age_days empty "
                "and record the clause with note_policy_point."
            )
        found = matching_period(proposal.max_age_days, texts)
        if found is None:
            return (
                f"max_age_days {proposal.max_age_days} is not a period in the cited text "
                f"(periods there: {periods_listed(texts)}). Use the days of one of them, "
                "or leave it empty."
            )
        conversions.append(
            AgeConversion(field="max_age_days", phrase=found.phrase[:200], days=found.days or 1)
        )
    if proposal.pending_allowed_until_day is not None:
        found = matching_period(proposal.pending_allowed_until_day, texts)
        if found is None:
            return (
                f"pending_allowed_until_day {proposal.pending_allowed_until_day} is not a "
                f"period in the cited text (periods there: {periods_listed(texts)})."
            )
        conversions.append(
            AgeConversion(
                field="pending_allowed_until_day", phrase=found.phrase[:200], days=found.days or 1
            )
        )
    return conversions


def _build(proposal: Proposal, *, checks: list[str], coordinator: bool) -> Requirement | str:
    accepted_types = list(dict.fromkeys(proposal.accepted_types))
    if accepted_types and proposal.document_type not in accepted_types:
        accepted_types.insert(0, proposal.document_type)
    if len(accepted_types) == 1:
        accepted_types = []
    try:
        return Requirement(
            requirement_id=proposal.requirement_id,
            title=proposal.title.strip(),
            document_type=proposal.document_type,
            contract_types=list(dict.fromkeys(proposal.contract_types)),
            conditions=RequirementConditions(
                max_age_days=proposal.max_age_days,
                accepted_types=accepted_types,
                pending_allowed_until_day=proposal.pending_allowed_until_day,
            ),
            required_checks=checks,
            coordinator_verification=coordinator,
        )
    except ValidationError as error:
        first = error.errors(include_url=False, include_input=False)[0]
        where = ".".join(str(p) for p in first["loc"]) or "requirement"
        return f"The requirement is not valid ({where}: {first['msg']})."


def same_rule(a: Requirement, b: Requirement) -> bool:
    """Whether two requirements ask for the same thing (the title aside)."""
    return (
        accepted(a) == accepted(b)
        and set(a.contract_types) == set(b.contract_types)
        and a.conditions.max_age_days == b.conditions.max_age_days
        and a.conditions.pending_allowed_until_day == b.conditions.pending_allowed_until_day
        and set(a.required_checks) == set(b.required_checks)
        and a.coordinator_verification == b.coordinator_verification
    )


def _overlapping(
    candidate: Requirement, items: list[tuple[str, Requirement]]
) -> list[tuple[str, Requirement]]:
    """The items (with their layer's name) that ask for the same document for some placement."""
    return [
        (label, req)
        for label, req in items
        if req.requirement_id != candidate.requirement_id
        and accepted(req) & accepted(candidate)
        and contracts_overlap(req, candidate)
    ]


def _named(items: list[tuple[str, Requirement]]) -> str:
    return "; ".join(f"{req.requirement_id} (“{req.title}”)" for _, req in items)


def check_proposal(
    proposal: Proposal,
    *,
    client_id: str,
    rules: RulesInForce,
    sources: PolicySources,
    book: DraftBook,
) -> Outcome:
    """Accept, refuse, record as a conflict or drop as a repeat (module docstring)."""
    kinds = frozenset({proposal.document_type, *proposal.accepted_types})
    bad = sorted(k.value for k in kinds & NOT_DOCUMENTS)
    if bad:
        return _refused(f"{', '.join(bad)} is not a document a requirement can ask for.")
    cited = resolve_citations(proposal.citations, sources)
    if isinstance(cited, str):
        return _refused(cited)
    citations, texts = cited
    unknown = sorted(set(proposal.required_checks) - KNOWN_CHECKS)
    if unknown:
        return _refused(
            f"Unknown check {', '.join(unknown)}. A required check must be one of: "
            f"{', '.join(sorted(KNOWN_CHECKS))}; or leave required_checks empty."
        )
    conversions = _numbers(proposal, kinds, texts)
    if isinstance(conversions, str):
        return _refused(conversions)

    rid = proposal.requirement_id
    inherited = rules.inherited(rid)
    own = rules.client.get(rid) if rules.client is not None else None
    if inherited:
        return _tighten(proposal, inherited=inherited, citations=citations, conversions=conversions)
    if not rid.startswith(f"{client_id}."):
        return _refused(
            f"{rid} is neither an inherited item's ID nor this client's: a new requirement's ID "
            f"is '{client_id}.<item>', for example '{client_id}.police_clearance'."
        )
    checks = list(dict.fromkeys(proposal.required_checks))
    built = _build(
        proposal, checks=checks, coordinator=own.coordinator_verification if own else False
    )
    if isinstance(built, str):
        return _refused(built)
    covered = _overlapping(
        built, [(_layer_name(layer), req) for layer, req in rules.inherited_items()]
    )
    if covered:
        return _refused(
            f"The {covered[0][0]} layer already requires this document: "
            f"{_named(covered)}. To make it stricter for this "
            "client, draft it again with that requirement_id (the inherited ID); if the policy "
            "asks for nothing more, there is nothing to draft."
        )
    clients = list(rules.client.requirements) if rules.client is not None else []
    mine = _overlapping(built, [("client", req) for req in clients])
    if mine:
        return _refused(
            f"This client already has {_named(mine[:1])} for this document; draft it "
            "with that requirement_id to change it."
        )
    drafted = _overlapping(built, [("draft", d.requirement) for d in book.requirements.values()])
    if drafted:
        return _refused(
            f"You already drafted {_named(drafted[:1])} for this document; draft it "
            "again with that requirement_id to change it."
        )
    return Outcome(
        kind="accepted",
        message=(
            f"Drafted {rid}"
            + (
                "; " + ", ".join(f"{c.phrase} = {c.days} days" for c in conversions)
                if conversions
                else ""
            )
            + "."
        ),
        requirement=DraftRequirement(
            requirement=built,
            citations=citations,
            conversions=conversions,
            rationale=proposal.rationale,
        ),
    )


def _tighten(
    proposal: Proposal,
    *,
    inherited: list[tuple[Layer, Requirement]],
    citations: list[DraftCitation],
    conversions: list[AgeConversion],
) -> Outcome:
    """A requirement that reuses an inherited ID: stricter on some field, or a conflict, or a
    repeat. A field the policy is silent on keeps the inherited value (an omission is not a
    loosening): the strictest inherited age limit, every inherited check, and the
    coordinator's verification."""
    lowers = [req for _, req in inherited]
    top_layer, top = inherited[-1]
    checks = list(
        dict.fromkeys([*proposal.required_checks, *(c for r in lowers for c in r.required_checks)])
    )
    ages = [r.conditions.max_age_days for r in lowers if r.conditions.max_age_days]
    filled = proposal
    if proposal.max_age_days is None and ages:
        filled = replace(proposal, max_age_days=min(ages))
    built = _build(
        filled, checks=checks, coordinator=any(r.coordinator_verification for r in lowers)
    )
    if isinstance(built, str):
        return _refused(built)
    conflicts: list[DraftConflict] = []
    for layer, lower in inherited:
        for weak in weakened_fields(lower, built):
            name = _layer_name(layer)
            conflicts.append(
                DraftConflict(
                    requirement_id=lower.requirement_id,
                    layer=layer.layer,
                    field=weak.field,
                    text=(
                        f"{proposal.title.strip()[:150]}: the policy is looser than the {name} "
                        f"item “{lower.title}” ({lower.requirement_id}), whose rule "
                        f"{weak.message}. The {name} rule stays; follow it up with the client "
                        "if the policy should change."
                    )[:2000],
                    citations=citations,
                )
            )
    if conflicts:
        fields = ", ".join(dict.fromkeys(c.field or "" for c in conflicts))
        return Outcome(
            kind="conflict",
            message=(
                f"Recorded as a conflict for the reviewer: on {fields} the policy is looser "
                f"than {top.requirement_id}, which stays as it is. Do not draft it again."
            ),
            conflicts=tuple(conflicts),
        )
    if same_rule(built, top):
        return Outcome(
            kind="repeats",
            message=(
                f"{top.requirement_id} already asks for exactly this in the "
                f"{_layer_name(top_layer)} layer; nothing to add. Move on."
            ),
            repeat=DiffEntry(
                requirement_id=top.requirement_id,
                title=top.title,
                change=RequirementChange.REPEATS,
                layer=top_layer.layer,
                note=(
                    f"The policy repeats the {_layer_name(top_layer)} item; it applies already, "
                    "so the draft leaves it out."
                ),
            ),
        )
    return Outcome(
        kind="accepted",
        message=(
            f"Drafted {built.requirement_id}, tightening the {_layer_name(top_layer)} item"
            + (
                "; " + ", ".join(f"{c.phrase} = {c.days} days" for c in conversions)
                if conversions
                else ""
            )
            + "."
        ),
        requirement=DraftRequirement(
            requirement=built,
            citations=citations,
            conversions=conversions,
            tightens=InheritedItem(
                layer=top_layer.layer,  # type: ignore[arg-type]
                version=top_layer.version,
                title=top.title,
            ),
            rationale=proposal.rationale,
        ),
    )
