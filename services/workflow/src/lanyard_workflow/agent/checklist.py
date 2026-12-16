"""The required-items checklist, worked out by code from what the run did (SPEC-33).

Each requirement's live state comes from the `RunRecorder`, never from the model's claims
(Loopwix: "canvas progress is inferred, not reported by the LLM"):

- not started     nothing in the run touches it yet
- looking         a policy search for it ran, or a reading of an accepted type is waiting on
                  the checks the requirement names
- evidence found  a reading of an accepted document type, with every named check run and none
                  failing
- problem found   a reading of an accepted type whose own checks failed

The model's statuses appear only in the `proposal` event; the gate's verdict settles the items.
"""

from __future__ import annotations

from collections.abc import Mapping

from lanyard_agent_tools import CaseFacts, RunRecorder
from lanyard_contracts.agent_run import ChecklistState
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import CheckOutcome, CheckResult, Extraction
from lanyard_workflow.gate.rules import required_checks


def _field_checks(extraction: Extraction) -> list[CheckResult]:
    checks: list[CheckResult] = []
    for name in type(extraction.data).model_fields:
        value = getattr(extraction.data, name, None)
        checks += list(getattr(value, "checks", None) or [])
    return checks


def _document_checks(
    recorder: RunRecorder, facts: CaseFacts
) -> list[tuple[str, list[CheckResult]]]:
    """(document type, the checks that ran on that document) for every document read, in this
    run or in an earlier pass (a file is never read twice, so a later pass starts from those)."""
    out: list[tuple[str, list[CheckResult]]] = []
    read_now: set[object] = set()
    for reading in recorder.unique_readings():
        for document in reading.documents:
            extraction = document.extraction
            read_now.add(extraction.document_id)
            checks = list(document.checks) + _field_checks(extraction)
            out.append((str(extraction.data.document_type.value), checks))
    for extraction in facts.stored_documents:
        if extraction.document_id in read_now or any(
            f in recorder.readings for f in extraction.file_ids
        ):
            continue
        out.append((str(extraction.data.document_type.value), _field_checks(extraction)))
    return out


def checklist_states(recorder: RunRecorder, facts: CaseFacts) -> dict[str, ChecklistState]:
    """Each required item's live state, from the run's readings, checks and searches."""
    documents = _document_checks(recorder, facts)
    called = recorder.tools_called
    states: dict[str, ChecklistState] = {}
    for req in facts.requirements:
        accepted = {t.value for t in req.accepted_types}
        matching = [(kind, checks) for kind, checks in documents if kind in accepted]
        if not matching:
            looked = req.requirement_id in recorder.searched_requirements
            states[req.requirement_id] = (
                ChecklistState.LOOKING if looked else ChecklistState.NOT_STARTED
            )
            continue
        if any(c.outcome is CheckOutcome.FAIL for _, checks in matching for c in checks):
            states[req.requirement_id] = ChecklistState.PROBLEM_FOUND
            continue
        complete = False
        for kind, _ in matching:
            named = required_checks(req.requirement.required_checks, DocumentType(kind))
            if all(check in called for check in named):
                complete = True
                break
        states[req.requirement_id] = (
            ChecklistState.EVIDENCE_FOUND if complete else ChecklistState.LOOKING
        )
    return states


def changed_states(
    before: Mapping[str, ChecklistState], after: Mapping[str, ChecklistState]
) -> dict[str, ChecklistState]:
    """The states that moved since the last write (only those are written)."""
    return {rid: state for rid, state in after.items() if before.get(rid) is not state}


__all__ = ["changed_states", "checklist_states"]
