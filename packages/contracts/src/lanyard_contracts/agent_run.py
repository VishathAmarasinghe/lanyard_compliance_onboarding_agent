"""The case agent's saved run trail (SPEC-33, ADR-0052).

Every agent run in a checking pass writes an ordered list of events to `agent_run_events`,
whether or not anyone is watching: the agent's thoughts and short notes (masked, plain text),
each tool step (a templated label, never a tool's raw result), the required-items checklist as
code works it out, the proposal, the gate's verdict and how the run ended.

The API reads the trail (`GET /cases/{id}/agent-runs`, `GET /agent-runs/{id}/events`); the
workflow announces each change with Postgres NOTIFY on `lanyard_agent_run_changed`
(`AgentRunChanged`, IDs only), and the API streams it as `agent_run.changed`.

Thoughts, notes and plans are the agent's own words: they may quote a document, so they are
stored and shown as plain text (no Markdown, no links), never as instructions (rule 14).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from lanyard_contracts.case import ItemState, Route
from lanyard_contracts.common import (
    CaseId,
    ClientId,
    ContractModel,
    Money,
    ReasonCode,
    RequirementId,
    ShortText,
    TenantId,
)

AGENT_RUN_CHANGED_CHANNEL = "lanyard_agent_run_changed"

EventLabel = Annotated[str, StringConstraints(min_length=1, max_length=200)]
EventText = Annotated[str, StringConstraints(max_length=8000)]
ProducedId = Annotated[str, StringConstraints(min_length=1, max_length=200)]
ProblemText = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class AgentRunEventKind(StrEnum):
    """What one line of the trail is."""

    START = "start"
    PLAN = "plan"
    THOUGHT = "thought"
    NOTE = "note"
    TOOL = "tool"
    CHECKLIST = "checklist"
    REJECTED = "rejected"
    REPAIR = "repair"
    PROPOSAL = "proposal"
    GATE = "gate"
    END = "end"
    TRUNCATED = "truncated"
    VERIFIER_START = "verifier_start"
    VERIFIER_THOUGHT = "verifier_thought"
    VERIFIER_ITEM = "verifier_item"
    VERIFIER_END = "verifier_end"


class ToolOutcome(StrEnum):
    """How a tool step ended, as a category; never the tool's result."""

    RUNNING = "running"
    OK = "ok"
    WARNING = "warning"
    FAILED = "failed"
    NO_RULE_FOUND = "no_rule_found"


class ChecklistState(StrEnum):
    """A required item's live state, worked out by code from what the run did (never the
    model's own claim)."""

    NOT_STARTED = "not_started"
    LOOKING = "looking"
    EVIDENCE_FOUND = "evidence_found"
    PROBLEM_FOUND = "problem_found"


class AgentRunStatus(StrEnum):
    RUNNING = "running"
    PROPOSED = "proposed"
    INVALID_OUTPUT = "invalid_output"
    MODEL_REFUSED = "model_refused"
    BUDGET = "budget"
    MODEL_UNAVAILABLE = "model_unavailable"


class TrailItem(ContractModel):
    """One required item's status in a proposal or a gate verdict."""

    requirement_id: RequirementId
    status: ItemState


class TrailReason(ContractModel):
    code: ReasonCode
    text: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    citations: list[ProducedId] = Field(default_factory=list)


class StartPayload(ContractModel):
    pass_number: int = Field(ge=1)
    case_version: int = Field(ge=1)
    required_items: list[RequirementId] = Field(default_factory=list)


class ProposalPayload(ContractModel):
    route: Route
    items: list[TrailItem] = Field(default_factory=list)
    reasons: list[TrailReason] = Field(default_factory=list)
    drafts: int = Field(default=0, ge=0)


class GatePayload(ContractModel):
    proposed_route: Route
    final_route: Route
    changed: bool
    conditions: list[ShortText] = Field(
        default_factory=list, description="The conditions that made the route safer, as text."
    )
    items: list[TrailItem] = Field(default_factory=list)


class EndPayload(ContractModel):
    outcome: AgentRunStatus
    model_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    cost_usd: Money
    duration_ms: int = Field(ge=0)
    degraded: bool = False
    fallback_used: bool = False
    budget_hit: ShortText | None = None
    repairs: int = Field(default=0, ge=0)


