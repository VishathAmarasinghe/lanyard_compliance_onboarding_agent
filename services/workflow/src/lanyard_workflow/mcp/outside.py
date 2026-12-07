"""The agent run's side of outside tools (SPEC-32 section 6): the toolset for one run, the case
values its context inputs read, and what each call leaves in the run's records.

An outside call is recorded as a tool call (outcome and time) but never as an outage: a vendor
that is down does not force the case to review; the model decides with what it has. A result
that tries to instruct the system adds a failed `security` check, so the run raises the
injection flag like a document would (R14-4).
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from typing import Any

from lanyard_agent_tools import CaseFacts, RunRecorder
from lanyard_agent_tools.recorder import ToolCall
from lanyard_checks.results import failed

from lanyard_workflow.mcp.agent_tools import McpToolset, OutsideCall
from lanyard_workflow.mcp.gateway import CallBudget
from lanyard_workflow.mcp.mapping import CaseValues, case_fields, document_values


def values_of(facts: CaseFacts, recorder: RunRecorder | None) -> CaseValues:
    placement, candidate = facts.placement, facts.candidate
    stored = itertools.chain.from_iterable(facts.stored_extractions.values())
    read_now = recorder.extractions.values() if recorder is not None else ()
    return CaseValues(
        fields=case_fields(
            case_id=facts.case_id,
            client_name=facts.client_name,
            candidate_name=candidate.full_name if candidate else None,
            candidate_email=candidate.email if candidate else None,
            role=placement.role if placement else None,
            start_date=placement.start_date if placement else None,
            end_date=placement.end_date if placement else None,
            contract_type=placement.contract_type if placement else None,
            country=placement.country if placement else facts.settings.country.value,
            location=placement.location if placement else None,
            placement_ref=None,
        ),
        documents=document_values([*stored, *read_now]),
    )


def record_outside(recorder: RunRecorder, call: OutsideCall) -> None:
    recorder.tool_calls.append(ToolCall(call.name, "mcp", call.outcome, call.duration_ms))
    if call.injection:
        quote = call.injection[0][1][:300]
        recorder.add_checks(
            [
                failed(
                    "security",
                    f"outside:{call.name}",
                    f"An outside tool's result holds text that tries to instruct the system: "
                    f"“{quote}”. It was treated as data.",
                )
            ]
        )


def outside_toolset(
    gateway: Any,
    tools: Sequence[Any],
    *,
    facts: CaseFacts,
    recorder: RunRecorder,
    caller: str,
) -> McpToolset | None:
    if gateway is None or not tools:
        return None
    return McpToolset(
        gateway=gateway,
        tools=list(tools),
        tenant_id=facts.tenant_id,
        client_id=facts.client_id,
        case_id=facts.case_id,
        caller=caller,
        budget=CallBudget(gateway.settings.case_call_budget),
        values=lambda: values_of(facts, recorder),
        on_call=lambda call: record_outside(recorder, call),
    )


__all__ = ["outside_toolset", "record_outside", "values_of"]
