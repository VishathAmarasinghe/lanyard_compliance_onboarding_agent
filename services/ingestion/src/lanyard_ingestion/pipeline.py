"""One ingestion job: policy files of one scope become the next version of its collection.

    parse (Docling) -> document control -> registry row -> section chunks -> chunk headers
    -> lock the scope -> new collection -> copy the documents that stay -> embed and write the
    new ones -> verify the count -> registry + alias swap in one step -> prune old versions

**Versions.** A collection holds every searchable document version of one scope. Rebuilding it
copies the points of documents that stay (with their vectors, no re-embedding) and writes the
new ones. When a document gets a new version, the old version stays searchable with
`valid_until` set to the new version's effective date, so a case starting before that date still
finds the rule that applies to it; once that date has passed, the old version is dropped and
marked inactive. Re-sending the same version replaces its chunks.

**Isolation.** The job's scope comes from the message and binds a `ScopedCollections`; every
collection name and every payload is checked against it before anything is written.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from uuid import UUID

from lanyard_contracts.knowledge import ANY, PolicyChunkPayload
from py_common.db import Database
from py_common.messaging.errors import PermanentError
from py_common.telemetry import tracer
from qdrant_client import models

from lanyard_ingestion import registry
from lanyard_ingestion.collections import (
    DENSE,
    SPARSE,
    CollectionScopeError,
    ScopedCollections,
)
from lanyard_ingestion.context import ChunkHeaderWriter, DocumentTooLong
from lanyard_ingestion.parse import (
    DoclingParser,
    UnsupportedPolicyFile,
    pdf_head_text,
    policy_format,
)
from lanyard_ingestion.registry import DocumentRow
from lanyard_ingestion.settings import IngestionSettings
from lanyard_ingestion.split import (
    Chunk,
    DocumentControl,
    PolicyMetadataError,
    precheck_control,
    read_control,
    split,
)
from lanyard_ingestion.vectors import DenseEncoder, SparseEncoder, encode

log = logging.getLogger(__name__)

POINT_NAMESPACE = uuid.UUID("2d8f4b6e-7a1c-4e9b-b3d5-6c0f1a2e8b47")
PERMANENT_FILE_ERRORS = (UnsupportedPolicyFile, PolicyMetadataError, DocumentTooLong)


def point_id(document_id: UUID, chunk_index: int) -> str:
    """The same point for the same chunk of the same version, on every run."""
    return str(uuid.uuid5(POINT_NAMESPACE, f"{document_id}:{chunk_index}"))


def embedding_text(header: str, text: str) -> str:
    """What both vectors are made from: the context sentence, then the chunk."""
    return f"{header}\n\n{text}" if header else text


@dataclass(frozen=True)
class PolicySource:
    """One policy file to ingest."""

    filename: str
    data: bytes
    mime: str | None = None
    upload_id: UUID | None = None
    file_id: UUID | None = None
    clean_key: str | None = None
    # What the uploader stated in the form, used when the document has no control block.
    stated_version: str | None = None
    stated_effective_date: date | None = None


@dataclass(frozen=True)
class PreparedDocument:
    row: DocumentRow
    control: DocumentControl
    chunks: list[Chunk]
    headers: list[str]
    filename: str


@dataclass(frozen=True)
class FailedFile:
    filename: str
    reason: str
    file_id: UUID | None = None
    registered: bool = False  # a registry row exists and is marked failed


@dataclass
class BuildResult:
    """What a job did, for logs, tests and `make ingest-demo`."""

    scope: str
    alias: str
    collection: str | None = None
    version: int | None = None
    previous: str | None = None
    points: int = 0
    documents: dict[str, int] = field(default_factory=dict)
    deactivated: list[str] = field(default_factory=list)
    failed: list[FailedFile] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Planned:
    """A document version that goes into the new collection, and where its points come from."""

    document_id: UUID
    title: str
    version: str
    effective_date: date
    valid_until: date | None
    prepared: PreparedDocument | None  # None: copied from the live collection


@dataclass(frozen=True)
class _Version:
    effective: date
    upload: int  # 1 for a version in this job, so it wins a tie with a live one
    row: DocumentRow
    prepared: PreparedDocument | None


def plan_versions(
    live: Sequence[DocumentRow], prepared: Sequence[PreparedDocument], today: date
) -> tuple[list[_Planned], list[DocumentRow]]:
    """Which versions the new collection holds, with `valid_until`; and which are dropped.

    Per title, versions are ordered by effective date (a new upload wins a tie). Each version is
    valid until the next one's effective date. A version whose `valid_until` has passed is
    dropped, unless it is the newest of its title.
    """
    new_ids = {p.row.id for p in prepared}
    by_title: dict[str, list[_Version]] = defaultdict(list)
    for row in live:
        if row.id not in new_ids:
            by_title[row.title].append(_Version(row.effective_date, 0, row, None))
    for p in prepared:
        by_title[p.row.title].append(_Version(p.control.effective_date, 1, p.row, p))

    planned: list[_Planned] = []
    dropped: list[DocumentRow] = []
    for title in sorted(by_title):
        ordered = sorted(by_title[title], key=lambda v: (v.effective, v.upload))
        # Same effective date: only the last (the newest upload) survives.
        versions: list[_Version] = []
        for version in ordered:
            if versions and versions[-1].effective == version.effective:
                dropped.append(versions.pop().row)
            versions.append(version)
        for index, version in enumerate(versions):
            valid_until = versions[index + 1].effective if index + 1 < len(versions) else None
            if valid_until is not None and valid_until <= today:
                # Superseded already: kept in the registry as an inactive version.
                dropped.append(version.row)
                continue
            name = version.prepared.control.version if version.prepared else version.row.version
            planned.append(
                _Planned(
                    version.row.id, title, name, version.effective, valid_until, version.prepared
                )
            )
    return planned, dropped


def _document_key(scope: str, title: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in title.lower())
    slug = "-".join(part for part in slug.split("-") if part)[:80] or "document"
    return f"{scope}/{slug}"


class PolicyIngestor:
    """Runs ingestion jobs. One per process; jobs for one scope are serialised by a lock."""

    def __init__(
        self,
        *,
        db: Database,
        collections: Callable[[str], ScopedCollections],
        parser: DoclingParser,
        headers: ChunkHeaderWriter,
        dense: DenseEncoder,
        sparse: SparseEncoder,
        settings: IngestionSettings,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self._db = db
        self._collections = collections
        self._parser = parser
        self._headers = headers
        self._dense = dense
        self._sparse = sparse
        self._settings = settings
        self._today = today

    # ----------------------------------------------------------------------------- the job

    async def ingest(
        self, tenant_id: str, scope: str, sources: Sequence[PolicySource]
    ) -> BuildResult:
        try:
            scoped = self._collections(scope)
        except CollectionScopeError as exc:
            raise PermanentError(str(exc)) from exc
        result = BuildResult(scope=scope, alias=scoped.alias)
        with tracer("lanyard.ingestion").start_as_current_span(
            "ingestion.job", attributes={"lanyard.scope": scope, "lanyard.files": len(sources)}
        ):
            async with self._db.transaction(tenant_id) as connection:
                if not await registry.scope_exists(connection, scope):
                    raise PermanentError(f"unknown knowledge scope {scope!r}")
                country = (
                    None if scope == "shared" else await registry.client_country(connection, scope)
                )
            prepared: list[PreparedDocument] = []
            for source in sources:
                document = await self._prepare(tenant_id, scope, source, result)
                if document is not None:
                    prepared.append(document)
            if prepared:
                await self._build(tenant_id, scoped, prepared, country, result)
        log.info(
            "ingestion job finished",
            extra={
                "scope": scope,
                "collection": result.collection,
                "points": result.points,
                "documents": len(result.documents),
                "failed": len(result.failed),
            },
        )
        return result

    async def _prepare(
        self, tenant_id: str, scope: str, source: PolicySource, result: BuildResult
    ) -> PreparedDocument | None:
        row: DocumentRow | None = None
        try:
            if len(source.data) > self._settings.max_file_bytes:
                raise UnsupportedPolicyFile(f"{source.filename}: over the size limit")
            await self._precheck(source)
            parsed = await self._parser.parse(
                source.data, filename=source.filename, mime=source.mime
            )
            control = read_control(
                parsed,
                fallback_title=PurePosixPath(source.filename).stem.replace("-", " "),
                stated_version=source.stated_version,
                stated_effective_date=source.stated_effective_date,
            )
            async with self._db.transaction(tenant_id) as connection:
                row = await registry.register_version(
                    connection,
                    tenant_id=tenant_id,
                    scope=scope,
                    title=control.title,
                    version=control.version,
                    effective_date=control.effective_date,
                    upload_id=source.upload_id,
                    file_id=source.file_id,
                    clean_key=source.clean_key,
                )
            chunks = split(parsed, max_tokens=self._settings.max_chunk_tokens)
            if not chunks:
                raise PolicyMetadataError("no policy text under any heading")
            headers, _usage = await self._headers.headers(
                chunks, title=control.title, document=parsed.markdown
            )
        except PERMANENT_FILE_ERRORS as exc:
            reason = str(exc)[:500]
            log.warning("policy file refused", extra={"file": source.filename, "reason": reason})
            result.failed.append(
                FailedFile(source.filename, reason, source.file_id, registered=row is not None)
            )
            if row is not None:
                async with self._db.transaction(tenant_id) as connection:
                    await registry.mark_failed(connection, row.id)
            return None
        return PreparedDocument(row, control, chunks, headers, source.filename)

    @staticmethod
    async def _precheck(source: PolicySource) -> None:
        """A PDF's slow parse takes minutes on the shared CPU; one that can state no version or
        effective date is refused from its text layer first, in well under a second."""
        if policy_format(source.filename, source.mime) != "pdf":
            return
        head = await asyncio.to_thread(pdf_head_text, source.data)
        if head.strip():
            precheck_control(
                head,
                stated_version=source.stated_version,
                stated_effective_date=source.stated_effective_date,
            )

    # ----------------------------------------------------------------------------- the build

    async def _build(
        self,
        tenant_id: str,
        scoped: ScopedCollections,
        prepared: list[PreparedDocument],
        country: str | None,
        result: BuildResult,
    ) -> None:
        stamp = scoped.template.stamp
        async with self._db.transaction(tenant_id) as connection:
            await registry.lock_scope(connection, tenant_id, scoped.alias)
            live_rows = await registry.active_documents(connection, scoped.scope)
            planned, dropped = plan_versions(live_rows, prepared, self._today())
            previous = await scoped.active()
            name, version = await scoped.create_next()
            index_id = await registry.record_index_version(
                connection,
                tenant_id=tenant_id,
                scope=scoped.scope,
                alias=scoped.alias,
                collection=name,
                stamp=stamp,
            )
            counts: dict[UUID, int] = {}
            copied = [p for p in planned if p.prepared is None]
            if copied:
                if previous is None:
                    raise RuntimeError(f"{scoped.alias}: registry lists live documents, no alias")
                counts.update(await self._copy(scoped, previous, name, copied))
            for plan in planned:
                if plan.prepared is not None:
                    counts[plan.document_id] = await self._write_new(
                        tenant_id, scoped, name, plan, country
                    )
            expected = sum(counts.values())
            stored = await scoped.count(name)
            if stored != expected:
                raise RuntimeError(f"{name}: wrote {expected} points, collection holds {stored}")
            await registry.publish_documents(
                connection,
                collection=name,
                index_version_id=index_id,
                chunk_counts=counts,
                deactivated=[row.id for row in dropped],
            )
            await registry.activate_index_version(
                connection, alias=scoped.alias, index_version_id=index_id
            )
            # Last step before commit: if the swap fails, the registry rolls back with it.
            result.previous = await scoped.swap(name)
        result.collection, result.version, result.points = name, version, expected
        result.documents = {f"{p.title}@{p.version}": counts[p.document_id] for p in planned}
        result.deactivated = [f"{row.title}@{row.version}" for row in dropped]
        try:
            result.pruned = await scoped.prune(self._settings.retired_versions_kept)
        except Exception:  # pruning is housekeeping; the new version is already live
            log.warning("could not prune old collection versions", exc_info=True)

    async def _copy(
        self,
        scoped: ScopedCollections,
        source: str,
        target: str,
        plans: list[_Planned],
    ) -> dict[UUID, int]:
        """Copy the points of documents that stay, with their vectors, updating validity."""
        by_id = {str(p.document_id): p for p in plans}
        counts: dict[UUID, int] = {p.document_id: 0 for p in plans}
        flt = models.Filter(
            must=[models.FieldCondition(key="document_id", match=models.MatchAny(any=list(by_id)))]
        )
        offset: models.ExtendedPointId | None = None
        while True:
            records, offset = await scoped.client.scroll(
                collection_name=scoped.own(source),
                scroll_filter=flt,
                limit=self._settings.upsert_batch_size,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            points = []
            for record in records:
                payload = PolicyChunkPayload.model_validate(record.payload)
                plan = by_id[str(payload.document_id)]
                updated = payload.model_copy(
                    update={"valid_until": plan.valid_until, "active": True}
                )
                self._guard(scoped, updated)
                points.append(
                    models.PointStruct(
                        id=record.id,
                        vector=record.vector,  # type: ignore[arg-type]
                        payload=updated.model_dump(mode="json"),
                    )
                )
                counts[plan.document_id] += 1
            if points:
                await scoped.upsert(target, points)
            if offset is None:
                break
        return counts

    async def _write_new(
        self,
        tenant_id: str,
        scoped: ScopedCollections,
        target: str,
        plan: _Planned,
        client_country: str | None,
    ) -> int:
        prepared = plan.prepared
        assert prepared is not None  # noqa: S101 - narrowed by the caller
        control = prepared.control
        country = list(control.country)
        if country == [ANY] and client_country is not None:
            country = [client_country]
        payloads = [
            PolicyChunkPayload(
                tenant_id=tenant_id,
                client=scoped.scope,
                document_id=plan.document_id,
                document_key=_document_key(scoped.scope, control.title),
                document=control.title,
                version=control.version,
                document_type=control.document_type,
                section_path=list(chunk.section_path),
                clause=chunk.clause,
                page=chunk.page,
                effective_date=control.effective_date,
                valid_until=plan.valid_until,
                country=country,
                contract_type=list(control.contract_type),
                active=True,
                chunk_index=chunk.index,
                header=header,
                text=chunk.text,
            )
            for chunk, header in zip(prepared.chunks, prepared.headers, strict=True)
        ]
        size = self._settings.upsert_batch_size
        for start in range(0, len(payloads), size):
            batch = payloads[start : start + size]
            vectors = await encode(
                [embedding_text(p.header, p.text) for p in batch], self._dense, self._sparse
            )
            points = []
            for payload, vector in zip(batch, vectors, strict=True):
                self._guard(scoped, payload)
                points.append(
                    models.PointStruct(
                        id=point_id(payload.document_id, payload.chunk_index),
                        vector={DENSE: vector.dense, SPARSE: vector.sparse},
                        payload=payload.model_dump(mode="json"),
                    )
                )
            await scoped.upsert(target, points)
        return len(payloads)

    @staticmethod
    def _guard(scoped: ScopedCollections, payload: PolicyChunkPayload) -> None:
        if payload.client != scoped.scope:
            raise CollectionScopeError(
                f"a point for {payload.client!r} may not be written to {scoped.alias}"
            )
