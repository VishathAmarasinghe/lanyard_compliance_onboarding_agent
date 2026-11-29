"""The live activity board (SPEC-29, ADR-0046).

A card is one arrival (an email, a coordinator's upload) or one piece of work Lanyard starts
itself (a timer, a re-check after a decision, an outbound action), with its steps in order.
Cards carry no document text, extracted values, email bodies, prompts or model output: the
subject is masked at the source, and step results are written from fixed templates.

The API reads cards through `api_activity` (`GET /v1/activity`); the workers announce each change
with Postgres NOTIFY on `lanyard_activity_changed` (`ActivityChanged`, IDs only), and the API
streams it to the web app as `activity.changed`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from lanyard_contracts.common import (
    CaseId,
    ClientId,
    ContractModel,
    EmailAddress,
    ShortText,
    TenantId,
)

ACTIVITY_CHANGED_CHANNEL = "lanyard_activity_changed"

StepLabel = Annotated[str, StringConstraints(min_length=1, max_length=200)]
StepDetail = Annotated[str, StringConstraints(min_length=1, max_length=500)]
ActivityUrl = Annotated[str, StringConstraints(max_length=2000, pattern=r"^https?://[^\s]+$")]


class ActivityKind(StrEnum):
    """What started the card."""

    EMAIL = "email"
    UPLOAD = "upload"
    TIMER = "timer"
    RECHECK = "recheck"
    SEND = "send"


class ActivityStatus(StrEnum):
    """Where the card is. `stalled` is also shown for a card still running past the stall time."""

    RUNNING = "running"
    DONE = "done"
    NOT_ACCEPTED = "not_accepted"
    FAILED = "failed"
    STALLED = "stalled"


class ActivityStepStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    WARNING = "warning"
    FAILED = "failed"


class ActivityStage(StrEnum):
    """The step's place in the flow; the web app picks the icon from it."""

    RECEIVED = "received"
    SCANNED = "scanned"
    MATCHED = "matched"
    AGENT = "agent"
    TOOL = "tool"
    DECIDED = "decided"
    ACTIONS = "actions"
    TIMER = "timer"
    REVIEW = "review"
    SIGNOFF = "signoff"
    SENDING = "sending"
    FINISHED = "finished"


class ActivityStep(ContractModel):
    """One step of a card, in order."""

    seq: int = Field(ge=1)
    stage: ActivityStage
    status: ActivityStepStatus
    label: StepLabel
    detail: StepDetail | None = Field(
        default=None, description="A one-line result, from a fixed template; never document text."
    )
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class ActivityItem(ContractModel):
    """One card on the board."""

    id: UUID
    kind: ActivityKind
    status: ActivityStatus
    title: ShortText
    sender: EmailAddress | None = None
    subject: ShortText | None = Field(default=None, description="Masked at the source.")
    file_count: int | None = Field(default=None, ge=0)
    case_id: CaseId | None = None
    client_id: ClientId | None = None
    client_name: ShortText | None = None
    outcome: StepDetail | None = Field(
        default=None, description="How it ended, in plain words; null while running."
    )
    trace_url: ActivityUrl | None = None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    updated_at: AwareDatetime
    steps: list[ActivityStep] = Field(default_factory=list)


class ActivityListResponse(ContractModel):
    """`GET /activity`: what is running now and what finished within the window, newest first."""

    in_progress: list[ActivityItem]
    done: list[ActivityItem]
    retention_hours: int = Field(ge=1, description="How long a finished card stays on the board.")
    stall_minutes: int = Field(ge=1, description="A running card older than this shows Stalled.")
    generated_at: AwareDatetime


class ActivityChanged(ContractModel):
    """A card changed. Sent with Postgres NOTIFY on `lanyard_activity_changed` in the same
    transaction as the change; the API streams it as `activity.changed`. IDs only: the web app
    refetches the card it may see."""

    tenant_id: TenantId
    activity_id: UUID
    client_id: ClientId | None = Field(default=None, description="Null in triage or before a case.")
    has_case: bool = Field(description="False for a card with no case (seen by leads and admins).")
    changed_at: AwareDatetime


__all__ = [
    "ACTIVITY_CHANGED_CHANNEL",
    "ActivityChanged",
    "ActivityItem",
    "ActivityKind",
    "ActivityListResponse",
    "ActivityStage",
    "ActivityStatus",
    "ActivityStep",
    "ActivityStepStatus",
]