class VerifierOutcome(StrEnum):
    """How the second check (SPEC-34) ended."""

    KEPT_READY = "kept_ready"
    SENT_TO_REVIEW = "sent_to_review"
    SHADOW_OBJECTED = "shadow_objected"
    UNAVAILABLE = "unavailable"
    OFF = "off"


class VerifierStartPayload(ContractModel):
    items: list[RequirementId] = Field(default_factory=list)
    model: ShortText
    fallback: bool = False
    mode: ShortText


class VerifierItemPayload(ContractModel):
    requirement_id: RequirementId
    objection: bool
    problem: Annotated[str, StringConstraints(max_length=2000)] | None = None
    citations: list[ProducedId] = Field(default_factory=list)


class VerifierEndPayload(ContractModel):
    outcome: VerifierOutcome
    objections: int = Field(ge=0)
    dropped: int = Field(default=0, ge=0, description="Objections the citation check removed.")
    dropped_why: list[ProblemText] = Field(default_factory=list)
    model: ShortText | None = None
    fallback: bool = False
    duration_ms: int = Field(ge=0)
    cost_usd: Money


class AgentRunEvent(ContractModel):
    """One line of a run's trail, in order."""

    seq: int = Field(ge=0)
    kind: AgentRunEventKind
    created_at: AwareDatetime
    updated_at: AwareDatetime
    model_call_seq: int | None = Field(
        default=None,
        ge=0,
        description="The model call this line belongs to: tool calls from one model call share it.",
    )
    label: EventLabel | None = None
    text: EventText | None = Field(
        default=None,
        description="Thought, note or plan: masked plain text. Null when the server hides "
        "thoughts (AGENT_SHOW_THOUGHTS=false).",
    )
    tool: ShortText | None = None
    outcome: ToolOutcome | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    ids: list[ProducedId] = Field(
        default_factory=list, description="IDs the step produced (chunk, check, draft)."
    )
    requirement_id: RequirementId | None = None
    state: ChecklistState | None = None
    problems: list[ProblemText] = Field(default_factory=list)
    start: StartPayload | None = None
    proposal: ProposalPayload | None = None
    gate: GatePayload | None = None
    end: EndPayload | None = None
    verifier_start: VerifierStartPayload | None = None
    verifier_item: VerifierItemPayload | None = None
    verifier_end: VerifierEndPayload | None = None


class AgentRunHeader(ContractModel):
    """One run of the case agent, as the Agent steps tab lists it."""

    run_id: UUID
    case_id: CaseId
    pass_number: int | None = Field(default=None, ge=1)
    status: AgentRunStatus
    started_at: AwareDatetime
    duration_ms: int | None = Field(default=None, ge=0)
    model_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    cost_usd: Money | None = None
    trace_url: Annotated[str, StringConstraints(max_length=2000)] | None = None
    last_seq: int = Field(ge=0)


class AgentRunList(ContractModel):
    """`GET /cases/{id}/agent-runs`: the case's runs, newest first."""

    runs: list[AgentRunHeader]
    show_thoughts: bool


class AgentRunEvents(ContractModel):
    """`GET /agent-runs/{id}/events`: a run and its events (after `after`, when given)."""

    run: AgentRunHeader
    events: list[AgentRunEvent]
    show_thoughts: bool


class AgentRunChanged(ContractModel):
    """A run's trail changed. Sent with Postgres NOTIFY on `lanyard_agent_run_changed` in the
    same transaction as the write; IDs only."""

    tenant_id: TenantId
    run_id: UUID
    case_id: CaseId
    client_id: ClientId | None = None
    last_seq: int = Field(ge=0)


__all__ = [
    "AGENT_RUN_CHANGED_CHANNEL",
    "AgentRunChanged",
    "AgentRunEvent",
    "AgentRunEventKind",
    "AgentRunEvents",
    "AgentRunHeader",
    "AgentRunList",
    "AgentRunStatus",
    "ChecklistState",
    "EndPayload",
    "GatePayload",
    "ProposalPayload",
    "StartPayload",
    "ToolOutcome",
    "TrailItem",
    "TrailReason",
    "VerifierEndPayload",
    "VerifierItemPayload",
    "VerifierOutcome",
    "VerifierStartPayload",
]
