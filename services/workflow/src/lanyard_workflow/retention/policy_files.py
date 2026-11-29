"""Delete the original files of deleted policy versions (migration 0015).

Deleting a policy version on the knowledge screen removes its registry row and its chunks at
once, and queues its original file's clean key in `knowledge_file_purges`: the ingestion worker
that does the delete may only read the clean bucket. This step of the retention run, whose
identity may delete there, deletes each queued file and then its queue row. A file that cannot be
deleted stays queued for the next run. Deleting a file that is already gone is not an error.
"""

from __future__ import annotations

import logging
from typing import Protocol

from py_common.db import Database
from sqlalchemy import text

log = logging.getLogger(__name__)

BATCH = 500
"""Queued files handled per run and tenant; a tenant deletes a handful of policies at most."""


class CleanStore(Protocol):
    async def delete(self, bucket: str, key: str) -> None: ...


async def queued_policy_files(db: Database, tenant: str) -> list[tuple[str, str]]:
    """The queued (id, clean key) pairs, oldest first."""
    async with db.transaction(tenant) as conn:
        result = await conn.execute(
            text(
                "SELECT id, clean_key FROM knowledge_file_purges ORDER BY requested_at LIMIT :limit"
            ),
            {"limit": BATCH},
        )
        return [(str(row.id), str(row.clean_key)) for row in result.all()]


async def purge_policy_files(
    db: Database, tenant: str, store: CleanStore, bucket: str
) -> list[str]:
    """Delete every queued file; returns the keys deleted."""
    deleted: list[str] = []
    for purge_id, key in await queued_policy_files(db, tenant):
        try:
            await store.delete(bucket, key)
        except Exception:
            log.exception("a deleted policy's file could not be deleted; it is retried next run")
            continue
        async with db.transaction(tenant) as conn:
            await conn.execute(
                text("DELETE FROM knowledge_file_purges WHERE id = :id"), {"id": purge_id}
            )
        deleted.append(key)
    if deleted:
        log.info("deleted policy files removed", extra={"tenant": tenant, "files": len(deleted)})
    return deleted
