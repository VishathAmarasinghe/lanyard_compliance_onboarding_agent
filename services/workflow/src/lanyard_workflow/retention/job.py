"""Delete a case's documents when retention ends (SPEC-18 R18-1, scope P3, architecture §16).

Each client's settings name a retention rule: so many days after the case closed (Lumio 365,
Orbit 90) or after the placement started (Northbank 30). For each case past its limit, in one
transaction per case:

1. delete its clean files from the object store (the `retention` identity may delete in the
   clean bucket; nothing else may);
2. mark its documents deleted, and delete its extracted values (corrections go with them) and
   its LangGraph checkpoints;
3. mask personal values in its case events (the only change retention may make to them; the
   trigger refuses anything else) and keep the events and the audit log;
4. close the case if it is still open, and record the deletion in the audit log and the case.

The run also deletes the original files of policy versions deleted on the knowledge screen
(`policy_files.py`, migration 0015).

`dry_run` lists what would be deleted and changes nothing. Running it twice deletes nothing the
second time: a case with a `retention_deleted` event is skipped.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from lanyard_contracts.case import CaseState
from lanyard_contracts.settings import RetentionBasis, SettingsError, load_client_settings
from py_common.db import Database
from py_common.masking import mask_value
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.retention.policy_files import purge_policy_files, queued_policy_files

log = logging.getLogger(__name__)

CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


class CleanStore(Protocol):
    async def delete(self, bucket: str, key: str) -> None: ...


@dataclass
class RetentionReport:
    dry_run: bool
    cases: list[dict[str, Any]] = field(default_factory=list)
    policy_files: list[str] = field(default_factory=list)

    @property
    def deleted(self) -> int:
        return len(self.cases)


async def eligible_cases(
    conn: AsyncConnection, now: datetime, client: str | None = None
) -> list[dict[str, Any]]:
    """Cases past their client's retention limit that retention has not handled yet."""
    out: list[dict[str, Any]] = []
    clients = (
        await conn.execute(
            text("SELECT id, settings FROM clients WHERE CAST(:c AS text) IS NULL OR id = :c"),
            {"c": client},
        )
    ).all()
    for row in clients:
        try:
            settings = load_client_settings(dict(row.settings), source=f"clients.{row.id}")
        except SettingsError:
            log.warning("client settings invalid; retention skipped", extra={"client": row.id})
            continue
        rule = settings.retention
        cutoff = now - timedelta(days=rule.days)
        if rule.basis is RetentionBasis.DAYS_AFTER_CLOSE:
            query = """
                SELECT c.id, c.state FROM cases c
                 WHERE c.client_id = :client AND c.state = 'closed' AND c.closed_at <= :cutoff
            """
        else:
            query = """
                SELECT c.id, c.state FROM cases c
                 WHERE c.client_id = :client AND c.start_date IS NOT NULL
                   AND c.start_date <= CAST(:cutoff AS date)
            """
        rows = (
            await conn.execute(
                text(
                    query  # noqa: S608 - two fixed queries, no input
                    + """
                   AND NOT EXISTS (SELECT 1 FROM case_events e WHERE e.case_id = c.id
                                    AND e.type = 'retention_deleted')
                 ORDER BY c.id
                    """
                ),
                {"client": row.id, "cutoff": cutoff},
            )
        ).all()
        for found in rows:
            out.append(
                {
                    "case_id": found.id,
                    "client_id": row.id,
                    "state": found.state,
                    "rule": f"{rule.days} {rule.basis.value.replace('_', ' ')}",
                }
            )
    return out


