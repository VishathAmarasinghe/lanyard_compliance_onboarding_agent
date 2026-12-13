"""SPEC-12 acceptance against real Postgres and a real Qdrant server.

- Re-ingesting a policy builds version 2 and moves the alias in one step.
- Every point carries the full payload.
- A job for one client cannot write to another client's collection.
- R12-3: a worker configured with a different embedding model exits with a clear error.
- R12-1 / commit 6: the demo policies and both entity collections, end to end.

Embeddings and BM25 are deterministic stand-ins and chunk headers come from the scripted fake
model (rule 5); Docling, Postgres and Qdrant are real.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest
from ingestion_testkit import (
    POLICIES,
    PROMPTS,
    READ_KEY,
    REPO_ROOT,
    STAMP,
    TENANT,
    WRITE_KEY,
    HashDense,
    HashSparse,
    PgEnv,
    QdrantServer,
    fast_config,
    markdown_policy,
)
from langchain_core.messages import AIMessage
from lanyard_contracts.events import (
    EventType,
    FailedVerdict,
    FailureReason,
    IngestRequested,
    PassedVerdict,
    build_envelope,
)
from lanyard_contracts.knowledge import EntityPayload, PolicyChunkPayload
from lanyard_ingestion import registry
from lanyard_ingestion.collections import (
    DENSE,
    SPARSE,
    CollectionScopeError,
    CollectionTemplate,
    entity_collections,
    policy_collections,
)
from lanyard_ingestion.context import ChunkHeaderWriter
from lanyard_ingestion.demo import discover, sources
from lanyard_ingestion.entities import EntityIndexer
from lanyard_ingestion.parse import DoclingParser
from lanyard_ingestion.pipeline import PolicyIngestor, PolicySource
from lanyard_ingestion.settings import IngestionSettings
from lanyard_ingestion.worker import IngestWorker
from py_common.llm import ModelLayer
from py_common.llm.fake import ScriptedFakeChatModel
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.messaging.topology import RETRY_LIMIT
from py_common.vectors import qdrant_client
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from sqlalchemy import text

pytestmark = pytest.mark.integration

PARSER = DoclingParser()
TODAY = date(2026, 11, 27)


def _headers() -> ScriptedFakeChatModel:
    """A header model that answers every call, naming the chunk's first line."""

    def respond(messages: list[Any]) -> AIMessage:
        chunk = str(messages[-1].content).split("\n")[1]
        return AIMessage(content=f"Context for {chunk}.")

    return ScriptedFakeChatModel(script=[respond] * 500)


def _ingestor(pg: PgEnv, qdrant: AsyncQdrantClient, **settings: Any) -> PolicyIngestor:
    layer = ModelLayer(fast_config(), overrides={"gpt-6-luna": _headers()})
    return PolicyIngestor(
        db=pg.db,
        collections=policy_collections(qdrant, CollectionTemplate(STAMP)),
        parser=PARSER,
        headers=ChunkHeaderWriter(layer, prompts_dir=PROMPTS),
        dense=HashDense(),
        sparse=HashSparse(),
        settings=IngestionSettings(**settings),
        today=lambda: TODAY,
    )


async def _payloads(qdrant: AsyncQdrantClient, name: str) -> list[PolicyChunkPayload]:
    records, _ = await qdrant.scroll(name, limit=1000, with_payload=True)
    return [PolicyChunkPayload.model_validate(r.payload) for r in records]


async def _alias(qdrant: AsyncQdrantClient, alias: str) -> str | None:
    for found in (await qdrant.get_aliases()).aliases:
        if found.alias_name == alias:
            return found.collection_name
    return None


def _rows(pg: PgEnv, sql: str) -> list[Any]:
    with pg.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        return list(conn.execute(text(sql)).all())


NORTHBANK_V1 = markdown_policy(
    "Northbank Financial onboarding policy",
    version="1.0",
    effective="2026-01-01",
    sections=[
        ("2. Additional checks", "Northbank requires these checks."),
        ("2.1 Background-check consent", "Every candidate signs the consent form."),
    ],
)
NORTHBANK_V2 = markdown_policy(
    "Northbank Financial onboarding policy",
    version="2.0",
    effective="2026-11-01",
    sections=[
        ("2. Additional checks", "Northbank requires these checks."),
        ("2.1 Background-check consent", "Consent is signed before any screening."),
        ("2.5 Credit check", "A credit check is run for finance roles."),
    ],
)


