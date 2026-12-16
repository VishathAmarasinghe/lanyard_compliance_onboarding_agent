"""Ask the case: the reviewer copilot's conversation and action cards (SPEC-35, ADR-0054).

A person asks one case a question in plain words. The copilot answers with citations and may
propose actions as cards. A card changes nothing: the person's Confirm runs it through the same
API handler as the page's button, with that person's role and access checked again. Reason
decisions are never submitted from a card: a `decide_reason` card fills that one reason on the
review form, and the person submits the form (ASI09, architecture section 15).

These are the bodies of `/cases/{id}/chat…` and the `case_chat.changed` stream frame. The
question, the case and every card are read from Postgres by the workflow, never from a message.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints

from lanyard_contracts.api import KnowledgeChatFeedbackValue, KnowledgeChatStatus
from lanyard_contracts.common import (
    CaseId,
    ContractModel,
    Note,
    PageNumber,
    ReasonCode,
    ShortText,
    Slug,
)
from lanyard_contracts.review import (
    ApprovalDecision,
    AskForMore,
    AssignPlacement,
    CorrectField,
    ReasonVerdict,
    RejectCase,
    ReopenCase,
    RescanCase,
    RescanDocument,
    RtwCheckRequest,
    RunClientAction,
    SetDocumentType,
    Withdraw,
)

Question = Annotated[str, StringConstraints(min_length=2, max_length=2000)]

# ---------------------------------------------------------------------------- the question


class CaseChatRequest(ContractModel):
    """`POST /cases/{id}/chat`: one question. Without `conversation_id` it starts a new one."""

    conversation_id: UUID | None = None
    message: Question


class CaseChatAccepted(ContractModel):
    """`202`: the turn is queued; `case_chat.changed` frames follow on the stream."""

    conversation_id: UUID
    turn_id: UUID


class CaseChatStepKind(StrEnum):
    """What a step of the copilot's "What I did" trail was."""

    CASE = "case"
    TRAIL = "trail"
    VALUES = "values"
    RULES = "rules"
    SEARCH = "search"
    READ = "read"
    WHAT_IF = "what_if"
    PROPOSE = "propose"
    MODEL = "model"
    CHECK = "check"


class CaseChatStep(ContractModel):
    """One line of the trail: what the copilot looked at, in words for people."""

    seq: int = Field(ge=0)
    kind: CaseChatStepKind
    label: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    detail: Annotated[str, StringConstraints(max_length=2000)] | None = None
    created_at: AwareDatetime


class CaseCitationKind(StrEnum):
    """What an answer's citation points at."""

    REASON = "reason"
    RULE = "rule"
    POLICY = "policy"
    CHECK = "check"
    DOCUMENT = "document"
    TRAIL = "trail"
    WHAT_IF = "what_if"


class CaseCitation(ContractModel):
    """One thing an answer rests on, numbered `[n]` in the answer in this order."""

    kind: CaseCitationKind
    label: ShortText = Field(description="What it is, in words, for example 'Passport: expiry'.")
    detail: Note | None = Field(
        default=None, description="The cited text or value (masked where personal)."
    )
    document_id: UUID | None = Field(
        default=None, description="A case document (values) or a policy version (passages)."
    )
    chunk_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    chunk_index: int | None = Field(default=None, ge=0)
    page: PageNumber | None = None
    run_id: UUID | None = Field(default=None, description="The agent run of a trail step.")
    seq: int | None = Field(default=None, ge=0, description="The trail step's number.")


# ----------------------------------------------------------------------------- the actions


class DecideReasonCard(ContractModel):
    """A suggested decision on one reason. Confirming fills that reason on the review form; it
    never submits a review."""

    kind: Literal["decide_reason"] = "decide_reason"
    reason_code: ReasonCode
    reason_index: int = Field(ge=0, description="The reason's place in the packet (0-based).")
    decision: ReasonVerdict
    reject_reason_code: ReasonCode | None = None
    note: Note | None = None


class DecideMessageCard(ContractModel):
    """Approve, edit or reject one pending outbound message of this case."""

    kind: Literal["decide_message"] = "decide_message"
    approval_id: UUID
    decision: ApprovalDecision


class RtwCheckCard(ContractModel):
    """Record the official UK right-to-work check. The card holds no values: the person who
    performed the check types the method, reference and result (Lanyard never performs it)."""

    kind: Literal["rtw_check"] = "rtw_check"


