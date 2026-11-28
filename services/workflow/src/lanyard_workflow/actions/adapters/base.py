"""What every action adapter shares (architecture section 19, `ActionAdapter`).

An adapter performs one kind of outbound action and returns the ID the outside system gave it.
The action runner (`lanyard_workflow.actions.runner`) owns exactly-once: it claims the action's
idempotency key in Postgres before calling an adapter, and stores the external ID after. An
adapter that can check whether an earlier attempt already happened (the spreadsheet searches its
key column) does so in `reconcile`; one that cannot returns None, and the action is marked
unknown and dead-lettered for a person instead of being sent twice.

Errors tell the runner whether the outside world may have been touched:

- `NotPerformed`: certainly nothing happened (a refused connection); safe to retry.
- a `PermanentError` raised before any call (`RecipientNotAllowed`, `AdapterConfigError`):
  nothing happened and a retry cannot help; dead-lettered.
- anything else: the outcome is unknown; the next attempt reconciles first.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol
from uuid import UUID

from lanyard_contracts.common import ActionType
from lanyard_contracts.settings import ClientSettings
from py_common.messaging.errors import PermanentError


@dataclass(frozen=True)
class ActionContext:
    """Which action this is. The idempotency key is unique per effect."""

    tenant_id: str
    case_id: str
    action_id: UUID
    idempotency_key: str


@dataclass(frozen=True)
class CaseContext:
    """What the runner knows about the case, from Postgres, to check an action against."""

    case_id: str
    client_id: str | None
    client_name: str | None
    settings: ClientSettings | None
    placement_id: UUID | None
    candidate_name: str | None
    candidate_email: str | None
    hr_contacts: frozenset[str] = frozenset()
    role: str | None = None
    start_date: date | None = None
    last_message_id: str | None = None
    references: tuple[str, ...] = ()
    provider_thread_id: str | None = None
    signoff_token_id: UUID | None = None
    """The case's open sign-off token, for the link in the sign-off request (SPEC-18)."""


@dataclass(frozen=True)
class AdapterResult:
    """What the outside system said: its ID for the effect, and details for the case history."""

    external_id: str | None
    message_id: str | None = None
    details: Mapping[str, str] = field(default_factory=dict)


class ActionAdapter(Protocol):
    action_type: ActionType

    async def perform(
        self, ctx: ActionContext, action: Any, case: CaseContext
    ) -> AdapterResult: ...

    async def reconcile(
        self, ctx: ActionContext, action: Any, case: CaseContext
    ) -> AdapterResult | None: ...


class NotPerformed(RuntimeError):  # noqa: N818 - reads as a state
    """Certainly not performed (the outside system was never reached); safe to retry."""


class OutcomeUnknown(PermanentError):  # noqa: N818 - a state, read as "the outcome is unknown"
    """An earlier attempt may have performed the action and the adapter cannot check.

    Retrying could send twice, so the message goes to the dead-letter queue for a person.
    """


class RecipientNotAllowed(PermanentError):  # noqa: N818 - reads as a refusal
    """An email to an address that is not the case's candidate or the client's HR contact."""


class AdapterConfigError(PermanentError):
    """The adapter is not configured for this action (missing credential, spreadsheet...)."""
