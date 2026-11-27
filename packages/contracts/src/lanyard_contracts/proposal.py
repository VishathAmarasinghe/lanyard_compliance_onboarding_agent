"""The agent's proposal contract (architecture section 9).

The agent ends every run by calling `propose_route` with a `ProposedRoute`. It only proposes:
the policy gate decides, and the workflow changes state and runs the actions.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from lanyard_contracts.case import ItemState, ItemStatus, Reason, Route
from lanyard_contracts.common import ActionType, ContractModel, EmailPurpose, ReasonCode
from lanyard_contracts.events import Recipient


class ProposedAction(ContractModel):
    """An action the agent proposes. Types only: the harness adds idempotency keys."""

    type: ActionType
    recipient: Recipient | None = Field(default=None, description="Required for send_email.")
    email_purpose: EmailPurpose | None = Field(default=None, description="Required for send_email.")
    draft_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = Field(
        default=None, description="The draft written by `draft_email`, for send_email."
    )
    reason_codes: list[ReasonCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def _email_fields_only_for_email(self) -> Self:
        email_fields = (self.recipient, self.email_purpose, self.draft_id)
        if self.type is ActionType.SEND_EMAIL:
            if self.recipient is None or self.email_purpose is None:
                raise ValueError("send_email needs recipient and email_purpose")
        elif any(value is not None for value in email_fields):
            raise ValueError("recipient, email_purpose and draft_id are only for send_email")
        return self


class ProposedRoute(ContractModel):
    """The structured proposal that ends an agent run. Every route carries cited reasons."""

    route: Route
    items: list[ItemStatus]
    reasons: list[Reason] = Field(min_length=1)
    actions: list[ProposedAction] = Field(default_factory=list)

    @model_validator(mode="after")
    def _items_are_unique(self) -> Self:
        ids = [item.requirement_id for item in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("each requirement_id appears once in items")
        return self


__all__ = [
    "ItemState",
    "ItemStatus",
    "ProposedAction",
    "ProposedRoute",
    "Reason",
    "Route",
]
