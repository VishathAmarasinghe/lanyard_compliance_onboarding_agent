"""The message envelope every command and event travels in (architecture section 17).

Each event type has its own envelope class in `lanyard_contracts.events`, with `type` fixed
to one value and `payload` typed. This module holds the fields they share.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from lanyard_contracts.common import CaseId, ContractModel, TenantId, Traceparent

IdempotencyKey = Annotated[
    str,
    StringConstraints(min_length=1, max_length=255),
    Field(description="Unique per effect, for example 'TB-2026-0142:review:7'."),
]

CaseVersion = Annotated[int, Field(ge=0, description="The case version the sender expects.")]


class EnvelopeBase(ContractModel):
    """Fields shared by every envelope. Consumers deduplicate on `message_id`."""

    message_id: UUID
    schema_version: Literal[1] = 1
    tenant_id: TenantId
    case_id: CaseId | None = None
    expected_case_version: CaseVersion | None = Field(
        default=None, description="Set on events that act on an existing case; stale ones drop."
    )
    occurred_at: AwareDatetime
    traceparent: Traceparent | None = None
    idempotency_key: IdempotencyKey


class CaseEnvelopeBase(EnvelopeBase):
    """An envelope that always belongs to a case."""

    case_id: CaseId


class VersionedCaseEnvelopeBase(CaseEnvelopeBase):
    """A case envelope that must be dropped if the case has moved on (ordering, section 17)."""

    expected_case_version: CaseVersion


__all__ = [
    "CaseEnvelopeBase",
    "CaseVersion",
    "EnvelopeBase",
    "IdempotencyKey",
    "VersionedCaseEnvelopeBase",
]
