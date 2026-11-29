"""The knowledge test conversation's rows and live updates (SPEC-31, ADR-0046's pattern).

Each step of the "What I did" trail is written in its own short transaction with a `pg_notify`
on `lanyard_knowledge_chat`, so the person watching sees it as it happens; the API's `/stream`
forwards the notification to the user who asked only. Steps carry labels for people (the tool
and what it found), never document text beyond a short excerpt of the person's own question.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from lanyard_contracts.api import (
    KnowledgeChatChanged,
    KnowledgeChatStatus,
    KnowledgeChatStepKind,
    KnowledgeCitation,
    RetrievalDetail,
)
from py_common.db import Database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.knowledge_chat import CHANNEL, RETENTION_DAYS

MAX_HISTORY = 4


@dataclass(frozen=True)
class Turn:
    """One question, with its conversation's context and the turns before it."""

    tenant_id: str
    turn_id: uuid.UUID
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    question: str
    status: str
    client_id: str | None
    client_name: str | None
    country: str | None
    contract_type: str | None
    as_of: date
    document_ids: tuple[str, ...]
    history: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    """Earlier (question, answer) pairs of the conversation, oldest first."""
    feedback: str | None = None
    feedback_note: str | None = None
    trace_id: str | None = None


async def load_turn(conn: AsyncConnection, tenant: str, turn_id: uuid.UUID) -> Turn | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT t.id, t.conversation_id, t.user_id, t.question, t.status, t.feedback,
                       t.feedback_note, t.trace_id, t.created_at,
                       c.client_id, cl.name AS client_name, c.country, c.contract_type, c.as_of,
                       c.document_ids
                  FROM knowledge_chat_turns t
                  JOIN knowledge_chats c ON c.id = t.conversation_id
                  LEFT JOIN clients cl ON cl.id = c.client_id
                 WHERE t.id = :id
                """
            ),
            {"id": turn_id},
        )
    ).first()
    if row is None:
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
    return Turn(
        tenant_id=tenant,
        turn_id=uuid.UUID(str(row.id)),
        conversation_id=uuid.UUID(str(row.conversation_id)),
        user_id=uuid.UUID(str(row.user_id)),
        question=str(row.question),
        status=str(row.status),
        client_id=row.client_id,
        client_name=row.client_name,
        country=row.country,
        contract_type=row.contract_type,
        as_of=row.as_of,
        document_ids=tuple(str(d) for d in row.document_ids),
        history=tuple((str(e.question), str(e.answer)) for e in reversed(earlier)),
        feedback=row.feedback,
        feedback_note=row.feedback_note,
        trace_id=row.trace_id,
    )


async def notify(conn: AsyncConnection, turn: Turn, status: KnowledgeChatStatus) -> None:
    payload = KnowledgeChatChanged(
        tenant_id=turn.tenant_id,
        user_id=turn.user_id,
        conversation_id=turn.conversation_id,
        turn_id=turn.turn_id,
        status=status,
    ).model_dump_json()
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"), {"channel": CHANNEL, "payload": payload}
    )


@dataclass
class TurnWriter:
    """Writes one turn's progress, each piece in its own transaction (so it shows at once)."""

    db: Database
    turn: Turn
    seq: int = 0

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
            await conn.execute(
                text("DELETE FROM knowledge_chat_steps WHERE turn_id = :id"),
                {"id": self.turn.turn_id},
            )
            if updated.rowcount:
                await notify(conn, self.turn, KnowledgeChatStatus.RUNNING)
            return bool(updated.rowcount)

    async def step(
        self, kind: KnowledgeChatStepKind, label: str, detail: str | None = None
    ) -> None:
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
                    "label": label[:300],
                    "detail": detail[:2000] if detail else None,
                },
            )
            await notify(conn, self.turn, KnowledgeChatStatus.RUNNING)

    async def finish(
        self,
        status: KnowledgeChatStatus,
        *,
        answer: str | None,
        citations: list[KnowledgeCitation],
        retrieval: list[RetrievalDetail],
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
                           citations = CAST(:citations AS jsonb),
                           retrieval = CAST(:retrieval AS jsonb), model_calls = :calls,
                           cost_usd = :cost, error = :error, trace_id = :trace,
                           finished_at = now()
                     WHERE id = :id
                    """
                ),
                {
                    "id": self.turn.turn_id,
                    "status": status.value,
                    "answer": answer[:20_000] if answer else None,
                    "citations": json.dumps([c.model_dump(mode="json") for c in citations]),
                    "retrieval": json.dumps([r.model_dump(mode="json") for r in retrieval]),
                    "calls": model_calls,
                    "cost": cost_usd,
                    "error": error[:500] if error else None,
                    "trace": trace_id,
                },
            )
            await conn.execute(
                text("UPDATE knowledge_chats SET updated_at = now() WHERE id = :id"),
                {"id": self.turn.conversation_id},
            )
            await notify(conn, self.turn, status)


async def purge_old(conn: AsyncConnection, *, days: int = RETENTION_DAYS) -> int:
    """Delete conversations not touched for `days` (their turns and steps cascade)."""
    result: Any = await conn.execute(
        text("DELETE FROM knowledge_chats WHERE updated_at < now() - make_interval(days => :days)"),
        {"days": days},
    )
    return int(result.rowcount or 0)
