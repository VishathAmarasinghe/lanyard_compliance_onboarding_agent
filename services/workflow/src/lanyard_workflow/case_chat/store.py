"""The copilot conversation's rows and live updates (SPEC-35, ADR-0048's pattern).

Turns and steps live in the knowledge agent's tables (`knowledge_chats.kind = 'case'`); action
cards in `knowledge_chat_actions`. Each step and card is written in its own short transaction
with a `pg_notify` on `lanyard_case_chat`, so the person watching sees it as it happens; the
API's `/stream` forwards the notification to the user who asked only. Steps carry labels for
people, never document text beyond a short excerpt.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from lanyard_contracts.api import KnowledgeChatStatus
from lanyard_contracts.case_chat import CaseChatChanged, CaseChatStepKind, CaseCitation
from py_common.db import Database
from py_common.masking import mask
from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.case_chat import CHANNEL

MAX_HISTORY = 4
CITATIONS: TypeAdapter[list[CaseCitation]] = TypeAdapter(list[CaseCitation])


@dataclass(frozen=True)
class CaseTurn:
    """One question on one case, with who asked and the turns before it."""

    tenant_id: str
    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    case_id: str
    user_id: uuid.UUID
    role: str
    question: str
    status: str
    history: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    """Earlier (question, answer) pairs of the conversation, oldest first."""
    feedback: str | None = None
    feedback_note: str | None = None
    trace_id: str | None = None


async def load_turn(conn: AsyncConnection, tenant: str, turn_id: uuid.UUID) -> CaseTurn | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT t.id, t.conversation_id, t.user_id, t.question, t.status, t.feedback,
                       t.feedback_note, t.trace_id, t.created_at, c.case_id,
                       u.role, u.active
                  FROM knowledge_chat_turns t
                  JOIN knowledge_chats c ON c.id = t.conversation_id
                  JOIN users u ON u.id = t.user_id
                 WHERE t.id = :id AND c.kind = 'case'
                """
            ),
            {"id": turn_id},
        )
    ).first()
    if row is None or row.case_id is None:
        return None
    earlier = (
        await conn.execute(
            text(
                """
                SELECT question, answer FROM knowledge_chat_turns
                 WHERE conversation_id = :c AND created_at < :at AND answer IS NOT NULL
                 ORDER BY created_at DESC LIMIT :n
                """
            ),
            {"c": row.conversation_id, "at": row.created_at, "n": MAX_HISTORY},
        )
    ).all()
    return CaseTurn(
        tenant_id=tenant,
        turn_id=uuid.UUID(str(row.id)),
        conversation_id=uuid.UUID(str(row.conversation_id)),
        case_id=str(row.case_id),
        user_id=uuid.UUID(str(row.user_id)),
        # A deactivated user may not act; the copilot then proposes nothing.
        role=str(row.role) if row.active else "inactive",
        question=str(row.question),
        status=str(row.status),
        history=tuple((str(e.question), str(e.answer)) for e in reversed(earlier)),
        feedback=row.feedback,
        feedback_note=row.feedback_note,
        trace_id=row.trace_id,
    )


async def notify(
    conn: AsyncConnection,
    turn: CaseTurn,
    status: KnowledgeChatStatus | None,
    *,
    action_id: uuid.UUID | None = None,
) -> None:
    payload = CaseChatChanged(
        tenant_id=turn.tenant_id,
        user_id=turn.user_id,
        conversation_id=turn.conversation_id,
        case_id=turn.case_id,
        turn_id=turn.turn_id,
        action_id=action_id,
        status=status,
    ).model_dump_json()
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"), {"channel": CHANNEL, "payload": payload}
    )


@dataclass(frozen=True)
class NewCard:
    """An action card the copilot proposed, validated and with its effects worked out."""

    kind: str
    action: dict[str, object]
    summary: str
    effects: tuple[str, ...]
    citations: tuple[str, ...]
    """The tags it rests on; numbered against the answer's citations when the turn ends."""
    case_version: int


