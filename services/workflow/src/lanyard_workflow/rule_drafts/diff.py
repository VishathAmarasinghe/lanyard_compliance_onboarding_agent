"""The draft against the rules in force (SPEC-36 §4), and the client layer it proposes.

Each drafted requirement is `added` (a new client item), `tightens` (it reuses an inherited
item's ID), `changed` or `unchanged` (the client's own item with that ID). Every client item in
force that the draft does not mention is `kept`: the policy drafted from may not be the only
one, so nothing is removed without a person doing it in the form. Inherited items the policy
only repeated are `repeats`, dropped with a note.

The proposed client layer is the drafted requirements and the kept ones, in that order: that is
what "Open in form" loads, what the boundary backtest judges and what the replay re-runs.
"""

from __future__ import annotations

from lanyard_contracts.rule_drafts import (
    DiffEntry,
    DraftRequirement,
    FieldChange,
    RequirementChange,
)
from lanyard_contracts.settings import Requirement

from lanyard_workflow.rule_drafts.layers import RulesInForce
from lanyard_workflow.rule_drafts.validation import DraftBook


def _list(values: list[str]) -> str:
    return ", ".join(values) if values else "—"


def describe(requirement: Requirement) -> dict[str, str]:
    """Each compared field of a requirement as text for people."""
    conditions = requirement.conditions
    kinds = sorted({requirement.document_type.value, *(t.value for t in conditions.accepted_types)})
    return {
        "title": requirement.title,
        "document_type": requirement.document_type.value,
        "conditions.accepted_types": _list(kinds),
        "contract_types": (
            _list(sorted(c.value for c in requirement.contract_types))
            if requirement.contract_types
            else "all"
        ),
        "conditions.max_age_days": (
            str(conditions.max_age_days) if conditions.max_age_days else "no limit"
        ),
        "conditions.pending_allowed_until_day": (
            str(conditions.pending_allowed_until_day)
            if conditions.pending_allowed_until_day
            else "before the start"
        ),
        "required_checks": _list(sorted(requirement.required_checks)),
        "coordinator_verification": "yes" if requirement.coordinator_verification else "no",
    }


def field_changes(before: Requirement, after: Requirement) -> list[FieldChange]:
    old, new = describe(before), describe(after)
    return [
        FieldChange(field=name, before=old[name][:500], after=new[name][:500])
        for name in old
        if old[name] != new[name]
    ]


def diff(book: DraftBook, rules: RulesInForce) -> list[DiffEntry]:
    out: list[DiffEntry] = []
    own = rules.client
    for draft in book.requirements.values():
        req = draft.requirement
        before = own.get(req.requirement_id) if own is not None else None
        if before is not None:
            changes = field_changes(before, req)
            out.append(
                DiffEntry(
                    requirement_id=req.requirement_id,
                    title=req.title,
                    change=RequirementChange.CHANGED if changes else RequirementChange.UNCHANGED,
                    fields=changes,
                )
            )
        elif draft.tightens is not None:
            inherited = rules.inherited(req.requirement_id)
            base = inherited[-1][1] if inherited else req
            out.append(
                DiffEntry(
                    requirement_id=req.requirement_id,
                    title=req.title,
                    change=RequirementChange.TIGHTENS,
                    layer=draft.tightens.layer,
                    fields=field_changes(base, req),
                )
            )
        else:
            out.append(
                DiffEntry(
                    requirement_id=req.requirement_id,
                    title=req.title,
                    change=RequirementChange.ADDED,
                )
            )
    if own is not None:
        for req in own.requirements:
            if req.requirement_id not in book.requirements:
                out.append(
                    DiffEntry(
                        requirement_id=req.requirement_id,
                        title=req.title,
                        change=RequirementChange.KEPT,
                        note=(
                            f"In force in version {own.version}; the selected policy does not "
                            "mention it, so the draft keeps it. Remove it in the form if it no "
                            "longer applies."
                        ),
                    )
                )
    out.extend(entry for rid, entry in book.repeats.items() if rid not in book.requirements)
    return out


def proposed_client_layer(book: DraftBook, rules: RulesInForce) -> list[Requirement]:
    """The client layer the draft proposes: drafted requirements, then the kept ones."""
    drafted: list[DraftRequirement] = list(book.requirements.values())
    out = [d.requirement for d in drafted]
    if rules.client is not None:
        out += [r for r in rules.client.requirements if r.requirement_id not in book.requirements]
    return out