# --------------------------------------------------------------------- acceptance 1: versions


async def test_reingesting_a_policy_builds_version_2_and_moves_the_alias_in_one_step(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    ingestor = _ingestor(pg, qdrant)
    first = await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V1)])
    assert (first.collection, first.version, first.previous) == ("policies__northbank__v1", 1, None)
    assert await _alias(qdrant, "policies__northbank") == "policies__northbank__v1"

    second = await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V2)])
    assert (second.collection, second.version) == ("policies__northbank__v2", 2)
    assert second.previous == "policies__northbank__v1"
    assert await _alias(qdrant, "policies__northbank") == "policies__northbank__v2"
    # Version 1 of the document took effect before version 2's date, which has passed: dropped.
    assert second.deactivated == ["Northbank Financial onboarding policy@1.0"]
    live = await _payloads(qdrant, "policies__northbank")
    assert {p.version for p in live} == {"2.0"}
    assert any(p.clause == "2.5" for p in live)

    documents = _rows(
        pg,
        "SELECT version, status, active, collection, chunk_count FROM knowledge_documents "
        "ORDER BY version",
    )
    assert documents == [
        ("1.0", "ready", False, "policies__northbank__v1", 2),
        ("2.0", "ready", True, "policies__northbank__v2", 3),
    ]
    indexes = _rows(
        pg,
        "SELECT collection, status, embedding_model, embedding_dimensions FROM index_versions "
        "ORDER BY collection",
    )
    assert indexes == [
        ("policies__northbank__v1", "retired", STAMP.model, STAMP.dimensions),
        ("policies__northbank__v2", "active", STAMP.model, STAMP.dimensions),
    ]


async def test_a_future_version_keeps_the_current_one_searchable_until_it_takes_effect(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    ingestor = _ingestor(pg, qdrant)
    await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V1)])
    future = NORTHBANK_V2.replace(b"2026-11-01", b"2027-01-01")
    result = await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", future)])
    live = await _payloads(qdrant, result.collection or "")
    by_version = {p.version: p for p in live}
    assert by_version["1.0"].valid_until == date(2027, 1, 1)
    assert by_version["2.0"].valid_until is None
    # Copied points keep their vectors: the stand-in encoder embedded only the new version.
    records, _ = await qdrant.scroll(result.collection or "", limit=100, with_vectors=True)
    assert all(DENSE in r.vector and SPARSE in r.vector for r in records)  # type: ignore[operator]


async def test_other_documents_of_the_scope_are_carried_into_the_new_version(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    ingestor = _ingestor(pg, qdrant)
    annex = markdown_policy(
        "Northbank accepted documents annex",
        document_type="accepted_documents",
        sections=[("1. Accepted documents", "A passport or a share code result.")],
    )
    await ingestor.ingest(
        TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V1), PolicySource("a.md", annex)]
    )
    result = await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V2)])
    titles = {p.document for p in await _payloads(qdrant, result.collection or "")}
    assert titles == {"Northbank Financial onboarding policy", "Northbank accepted documents annex"}


# ------------------------------------------------------------------ acceptance 2: full payload


async def test_every_point_carries_the_full_payload(pg: PgEnv, qdrant: AsyncQdrantClient) -> None:
    ingestor = _ingestor(pg, qdrant)
    pdf = (POLICIES / "northbank" / "onboarding-policy.pdf").read_bytes()
    result = await ingestor.ingest(
        TENANT, "northbank", [PolicySource("onboarding-policy.pdf", pdf, "application/pdf")]
    )
    records, _ = await qdrant.scroll(
        "policies__northbank", limit=100, with_payload=True, with_vectors=True
    )
    assert len(records) == result.points > 0
    document_ids = {row[0] for row in _rows(pg, "SELECT id FROM knowledge_documents")}
    for record in records:
        payload = PolicyChunkPayload.model_validate(record.payload)
        # Architecture §12: client, document, version, section path, clause, page, effective
        # date, country, contract type, document type and active.
        assert payload.tenant_id == TENANT
        assert payload.client == "northbank"
        assert payload.document == "Northbank Financial onboarding policy"
        assert payload.document_id in document_ids
        assert payload.document_key == "northbank/northbank-financial-onboarding-policy"
        assert payload.version == "1.0"
        assert payload.page == 1
        assert payload.effective_date == date(2026, 1, 1)
        assert payload.country == ["GB"]
        assert payload.contract_type == ["any"]
        assert payload.document_type.value == "onboarding_policy"
        assert payload.active is True
        assert payload.header.startswith("Context for ")
        assert payload.text
        assert set(record.vector) == {DENSE, SPARSE}  # type: ignore[arg-type]
        if payload.clause is not None:
            assert payload.section_path[-1].startswith(payload.clause)
    consent = [p for p in await _payloads(qdrant, "policies__northbank") if p.clause == "2.1"]
    assert len(consent) == 1
    assert consent[0].section_path == ["2. Additional checks", "2.1 Background-check consent"]