@dataclass
class CaseTurnWriter:
    """Writes one turn's progress, each piece in its own transaction (so it shows at once)."""

    db: Database
    turn: CaseTurn
    seq: int = 0
    cards: list[tuple[uuid.UUID, NewCard]] = field(default_factory=list)

    async def start(self) -> bool:
        """Mark the turn running; False when another worker already answered it."""
        async with self.db.transaction(self.turn.tenant_id) as conn:
            updated = await conn.execute(
                text(
                    """
                    UPDATE knowledge_chat_turns SET status = 'running'
                     WHERE id = :id AND status IN ('queued', 'running')
                    """
                ),
                {"id": self.turn.turn_id},
            )
            # A redelivered turn starts again from nothing: no half trail, no half cards.
            await conn.execute(
                text("DELETE FROM knowledge_chat_steps WHERE turn_id = :id"),
                {"id": self.turn.turn_id},
            )
            await conn.execute(
                text(
                    "DELETE FROM knowledge_chat_actions WHERE turn_id = :id AND status = 'proposed'"
                ),
                {"id": self.turn.turn_id},
            )
            if updated.rowcount:
                await notify(conn, self.turn, KnowledgeChatStatus.RUNNING)
            return bool(updated.rowcount)

    async def step(self, kind: CaseChatStepKind, label: str, detail: str | None = None) -> None:
        seq, self.seq = self.seq, self.seq + 1
        async with self.db.transaction(self.turn.tenant_id) as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO knowledge_chat_steps (tenant_id, turn_id, seq, kind, label, detail)
                    VALUES (:t, :turn, :seq, :kind, :label, :detail)
                    ON CONFLICT (turn_id, seq) DO NOTHING
                    """
                ),
                {
                    "t": self.turn.tenant_id,
                    "turn": self.turn.turn_id,
                    "seq": seq,
                    "kind": kind.value,
                    "label": mask(label)[:300],
                    "detail": mask(detail)[:2000] if detail else None,
                },
            )
            await notify(conn, self.turn, KnowledgeChatStatus.RUNNING)

    async def add_card(self, card: NewCard, *, ttl_s: int, now: datetime) -> uuid.UUID:
        """Store a proposed card. It changes nothing on the case: only a person's Confirm, in
        the API, can run it."""
        action_id = uuid.uuid4()
        async with self.db.transaction(self.turn.tenant_id) as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO knowledge_chat_actions
                           (id, tenant_id, conversation_id, turn_id, user_id, case_id, kind,
                            action, summary, effects, citations, case_version, expires_at)
                    VALUES (:id, :t, :conv, :turn, :user, :case, :kind, CAST(:action AS jsonb),
                            :summary, CAST(:effects AS jsonb), '[]'::jsonb, :version, :expires)
                    """
                ),
                {
                    "id": action_id,
                    "t": self.turn.tenant_id,
                    "conv": self.turn.conversation_id,
                    "turn": self.turn.turn_id,
                    "user": self.turn.user_id,
                    "case": self.turn.case_id,
                    "kind": card.kind,
                    "action": json.dumps(card.action),
                    "summary": card.summary[:200],
                    "effects": json.dumps(list(card.effects)),
                    "version": card.case_version,
                    "expires": now + timedelta(seconds=ttl_s),
                },
            )
            await notify(conn, self.turn, KnowledgeChatStatus.RUNNING, action_id=action_id)
        self.cards.append((action_id, card))
        return action_id

    async def finish(
        self,
        status: KnowledgeChatStatus,
        *,
        answer: str | None,
        citations: list[CaseCitation],
        card_citations: dict[uuid.UUID, list[int]],
        model_calls: int,
        cost_usd: Decimal | None,
        error: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        async with self.db.transaction(self.turn.tenant_id) as conn:
            await conn.execute(
                text(
                    """
                    UPDATE knowledge_chat_turns
                       SET status = :status, answer = :answer,
                           citations = CAST(:citations AS jsonb), model_calls = :calls,
                           cost_usd = :cost, error = :error, trace_id = :trace,
                           finished_at = now()
                     WHERE id = :id
                    """
                ),
                {
                    "id": self.turn.turn_id,
                    "status": status.value,
                    "answer": answer[:20_000] if answer else None,
                    "citations": CITATIONS.dump_json(citations).decode(),
                    "calls": model_calls,
                    "cost": cost_usd,
                    "error": error[:500] if error else None,
                    "trace": trace_id,
                },
            )
            for action_id, numbers in card_citations.items():
                await conn.execute(
                    text(
                        "UPDATE knowledge_chat_actions SET citations = CAST(:c AS jsonb) "
                        "WHERE id = :id"
                    ),
                    {"id": action_id, "c": json.dumps(numbers)},
                )
            await conn.execute(
                text("UPDATE knowledge_chats SET updated_at = now() WHERE id = :id"),
                {"id": self.turn.conversation_id},
            )
            await notify(conn, self.turn, status)
