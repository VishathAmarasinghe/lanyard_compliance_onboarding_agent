"""The document registry and index versions in Postgres (architecture sections 12 and 15).

`knowledge_documents` holds one row per policy document version: scope, title, version,
effective date, status (`ingesting`, `ready`, `failed`) and whether it is active (searchable).
`index_versions` holds one row per physical Qdrant collection, with the embedding stamp; at
most one is `active` per alias (a partial unique index), which mirrors the alias in Qdrant.

Every statement runs inside a tenant-scoped transaction, so row-level security applies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from lanyard_contracts.events import FailedVerdict, PassedVerdict
from py_common.llm.embeddings import EmbeddingStamp
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

STATUS_INGESTING = "ingesting"
STATUS_READY = "ready"
STATUS_FAILED = "failed"


@dataclass(frozen=True)
class DocumentRow:
    id: UUID
    scope: str
    title: str
    version: str
    effective_date: date
    active: bool
    status: str
    collection: str | None


def _row(record: object) -> DocumentRow:
    return DocumentRow(*record)  # type: ignore[misc]


async def lock_scope(connection: AsyncConnection, tenant_id: str, alias: str) -> None:
    """Serialise builds of one alias (held until the transaction ends)."""
    await connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"lanyard:index:{tenant_id}:{alias}"},
    )


async def scope_exists(connection: AsyncConnection, scope: str) -> bool:
    if scope == "shared":
        return True
    result = await connection.execute(text("SELECT 1 FROM clients WHERE id = :id"), {"id": scope})
    return result.first() is not None


async def client_country(connection: AsyncConnection, scope: str) -> str | None:
    result = await connection.execute(
        text("SELECT country FROM clients WHERE id = :id"), {"id": scope}
    )
    row = result.first()
    return str(row[0]) if row else None


async def upload_metadata(
    connection: AsyncConnection, upload_id: UUID
) -> tuple[str | None, date | None]:
    """The version and effective date the uploader gave in the form (SPEC-31), if any."""
    result = await connection.execute(
        text("SELECT knowledge_version, knowledge_effective_date FROM uploads WHERE id = :id"),
        {"id": upload_id},
    )
    row = result.first()
    if row is None:
        return None, None
    return (str(row[0]) if row[0] else None), row[1]


async def register_version(
    connection: AsyncConnection,
    *,
    tenant_id: str,
    scope: str,
    title: str,
    version: str,
    effective_date: date,
    upload_id: UUID | None = None,
    file_id: UUID | None = None,
    clean_key: str | None = None,
) -> DocumentRow:
    """Record a version as `ingesting`. Re-sending the same version re-ingests that row; a row
    that is already live stays `ready` and active until the new collection replaces it, so the
    registry never says a searchable document is unavailable."""
    result = await connection.execute(
        text(
            """
            INSERT INTO knowledge_documents
                (tenant_id, scope, title, version, effective_date, status, active,
                 upload_id, file_id, clean_key)
            VALUES (:tenant, :scope, :title, :version, :effective, 'ingesting', false,
                    :upload, :file, :key)
            ON CONFLICT (tenant_id, scope, title, version) DO UPDATE
               SET effective_date = EXCLUDED.effective_date,
                   status = CASE WHEN knowledge_documents.active THEN 'ready' ELSE 'ingesting' END,
                   upload_id = COALESCE(EXCLUDED.upload_id, knowledge_documents.upload_id),
                   file_id = COALESCE(EXCLUDED.file_id, knowledge_documents.file_id),
                   clean_key = COALESCE(EXCLUDED.clean_key, knowledge_documents.clean_key),
                   updated_at = now()
            RETURNING id, scope, title, version, effective_date, active, status, collection
            """
        ),
        {
            "tenant": tenant_id,
            "scope": scope,
            "title": title,
            "version": version,
            "effective": effective_date,
            "upload": upload_id,
            "file": file_id,
            "key": clean_key,
        },
    )
    return _row(result.one())


async def record_scan_verdict(
    connection: AsyncConnection, upload_id: UUID, verdict: PassedVerdict | FailedVerdict
) -> bool:
    """Write one file's scan result on its upload row, as the workflow does for case uploads,
    so the knowledge screen shows a refused policy as refused. Migration 0016 lets this role
    update only these columns, and only on policy uploads. False when no row matched (an
    archive member: the API records the uploaded archive only)."""
    passed = isinstance(verdict, PassedVerdict)
    result = await connection.execute(
        text(
            """
            UPDATE upload_files
               SET scan_status = :status,
                   scan_failure_reason = :reason,
                   clean_key = :clean_key,
                   true_type = :true_type,
                   page_count = :pages,
                   name_mismatch = :mismatch,
                   scanned_at = now()
             WHERE id = :id AND upload_id = :upload
            """
        ),
        {
            "status": "passed" if passed else "failed",
            "reason": None if isinstance(verdict, PassedVerdict) else verdict.reason.value,
            "clean_key": verdict.clean_key if isinstance(verdict, PassedVerdict) else None,
            "true_type": verdict.true_type,
            "pages": verdict.page_count if isinstance(verdict, PassedVerdict) else None,
            "mismatch": verdict.name_mismatch,
            "id": verdict.file_id,
            "upload": upload_id,
        },
    )
    return bool(result.rowcount)


async def record_ingest_failure(
    connection: AsyncConnection, upload_id: UUID, file_id: UUID, reason: str
) -> None:
    """Why ingestion refused a file before any version row existed (no control block, a file
    Docling cannot read), so the knowledge screen shows it as failed, not as ingesting."""
    await connection.execute(
        text(
            "UPDATE upload_files SET ingest_failure_reason = :reason "
            "WHERE id = :id AND upload_id = :upload"
        ),
        {"reason": reason[:500], "id": file_id, "upload": upload_id},
    )


async def mark_failed(connection: AsyncConnection, document_id: UUID) -> None:
    await connection.execute(
        text(
            "UPDATE knowledge_documents SET status = 'failed', active = false, updated_at = now() "
            "WHERE id = :id"
        ),
        {"id": document_id},
    )


async def fail_unfinished(connection: AsyncConnection, upload_id: UUID) -> int:
    """Mark the upload's versions still `ingesting` as failed, when the job was given up. A live
    version (re-sent and kept `ready` and active) is never touched, so search is unchanged."""
    result = await connection.execute(
        text(
            "UPDATE knowledge_documents SET status = 'failed', updated_at = now() "
            "WHERE upload_id = :upload AND status = 'ingesting' AND NOT active"
        ),
        {"upload": upload_id},
    )
    return int(result.rowcount or 0)


async def active_documents(connection: AsyncConnection, scope: str) -> list[DocumentRow]:
    """The versions now searchable for a scope, with the collection that holds them."""
    result = await connection.execute(
        text(
            "SELECT id, scope, title, version, effective_date, active, status, collection "
            "FROM knowledge_documents "
            "WHERE scope = :scope AND active AND status = 'ready' ORDER BY title, effective_date"
        ),
        {"scope": scope},
    )
    return [_row(r) for r in result.all()]


async def record_index_version(
    connection: AsyncConnection,
    *,
    tenant_id: str,
    scope: str,
    alias: str,
    collection: str,
    stamp: EmbeddingStamp,
) -> UUID:
    result = await connection.execute(
        text(
            """
            INSERT INTO index_versions
                (tenant_id, scope, alias, collection, embedding_model, embedding_dimensions, status)
            VALUES (:tenant, :scope, :alias, :collection, :model, :dims, 'building')
            ON CONFLICT (collection) DO UPDATE SET status = 'building'
            RETURNING id
            """
        ),
        {
            "tenant": tenant_id,
            "scope": scope,
            "alias": alias,
            "collection": collection,
            "model": stamp.model,
            "dims": stamp.dimensions,
        },
    )
    return UUID(str(result.scalar_one()))


async def activate_index_version(
    connection: AsyncConnection, *, alias: str, index_version_id: UUID
) -> None:
    """Retire the alias's active version, then activate the new one (one per alias)."""
    await connection.execute(
        text(
            "UPDATE index_versions SET status = 'retired' "
            "WHERE alias = :alias AND status = 'active' AND id <> :id"
        ),
        {"alias": alias, "id": index_version_id},
    )
    await connection.execute(
        text("UPDATE index_versions SET status = 'active', activated_at = now() WHERE id = :id"),
        {"id": index_version_id},
    )


async def retire_index_version(connection: AsyncConnection, collection: str) -> None:
    await connection.execute(
        text("UPDATE index_versions SET status = 'retired' WHERE collection = :c"),
        {"c": collection},
    )


async def publish_documents(
    connection: AsyncConnection,
    *,
    collection: str,
    index_version_id: UUID,
    chunk_counts: dict[UUID, int],
    deactivated: list[UUID],
) -> None:
    """Every document in the new collection becomes ready and active. Superseded versions become
    inactive; one ingested only to be superseded at once is `ready` but never active."""
    for document_id, count in chunk_counts.items():
        await connection.execute(
            text(
                """
                UPDATE knowledge_documents
                   SET status = 'ready', active = true, collection = :collection,
                       index_version_id = :index, chunk_count = :count, updated_at = now()
                 WHERE id = :id
                """
            ),
            {
                "collection": collection,
                "index": index_version_id,
                "count": count,
                "id": document_id,
            },
        )
    for document_id in deactivated:
        await connection.execute(
            text(
                "UPDATE knowledge_documents SET active = false, updated_at = now(), "
                "status = CASE WHEN status = 'ingesting' THEN 'ready' ELSE status END "
                "WHERE id = :id"
            ),
            {"id": document_id},
        )