async def test_payload_indexes_exist_for_the_retrieval_filters(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    await _ingestor(pg, qdrant).ingest(TENANT, "lumio", [PolicySource("l.md", NORTHBANK_V1)])
    info = await qdrant.get_collection("policies__lumio")
    assert {"client", "active", "effective_date", "country", "contract_type"} <= set(
        info.payload_schema
    )
    hits = await qdrant.query_points(
        "policies__lumio",
        query=models.SparseVector(**(await HashSparse().encode(["consent"]))[0].model_dump()),
        using=SPARSE,
        query_filter=models.Filter(
            must=[
                models.FieldCondition(key="client", match=models.MatchValue(value="lumio")),
                models.FieldCondition(key="active", match=models.MatchValue(value=True)),
                models.FieldCondition(
                    key="effective_date",
                    range=models.DatetimeRange(lte=datetime(2026, 12, 1, tzinfo=UTC)),
                ),
            ]
        ),
        limit=3,
    )
    assert hits.points
    assert hits.points[0].payload is not None
    assert hits.points[0].payload["clause"] == "2.1"


# ------------------------------------------------------------------- acceptance 3: isolation


async def test_a_job_for_one_client_cannot_write_to_another_clients_collection(
    pg: PgEnv, qdrant: AsyncQdrantClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingestor = _ingestor(pg, qdrant)
    await ingestor.ingest(TENANT, "northbank", [PolicySource("nb.md", NORTHBANK_V1)])
    before = (await qdrant.count("policies__northbank")).count

    # The scope bound to a Lumio job refuses Northbank's collection by name...
    lumio = policy_collections(qdrant, CollectionTemplate(STAMP))("lumio")
    with pytest.raises(CollectionScopeError):
        await lumio.upsert("policies__northbank__v1", [])
    with pytest.raises(CollectionScopeError):
        await lumio.swap("policies__northbank__v1")

    # ...and a Lumio job whose payloads claim another client is refused before any write.
    import lanyard_ingestion.pipeline as pipeline

    real = pipeline.PolicyChunkPayload

    def forged(**fields: Any) -> PolicyChunkPayload:
        return real(**{**fields, "client": "northbank"})

    monkeypatch.setattr(pipeline, "PolicyChunkPayload", forged)
    with pytest.raises(CollectionScopeError, match="northbank"):
        await ingestor.ingest(TENANT, "lumio", [PolicySource("l.md", NORTHBANK_V1)])
    monkeypatch.undo()

    assert (await qdrant.count("policies__northbank")).count == before
    assert await _alias(qdrant, "policies__lumio") is None  # the failed job swapped nothing
    lumio_versions = _rows(
        pg, "SELECT count(*) FROM index_versions WHERE alias = 'policies__lumio'"
    )
    assert lumio_versions == [(0,)]  # its registry rows rolled back with it


async def test_an_unknown_scope_is_a_permanent_failure(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    with pytest.raises(PermanentError, match="unknown knowledge scope"):
        await _ingestor(pg, qdrant).ingest(TENANT, "acme", [PolicySource("a.md", NORTHBANK_V1)])
    with pytest.raises(PermanentError):
        await _ingestor(pg, qdrant).ingest(TENANT, "lumio__v9", [PolicySource("a.md", b"x")])


async def test_only_the_write_key_can_write(
    pg: PgEnv, qdrant: AsyncQdrantClient, qdrant_server: QdrantServer
) -> None:
    await _ingestor(pg, qdrant).ingest(TENANT, "lumio", [PolicySource("l.md", NORTHBANK_V1)])
    reader = qdrant_client("read", qdrant_server.settings())
    try:
        assert (await reader.count("policies__lumio")).count > 0  # reads work
        with pytest.raises(UnexpectedResponse) as refused:
            await reader.delete_collection("policies__lumio__v1")
        assert refused.value.status_code == 403
        with pytest.raises(UnexpectedResponse):
            await reader.update_collection_aliases(
                change_aliases_operations=[
                    models.DeleteAliasOperation(
                        delete_alias=models.DeleteAlias(alias_name="policies__lumio")
                    )
                ]
            )
    finally:
        await reader.close()


async def test_a_bad_file_fails_alone_and_is_marked_failed(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    no_date = b"# Lumio policy\n\nVersion: 3\n\n## 1. Scope\n\nText.\n"
    result = await _ingestor(pg, qdrant).ingest(
        TENANT,
        "lumio",
        [PolicySource("bad.md", no_date), PolicySource("good.md", NORTHBANK_V1)],
    )
    assert [f.filename for f in result.failed] == ["bad.md"]
    assert result.collection == "policies__lumio__v1"
    oversize = await _ingestor(pg, qdrant, max_file_bytes=10).ingest(
        TENANT, "orbit", [PolicySource("big.md", NORTHBANK_V1)]
    )
    assert oversize.collection is None
    assert "size limit" in oversize.failed[0].reason


# -------------------------------------------------------------------- the message handler


class MemoryStore:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.buckets = type("Buckets", (), {"clean": "clean", "quarantine": "quarantine"})()

    async def get(self, bucket: str, key: str) -> bytes:
        assert bucket == "clean"  # the worker never reads quarantine
        return self.objects[key]


async def test_ingest_requested_indexes_the_clean_copies_of_the_upload(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    upload_id, file_id = uuid.uuid4(), uuid.uuid4()
    key = f"clean/{TENANT}/{upload_id}/policy.md"
    verdict = PassedVerdict(
        file_id=file_id,
        filename="orbit-policy.md",
        sha256="0" * 64,
        source="manual_upload",
        clean_key=key,
        true_type="text/csv",
    )
    envelope = build_envelope(
        IngestRequested(upload_id=upload_id, client_id="orbit", files=[verdict]),
        tenant_id=TENANT,
        idempotency_key=f"ingest.requested:{upload_id}",
    )
    assert envelope.type is EventType.INGEST_REQUESTED
    _uploaded(pg, upload_id, [(file_id, "orbit-policy.md")])
    worker = IngestWorker(_ingestor(pg, qdrant), MemoryStore({key: NORTHBANK_V1}), pg.db)  # type: ignore[arg-type]
    async with pg.db.transaction(TENANT) as connection:
        await worker.handle(MessageContext(envelope, connection, 0, "ingest.requested"))
    assert await _alias(qdrant, "policies__orbit") == "policies__orbit__v1"
    rows = _rows(pg, "SELECT upload_id, file_id, clean_key, status FROM knowledge_documents")
    assert rows == [(upload_id, file_id, key, "ready")]
    assert _file_rows(pg) == [("orbit-policy.md", "passed", None, key, None)]


def _uploaded(pg: PgEnv, upload_id: uuid.UUID, files: list[tuple[uuid.UUID, str]]) -> None:
    """The rows the API wrote when the policy was uploaded."""
    with pg.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(
            text(
                "INSERT INTO uploads (id, tenant_id, purpose, knowledge_scope, "
                "expected_file_count) VALUES (:u, :t, 'policy', 'orbit', :n)"
            ),
            {"u": upload_id, "t": TENANT, "n": len(files)},
        )
        for file_id, name in files:
            conn.execute(
                text(
                    "INSERT INTO upload_files (id, tenant_id, upload_id, sha256, filename, "
                    "declared_type, size, source) VALUES (:f, :t, :u, :s, :name, "
                    "'text/markdown', 100, 'manual_upload')"
                ),
                {"f": file_id, "t": TENANT, "u": upload_id, "s": "0" * 64, "name": name},
            )


def _file_rows(pg: PgEnv) -> list[Any]:
    return _rows(
        pg,
        "SELECT filename, scan_status, scan_failure_reason, clean_key, ingest_failure_reason "
        "FROM upload_files ORDER BY filename",
    )


class _Peeking:
    """An ingestor that records what another connection sees while the job runs."""

    def __init__(self, inner: PolicyIngestor, pg: PgEnv) -> None:
        self._inner = inner
        self._pg = pg
        self.seen: list[Any] = []

    async def ingest(self, *args: Any, **kwargs: Any) -> Any:
        self.seen = _file_rows(self._pg)
        return await self._inner.ingest(*args, **kwargs)


async def test_the_scan_verdict_is_visible_while_the_policy_is_being_indexed(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    """The knowledge screen reads the upload from another connection: during a long job it must
    already see the file as passed ("Ingesting"), not pending ("Scanning")."""
    upload_id, file_id = uuid.uuid4(), uuid.uuid4()
    key = f"clean/{TENANT}/{upload_id}/policy.md"
    verdict = PassedVerdict(
        file_id=file_id,
        filename="orbit-policy.md",
        sha256="0" * 64,
        source="manual_upload",
        clean_key=key,
        true_type="text/markdown",
    )
    envelope = build_envelope(
        IngestRequested(upload_id=upload_id, client_id="orbit", files=[verdict]),
        tenant_id=TENANT,
        idempotency_key=f"ingest.requested:{upload_id}",
    )
    _uploaded(pg, upload_id, [(file_id, "orbit-policy.md")])
    ingestor = _Peeking(_ingestor(pg, qdrant), pg)
    worker = IngestWorker(ingestor, MemoryStore({key: NORTHBANK_V1}), pg.db)  # type: ignore[arg-type]
    async with pg.db.transaction(TENANT) as connection:
        await worker.handle(MessageContext(envelope, connection, 0, "ingest.requested"))
    assert ingestor.seen == [("orbit-policy.md", "passed", None, key, None)]


async def test_a_policy_refused_by_the_scan_is_recorded_as_refused(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    upload_id, file_id = uuid.uuid4(), uuid.uuid4()
    refused = FailedVerdict(
        file_id=file_id,
        filename="notes.txt",
        sha256="0" * 64,
        source="manual_upload",
        reason=FailureReason.UNSUPPORTED,
        true_type="text/plain",
    )
    envelope = build_envelope(
        IngestRequested(upload_id=upload_id, client_id="orbit", refused=[refused]),
        tenant_id=TENANT,
        idempotency_key=f"ingest.requested:{upload_id}",
    )
    _uploaded(pg, upload_id, [(file_id, "notes.txt")])
    worker = IngestWorker(_ingestor(pg, qdrant), MemoryStore({}), pg.db)  # type: ignore[arg-type]
    async with pg.db.transaction(TENANT) as connection:
        await worker.handle(MessageContext(envelope, connection, 0, "ingest.requested"))
    assert _file_rows(pg) == [("notes.txt", "failed", "unsupported", None, None)]
    assert _rows(pg, "SELECT count(*) FROM knowledge_documents") == [(0,)]
    assert await _alias(qdrant, "policies__orbit") is None, "nothing was indexed"


async def test_a_markdown_policy_without_a_control_block_is_recorded_as_unreadable(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    upload_id, good_id, bad_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    good_key = f"{TENANT}/{upload_id}/{good_id}.md"
    bad_key = f"{TENANT}/{upload_id}/{bad_id}.md"
    files = [
        PassedVerdict(
            file_id=file_id,
            filename=name,
            sha256="0" * 64,
            source="manual_upload",
            clean_key=key,
            true_type="text/markdown",
        )
        for file_id, name, key in (
            (good_id, "northbank.md", good_key),
            (bad_id, "notes.md", bad_key),
        )
    ]
    envelope = build_envelope(
        IngestRequested(upload_id=upload_id, client_id="orbit", files=files),
        tenant_id=TENANT,
        idempotency_key=f"ingest.requested:{upload_id}",
    )
    _uploaded(pg, upload_id, [(good_id, "northbank.md"), (bad_id, "notes.md")])
    store = MemoryStore({good_key: NORTHBANK_V1, bad_key: b"# Notes\n\nNo control block.\n"})
    worker = IngestWorker(_ingestor(pg, qdrant), store, pg.db)  # type: ignore[arg-type]
    async with pg.db.transaction(TENANT) as connection:
        await worker.handle(MessageContext(envelope, connection, 0, "ingest.requested"))
    (good, bad) = _file_rows(pg)
    assert good == ("northbank.md", "passed", None, good_key, None)
    assert bad[:4] == ("notes.md", "passed", None, bad_key)
    assert "states no version" in bad[4], "the reason shows on the knowledge screen"
    rows = _rows(pg, "SELECT file_id, status FROM knowledge_documents")
    assert rows == [(good_id, "ready")], "the good file is still indexed"


class _RegistersThenFails:
    """An ingestor that registers the version, as the real one does, then loses the model."""

    def __init__(self, pg: PgEnv) -> None:
        self._pg = pg

    async def ingest(self, tenant_id: str, scope: str, sources: list[PolicySource]) -> Any:
        async with self._pg.db.transaction(tenant_id) as connection:
            for source in sources:
                await registry.register_version(
                    connection,
                    tenant_id=tenant_id,
                    scope=scope,
                    title="Shop and Office Act",
                    version="2024",
                    effective_date=date(2024, 5, 13),
                    upload_id=source.upload_id,
                    file_id=source.file_id,
                    clean_key=source.clean_key,
                )
        raise ConnectionError("both model providers failed")


def _shop_act(pg: PgEnv) -> tuple[uuid.UUID, Any, IngestWorker]:
    upload_id, file_id = uuid.uuid4(), uuid.uuid4()
    key = f"{TENANT}/{upload_id}/{file_id}.pdf"
    verdict = PassedVerdict(
        file_id=file_id,
        filename="shop-act.pdf",
        sha256="0" * 64,
        source="manual_upload",  # type: ignore[arg-type]
        clean_key=key,
        true_type="application/pdf",
    )
    envelope = build_envelope(
        IngestRequested(upload_id=upload_id, client_id="orbit", files=[verdict]),
        tenant_id=TENANT,
        idempotency_key=f"ingest.requested:{upload_id}",
    )
    _uploaded(pg, upload_id, [(file_id, "shop-act.pdf")])
    worker = IngestWorker(_RegistersThenFails(pg), MemoryStore({key: b"%PDF"}), pg.db)  # type: ignore[arg-type]
    return upload_id, envelope, worker


async def test_a_job_given_up_after_its_last_retry_is_marked_failed(pg: PgEnv) -> None:
    """2026-12-13 dry run: a job dead-lettered after its retries left its version "ingesting"
    for ever. On the last attempt the version becomes failed and the file says why."""
    _upload, envelope, worker = _shop_act(pg)
    async with pg.db.transaction(TENANT) as connection:
        with pytest.raises(ConnectionError):
            await worker.handle(MessageContext(envelope, connection, 0, "ingest.requested"))
    assert _rows(pg, "SELECT status FROM knowledge_documents") == [("ingesting",)], (
        "a retry follows, so nothing is marked failed yet"
    )
    async with pg.db.transaction(TENANT) as connection:
        with pytest.raises(ConnectionError):
            await worker.handle(
                MessageContext(envelope, connection, RETRY_LIMIT, "ingest.requested")
            )
    assert _rows(pg, "SELECT status, active FROM knowledge_documents") == [("failed", False)]
    (row,) = _file_rows(pg)
    assert row[:2] == ("shop-act.pdf", "passed")
    assert "last retry" in row[4]


async def test_giving_up_never_touches_a_live_version(pg: PgEnv) -> None:
    upload_id, envelope, worker = _shop_act(pg)
    with pg.admin.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO knowledge_documents (tenant_id, scope, title, version, "
                "effective_date, status, active, upload_id) VALUES (:t, 'orbit', "
                "'Shop and Office Act', '2024', '2024-05-13', 'ready', true, :u)"
            ),
            {"t": TENANT, "u": upload_id},
        )
    async with pg.db.transaction(TENANT) as connection:
        with pytest.raises(ConnectionError):
            await worker.handle(
                MessageContext(envelope, connection, RETRY_LIMIT, "ingest.requested")
            )
    assert _rows(pg, "SELECT status, active FROM knowledge_documents") == [("ready", True)]


# ------------------------------------------------------------- R12-3: the stamp check at start


def test_a_worker_configured_with_another_embedding_model_exits_with_a_clear_error(
    qdrant_server: QdrantServer, pg: PgEnv, tmp_path: Any
) -> None:
    import asyncio

    async def plant() -> None:
        client = qdrant_client("write", qdrant_server.settings())
        try:
            scoped = policy_collections(client, CollectionTemplate(STAMP))("lumio")
            name, _ = await scoped.create_next()
            await scoped.swap(name)
        finally:
            await client.close()

    asyncio.run(plant())  # a collection embedded with 16-dim vectors; models.yaml says 3072
    env = {
        **os.environ,
        "QDRANT_URL": qdrant_server.url,
        "QDRANT_WRITE_KEY": WRITE_KEY,
        "QDRANT_READ_KEY": READ_KEY,
        "POSTGRES_INGESTION_PASSWORD": "unused",
        "VALKEY_INGESTION_PASSWORD": "unused",
        "OPENAI_API_KEY": "test-key",
        "LANYARD_MODELS_CONFIG": str(REPO_ROOT / "config" / "models.yaml"),
    }
    done = subprocess.run(
        [sys.executable, "-m", "lanyard_ingestion", "serve"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 3, done.stderr
    assert "refusing to start" in done.stderr
    assert "text-embedding-3-large (16 dims" in done.stderr
    assert "3072 dims" in done.stderr

    workflow = subprocess.run(
        [sys.executable, "-m", "lanyard_workflow"],
        env={**env, "POSTGRES_WORKFLOW_PASSWORD": "unused", "RABBITMQ_WORKFLOW_PASSWORD": "x"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert workflow.returncode == 3, workflow.stderr
    assert "refusing to start" in workflow.stderr
    asyncio.run(_drop_all(qdrant_server))


async def _drop_all(server: QdrantServer) -> None:
    client = qdrant_client("write", server.settings())
    for collection in (await client.get_collections()).collections:
        await client.delete_collection(collection.name)
    await client.close()


# ------------------------------------------------------- the demo policies and entity lists


async def test_the_demo_policies_and_entities_index_end_to_end(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    ingestor = _ingestor(pg, qdrant)
    found = discover(POLICIES)
    assert next(iter(found)) == "shared"
    for scope, files in found.items():
        result = await ingestor.ingest(TENANT, scope, sources(files))
        assert not result.failed, result.failed
        assert result.collection == f"policies__{scope}__v1"
    shared = await _payloads(qdrant, "policies__shared")
    assert {p.document_type.value for p in shared} == {"agency_standard", "country_rules"}
    brp = [p for p in shared if p.clause == "2.2" and "BRP" in p.text]
    assert len(brp) == 1
    assert brp[0].country == ["GB"]

    entities = EntityIndexer(
        db=pg.db,
        collections=entity_collections(qdrant, CollectionTemplate(STAMP)),
        dense=HashDense(),
        sparse=HashSparse(),
    )
    builds = await entities.build_all(TENANT)
    assert [b.alias for b in builds] == ["entities__clients", "entities__institutions"]
    records, _ = await qdrant.scroll(
        "entities__institutions",
        scroll_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="entity_id", match=models.MatchValue(value="university-of-moratuwa")
                )
            ]
        ),
        limit=1,
        with_payload=True,
    )
    moratuwa = EntityPayload.model_validate(records[0].payload)
    assert "UoM" in moratuwa.names
    assert moratuwa.recognised is True
    clients, _ = await qdrant.scroll("entities__clients", limit=10, with_payload=True)
    names = {EntityPayload.model_validate(r.payload).entity_id: r.payload for r in clients}
    assert set(names) == {"lumio", "northbank", "orbit"}
    assert "Orbit" in names["orbit"]["names"]  # type: ignore[index]


@pytest.mark.integration
async def test_client_entities_follow_the_clients_table(
    pg: PgEnv, qdrant: AsyncQdrantClient
) -> None:
    """A client added or renamed in admin reaches `entities__clients` without anyone running
    `entities`: the worker's sync rebuilds only when the table and the collection differ."""
    entities = EntityIndexer(
        db=pg.db,
        collections=entity_collections(qdrant, CollectionTemplate(STAMP)),
        dense=HashDense(),
        sparse=HashSparse(),
    )
    first = await entities.sync_clients(TENANT)
    assert first is not None  # no collection yet, so the first sync builds one
    assert await entities.sync_clients(TENANT) is None  # in step: nothing to do

    with pg.admin.begin() as conn:
        conn.execute(text("UPDATE clients SET name = 'Orbit Telecom Group' WHERE id = 'orbit'"))
    rebuilt = await entities.sync_clients(TENANT)
    assert rebuilt is not None and rebuilt.version == first.version + 1
    clients, _ = await qdrant.scroll("entities__clients", limit=10, with_payload=True)
    orbit = next(
        EntityPayload.model_validate(r.payload)
        for r in clients
        if (r.payload or {}).get("entity_id") == "orbit"
    )
    assert orbit.canonical_name == "Orbit Telecom Group"
    assert await entities.sync_clients(TENANT) is None