class RetentionJob:
    def __init__(self, db: Database, store: CleanStore | None = None, bucket: str = "clean"):
        self.db = db
        self._store = store
        self.bucket = bucket

    def store(self) -> CleanStore:
        if self._store is None:
            from py_common.settings import S3Settings
            from py_common.storage import ObjectStore

            settings = S3Settings()
            self._store = ObjectStore.from_settings("RETENTION", settings)
            self.bucket = settings.bucket_clean
        return self._store

    async def run(
        self,
        tenant: str,
        *,
        now: datetime | None = None,
        client: str | None = None,
        dry_run: bool = False,
    ) -> RetentionReport:
        current = now or datetime.now(UTC)
        async with self.db.transaction(tenant) as conn:
            found = await eligible_cases(conn, current, client)
        report = RetentionReport(dry_run=dry_run)
        for item in found:
            if dry_run:
                report.cases.append(item)
                continue
            try:
                item.update(await self._purge(tenant, item, current))
            except Exception:
                log.exception("retention failed for a case; it is retried next run")
                continue
            report.cases.append(item)
        queued = await queued_policy_files(self.db, tenant)
        if dry_run:
            report.policy_files = [key for _, key in queued]
        elif queued:  # the store (and its credentials) only when there is a file to delete
            report.policy_files = await purge_policy_files(
                self.db, tenant, self.store(), self.bucket
            )
        log.info(
            "retention run",
            extra={"tenant": tenant, "cases": report.deleted, "dry_run": dry_run},
        )
        return report

    async def _purge(self, tenant: str, item: dict[str, Any], now: datetime) -> dict[str, Any]:
        case_id = str(item["case_id"])
        async with self.db.transaction(tenant) as conn:
            keys = sorted(
                {
                    str(k)
                    for k in (
                        await conn.execute(
                            text(
                                """
                                SELECT d.clean_key FROM documents d WHERE d.case_id = :case
                                UNION
                                SELECT f.clean_key FROM upload_files f
                                  JOIN uploads u ON u.id = f.upload_id
                                 WHERE u.case_id = :case AND f.clean_key IS NOT NULL
                                """
                            ),
                            {"case": case_id},
                        )
                    ).scalars()
                    if k
                }
            )
        store = self.store()
        for key in keys:
            # Deleting an object that is already gone is fine; a failure leaves the DB as it
            # was, so the next run tries again.
            await store.delete(self.bucket, key)
        async with self.db.transaction(tenant) as conn:
            await conn.execute(text("SELECT set_config('app.retention', 'on', true)"))
            documents = (
                await conn.execute(
                    text(
                        "UPDATE documents SET deleted_at = :now WHERE case_id = :case "
                        "AND deleted_at IS NULL"
                    ),
                    {"now": now, "case": case_id},
                )
            ).rowcount
            extractions = (
                await conn.execute(
                    text("DELETE FROM extractions WHERE case_id = :case"), {"case": case_id}
                )
            ).rowcount
            # The agent's run trail holds masked thoughts that may quote the documents: it
            # goes with the documents (SPEC-33).
            await conn.execute(
                text("DELETE FROM agent_run_events WHERE case_id = :case"), {"case": case_id}
            )
            for table in CHECKPOINT_TABLES:
                await conn.execute(
                    text(f"DELETE FROM {table} WHERE thread_id = :case"),  # noqa: S608
                    {"case": case_id},
                )
            events = (
                await conn.execute(
                    text("SELECT seq, payload FROM case_events WHERE case_id = :case"),
                    {"case": case_id},
                )
            ).all()
            for event in events:
                masked = mask_value(dict(event.payload or {}))
                for sensitive in ("body", "subject", "comment", "to", "signer"):
                    if sensitive in masked:
                        masked[sensitive] = "[deleted by retention]"
                await conn.execute(
                    text(
                        "UPDATE case_events SET payload = CAST(:p AS jsonb) "
                        "WHERE case_id = :case AND seq = :seq"
                    ),
                    {"p": json.dumps(masked, default=str), "case": case_id, "seq": event.seq},
                )
            case = await cases.get_case(conn, case_id, lock=True)
            if case is not None and case.state is not CaseState.CLOSED:
                await conn.execute(
                    text("UPDATE cases SET closed_reason = 'retention' WHERE id = :id"),
                    {"id": case_id},
                )
                case = await cases.transition(
                    conn,
                    case_id,
                    CaseState.CLOSED,
                    summary="Closed by retention: the client's retention period ended",
                )
            details = {
                "case_id": case_id,
                "rule": item["rule"],
                "files": len(keys),
                "documents": documents,
                "extractions": extractions,
            }
            await conn.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, actor, action, target, details) "
                    "VALUES (:t, 'system:retention', 'retention.deleted', :target, "
                    "CAST(:d AS jsonb))"
                ),
                {"t": tenant, "target": f"case:{case_id}", "d": json.dumps(details)},
            )
            if case is not None:
                await cases.append_event(
                    conn,
                    case,
                    "retention_deleted",
                    f"Retention ended ({item['rule']}): {len(keys)} file(s) and "
                    f"{extractions} extraction(s) deleted; the history is kept, masked",
                    payload=details,
                )
        return {"files": len(keys), "documents": documents, "extractions": extractions}