CaseAction = Annotated[
    RescanCase
    | RescanDocument
    | SetDocumentType
    | CorrectField
    | DecideReasonCard
    | AskForMore
    | Withdraw
    | RejectCase
    | AssignPlacement
    | DecideMessageCard
    | RtwCheckCard
    | ReopenCase
    | RunClientAction,
    Field(discriminator="kind"),
]
"""Every action the copilot may propose on its case, chosen by `kind`."""


class CaseActionStatus(StrEnum):
    """Where an action card is."""

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    """The person confirmed it; the decision went to the workflow."""
    APPLIED = "applied"
    """A decision card filled its reason on the review form."""
    CANCELLED = "cancelled"
    STALE = "stale"
    """The case changed, or the card timed out, before it was confirmed."""
    FAILED = "failed"


class CaseActionProposal(ContractModel):
    """One action card, as the drawer shows it."""

    action_id: UUID
    turn_id: UUID
    action: CaseAction
    summary: ShortText = Field(description="One line, written by the copilot.")
    effects: list[ShortText] = Field(
        default_factory=list, max_length=8, description="What it will cause, worked out by code."
    )
    citations: list[int] = Field(
        default_factory=list, description="Numbers of the turn's citations that led to it."
    )
    status: CaseActionStatus
    case_version: int = Field(ge=0, description="The case version the card was proposed on.")
    expires_at: AwareDatetime
    created_at: AwareDatetime
    decided_at: AwareDatetime | None = None
    review_id: UUID | None = Field(default=None, description="The decision it became.")
    outcome: Note | None = Field(default=None, description="What happened, in plain words.")


class CaseActionConfirm(ContractModel):
    """`POST /cases/{id}/chat/{chat}/actions/{action}/confirm`.

    `action` is the card as the person edited it; only the fields a person owns may change
    (a correction's value and reason, a note, an email edit, a reason). `rtw_check` is required
    for, and only allowed on, a right-to-work card.
    """

    action: CaseAction | None = None
    rtw_check: RtwCheckRequest | None = None


# -------------------------------------------------------------------------- the conversation


class CaseChatTurn(ContractModel):
    """One question, its answer and its cards."""

    turn_id: UUID
    question: Question
    status: KnowledgeChatStatus
    answer: Annotated[str, StringConstraints(max_length=20_000)] | None = None
    citations: list[CaseCitation] = Field(default_factory=list)
    steps: list[CaseChatStep] = Field(default_factory=list)
    actions: list[CaseActionProposal] = Field(default_factory=list)
    model_calls: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    feedback: KnowledgeChatFeedbackValue | None = None
    feedback_note: Note | None = None
    created_at: AwareDatetime
    finished_at: AwareDatetime | None = None


class CaseChatConversation(ContractModel):
    """`GET /cases/{id}/chat/{conversation_id}` (the signed-in user's own only)."""

    conversation_id: UUID
    case_id: CaseId
    turns: list[CaseChatTurn]


class CaseChatList(ContractModel):
    """`GET /cases/{id}/chat`: the signed-in user's conversations on this case, newest first."""

    items: list[CaseChatConversation]


class CaseChatFeedback(ContractModel):
    """`POST /cases/{id}/chat/turns/{turn_id}/feedback`."""

    value: KnowledgeChatFeedbackValue
    note: Note | None = None


class CaseChatChanged(ContractModel):
    """`case_chat.changed` on `/stream`, sent only to the user who asked."""

    tenant_id: Slug
    user_id: UUID
    conversation_id: UUID
    case_id: CaseId
    turn_id: UUID | None = None
    action_id: UUID | None = None
    status: KnowledgeChatStatus | None = None


__all__ = [
    "CaseActionConfirm",
    "CaseActionProposal",
    "CaseActionStatus",
    "CaseChatAccepted",
    "CaseChatChanged",
    "CaseChatConversation",
    "CaseChatFeedback",
    "CaseChatList",
    "CaseChatRequest",
    "CaseChatStep",
    "CaseChatStepKind",
    "CaseChatTurn",
    "CaseCitation",
    "CaseCitationKind",
    "DecideMessageCard",
    "DecideReasonCard",
    "RtwCheckCard",
]
