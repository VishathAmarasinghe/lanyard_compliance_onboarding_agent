"""A rule draft's row, its trail and its live updates (SPEC-36, ADR-0046's pattern).

Each step of the trail is written in its own short transaction with a `pg_notify` on
`lanyard_rule_draft`, so the person who asked sees it as it happens; the API's `/stream` sends
the frame to that person only. Steps carry labels for people (what the agent looked at and what
code decided), never more than a short excerpt of policy text.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from decimal import Decimal

from lanyard_contracts.rule_drafts import (
    BacktestResult,
    DiffEntry,
    RuleDraftChanged,
    RuleDraftStatus,
    RuleDraftStepKind,
    RuleSetDraft,
)
from py_common.db import Database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.rule_drafts import CHANNEL


@dataclass(frozen=True)
class DraftJob:
    """One stored draft request: who asked, for which client, from which policy versions."""

    tenant_id: str
    draft_id: uuid.UUID
    client_id: str
    client_name: str
    country: str | None
    document_ids: tuple[str, ...]
    status: RuleDraftStatus
    requested_by: uuid.UUID | None
    trace_id: str | None = None
    draft: RuleSetDraft | None = None
    saved_version: int | None = None


async def load_job(conn: AsyncConnection, tenant: str, draft_id: uuid.UUID) -> DraftJob | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT d.id, d.client_id, d.document_ids, d.status, d.requested_by, d.trace_id,
                       d.draft, d.saved_version, c.name AS client_name, c.country
                  FROM rule_drafts d JOIN clients c ON c.id = d.client_id
                 WHERE d.id = :id
                """
            ),
            {"id": draft_id},
        )
    ).first()
    if row is None:
        return None
    return DraftJob(
        tenant_id=tenant,
        draft_id=uuid.UUID(str(row.id)),
        client_id=str(row.client_id),
        client_name=str(row.client_name),
        country=row.country,
        document_ids=tuple(str(d) for d in row.document_ids),
        status=RuleDraftStatus(row.status),
        requested_by=uuid.UUID(str(row.requested_by)) if row.requested_by else None,
        trace_id=row.trace_id,
        draft=RuleSetDraft.model_validate(row.draft) if row.draft else None,
        saved_version=row.saved_version,
    )


async def notify(conn: AsyncConnection, job: DraftJob, status: RuleDraftStatus) -> None:
    if job.requested_by is None:
        return
    payload = RuleDraftChanged(
        tenant_id=job.tenant_id,
        user_id=job.requested_by,
        client_id=job.client_id,
        draft_id=job.draft_id,
        status=status,
    ).model_dump_json()
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"), {"channel": CHANNEL, "payload": payload}
    )


@dataclass
class DraftWriter:
    """Writes one draft's progress, each piece in its own transaction (so it shows at once)."""

    db: Database
    job: DraftJob
    seq: int = 0

    async def start(self) -> bool:
        """Begin (or begin again after a crash): False when the draft is no longer drafting."""
        async with self.db.transaction(self.job.tenant_id) as conn:
            status = (
                await conn.execute(
                    text("SELECT status FROM rule_drafts WHERE id = :id FOR UPDATE"),
                    {"id": self.job.draft_id},
                )
            ).scalar_one_or_none()
            if status != RuleDraftStatus.DRAFTING.value:
                return False
            await conn.execute(
                text("DELETE FROM rule_draft_steps WHERE draft_id = :id"),
                {"id": self.job.draft_id},
            )
            await conn.execute(
                text("UPDATE rule_drafts SET updated_at = now() WHERE id = :id"),
                {"id": self.job.draft_id},
            )
            await notify(conn, self.job, RuleDraftStatus.DRAFTING)
            return True

    async def step(self, kind: RuleDraftStepKind, label: str, detail: str | None = None) -> None:
        seq, self.seq = self.seq, self.seq + 1
        async with self.db.transaction(self.job.tenant_id) as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO rule_draft_steps (tenant_id, draft_id, seq, kind, label, detail)
                    VALUES (:t, :draft, :seq, :kind, :label, :detail)
                    ON CONFLICT (draft_id, seq) DO NOTHING
                    """
                ),
                {
                    "t": self.job.tenant_id,
                    "draft": self.job.draft_id,
                    "seq": seq,
                    "kind": kind.value,
                    "label": label[:300],
                    "detail": detail[:2000] if detail else None,
                },
            )
            await notify(conn, self.job, RuleDraftStatus.DRAFTING)

    async def finish(
        self,
        status: RuleDraftStatus,
        *,
        draft: RuleSetDraft | None,
        diff: list[DiffEntry],
        backtest: BacktestResult | None,
        documents: list[dict[str, str]],
        model_calls: int,
        cost_usd: Decimal | None,
        error: str | None = None,
        trace_id: str | None = None,
    ) -> bool:
        """Store the outcome; False when a person discarded the draft meanwhile."""
        async with self.db.transaction(self.job.tenant_id) as conn:
            updated = await conn.execute(
                text(
                    """
                    UPDATE rule_drafts
                       SET status = :status, draft = CAST(:draft AS jsonb),
                           diff = CAST(:diff AS jsonb), backtest = CAST(:backtest AS jsonb),
                           documents = CAST(:documents AS jsonb), model_calls = :calls,
                           cost_usd = :cost, error = :error, trace_id = :trace,
                           finished_at = now(), updated_at = now()
                     WHERE id = :id AND status = 'drafting'
                    """
                ),
                {
                    "id": self.job.draft_id,
                    "status": status.value,
                    "draft": draft.model_dump_json() if draft is not None else None,
                    "diff": json.dumps([d.model_dump(mode="json") for d in diff]),
                    "backtest": backtest.model_dump_json() if backtest is not None else None,
                    "documents": json.dumps(documents),
                    "calls": model_calls,
                    "cost": cost_usd,
                    "error": error[:2000] if error else None,
                    "trace": trace_id,
                },
            )
            if updated.rowcount:
                await notify(conn, self.job, status)
            return bool(updated.rowcount)


async def saved_requirements(
    conn: AsyncConnection, client_id: str, version: int
) -> list[dict[str, object]]:
    """The requirements of a saved client rule set version, as stored."""
    rows = (
        await conn.execute(
            text(
                """
                SELECT r.requirement_id, r.title, r.document_type, r.contract_types,
                       r.conditions, r.required_checks, r.coordinator_verification
                  FROM requirements r JOIN rule_sets s ON s.id = r.rule_set_id
                 WHERE s.scope = :client AND s.layer = 'client' AND s.version = :version
                """
            ),
            {"client": client_id, "version": version},
        )
    ).all()
    return [dict(r._mapping) for r in rows]
