"""Shared test doubles for retrieval: deterministic encoders, a word-overlap reranker and a
small synthetic corpus written into a real Qdrant (the stack's image) the way SPEC-12 does."""

from __future__ import annotations

import hashlib
import math
import re
import time
import urllib.request
import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from lanyard_contracts.common import Country
from lanyard_contracts.knowledge import (
    EntityKind,
    EntityPayload,
    KnowledgeDocumentKind,
    PolicyChunkPayload,
)
from py_common.llm import EmbeddingsUnavailable
from py_common.vectors import QdrantSettings
from pydantic import SecretStr
from qdrant_client import AsyncQdrantClient, models

REPO_ROOT = Path(__file__).resolve().parents[3]
TENANT = "talentbridge"
WRITE_KEY = "test-search-write-key"
READ_KEY = "test-search-read-key"
DIMS = 64
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "the",
        "is",
        "are",
        "of",
        "to",
        "for",
        "in",
        "on",
        "and",
        "or",
        "by",
        "be",
        "as",
        "at",
        "it",
        "with",
        "from",
        "this",
        "that",
        "what",
        "which",
        "who",
        "does",
        "do",
        "must",
        "may",
        "can",
        "any",
        "every",
        "its",
        "their",
        "our",
    ]
)


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP]


def compose_image(name: str) -> str:
    compose = (REPO_ROOT / "deploy" / "compose" / "infra.yml").read_text(encoding="utf-8")
    match = re.search(rf"image:\s*(\S*{re.escape(name)}\S*)", compose)
    if match is None:
        raise RuntimeError(f"no {name} image in deploy/compose/infra.yml")
    return match.group(1)


@dataclass(frozen=True)
class QdrantServer:
    url: str

    def settings(self) -> QdrantSettings:
        return QdrantSettings(
            url=self.url, write_key=SecretStr(WRITE_KEY), read_key=SecretStr(READ_KEY)
        )


def run_qdrant() -> Iterator[QdrantServer]:
    from testcontainers.core.container import DockerContainer

    container = (
        DockerContainer(compose_image("qdrant/qdrant"))
        .with_env("QDRANT__SERVICE__API_KEY", WRITE_KEY)
        .with_env("QDRANT__SERVICE__READ_ONLY_API_KEY", READ_KEY)
        .with_env("QDRANT__TELEMETRY_DISABLED", "true")
        .with_exposed_ports(6333)
    )
    with container:
        deadline = time.monotonic() + 90
        while True:  # the port mapping appears a moment after the container starts
            try:
                port = container.get_exposed_port(6333)
                break
            except ConnectionError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        url = f"http://{container.get_container_host_ip()}:{port}"
        while True:
            try:
                with urllib.request.urlopen(f"{url}/readyz", timeout=2) as response:  # noqa: S310
                    if response.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError("Qdrant did not become ready")
            time.sleep(0.5)
        yield QdrantServer(url)


# ------------------------------------------------------------------------------- encoders


def _bucket(word: str, size: int) -> int:
    return int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % size


class HashDense:
    """Bag-of-words hashed into a small unit vector: similar wording, similar vectors."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def vector(self, text: str) -> list[float]:
        out = [0.0] * DIMS
        for word in words(text):
            out[_bucket(word, DIMS)] += 1.0
        norm = math.sqrt(sum(v * v for v in out)) or 1.0
        return [v / norm for v in out]

    async def aembed_query(self, text: str) -> list[float]:
        self.calls += 1
        if self.fail:
            raise EmbeddingsUnavailable("simulated embeddings outage")
        return self.vector(text)


class HashSparse:
    """Term counts on hashed indices; Qdrant's IDF modifier does the rest, like BM25."""

    @staticmethod
    def vector(text: str) -> models.SparseVector:
        counts = Counter(_bucket(w, 2**20) for w in words(text))
        return models.SparseVector(indices=list(counts), values=[float(v) for v in counts.values()])

    async def encode_query(self, text: str) -> models.SparseVector:
        return self.vector(text)


class OverlapReranker:
    """Relevance = share of the query's content words found in the document, in [0, 1]."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, int]] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        from lanyard_search_policy.reranker import RerankerUnavailable

        self.calls.append((query, len(documents)))
        if self.fail:
            raise RerankerUnavailable("simulated model-server outage")
        wanted = set(words(query))
        return [len(wanted & set(words(d))) / max(1, len(wanted)) for d in documents]


# --------------------------------------------------------------------------------- corpus


@dataclass(frozen=True)
class Clause:
    scope: str
    document: str
    clause: str
    text: str
    country: tuple[str, ...] = ("any",)
    contract_type: tuple[str, ...] = ("any",)
    effective: date = date(2026, 1, 1)
    valid_until: date | None = None
    active: bool = True
    payload_client: str | None = None  # a planted, mismatched payload (isolation tests)

    @property
    def document_key(self) -> str:
        return f"{self.scope}/{re.sub(r'[^a-z0-9]+', '-', self.document.lower()).strip('-')}"

    def point_id(self) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{self.document_key}:{self.clause}"))

    def payload(self, index: int) -> dict[str, Any]:
        return PolicyChunkPayload(
            tenant_id=TENANT,
            client=self.payload_client or self.scope,
            document_id=uuid.uuid5(uuid.NAMESPACE_URL, self.document_key),
            document_key=self.document_key,
            document=self.document,
            version="1.0",
            document_type=(
                KnowledgeDocumentKind.ONBOARDING_POLICY
                if self.scope != "shared"
                else KnowledgeDocumentKind.COUNTRY_RULES
            ),
            section_path=[f"{self.clause} {self.text.split('.')[0][:60]}"],
            clause=self.clause,
            page=1,
            effective_date=self.effective,
            valid_until=self.valid_until,
            country=list(self.country),
            contract_type=list(self.contract_type),
            active=self.active,
            chunk_index=index,
            header=f"{self.document}, section {self.clause}.",
            text=f"{self.clause} {self.text}",
        ).model_dump(mode="json")


UK = "UK right-to-work guidance summary"
AGENCY = "TalentBridge agency onboarding standard"
CORPUS: tuple[Clause, ...] = (
    Clause(
        "shared",
        UK,
        "2.2",
        "Biometric residence permits (BRPs) are no longer accepted as "
        "proof of the right to work. A candidate who sends a BRP must be asked for a share "
        "code instead.",
        country=("GB",),
    ),
    Clause(
        "shared",
        UK,
        "2.3",
        "Candidates with immigration status prove their right to work "
        "with a share code from the official online right-to-work service.",
        country=("GB",),
    ),
    Clause(
        "shared",
        UK,
        "3",
        "The employer performs the online check and records the result.",
        country=("GB",),
    ),
    Clause(
        "shared",
        AGENCY,
        "2.1",
        "A valid photo identity document: a passport, or a national "
        "identity card where the country rules accept one. An expired document is not "
        "accepted.",
    ),
    Clause(
        "shared",
        AGENCY,
        "2.3",
        "Bank details for payment: account holder, bank, branch and account number.",
    ),
    Clause(
        "shared",
        "Sri Lanka onboarding requirements summary",
        "1.1",
        "Two NIC formats are in use and both are accepted.",
        country=("LK",),
    ),
    Clause(
        "northbank",
        "Northbank Financial onboarding policy",
        "2.1",
        "Every candidate signs "
        "the Northbank background-check consent form before any screening starts.",
        country=("GB",),
    ),
    Clause(
        "northbank",
        "Northbank Financial onboarding policy",
        "2.4",
        "The UK right-to-work check is completed and recorded before the start date.",
        country=("GB",),
    ),
    Clause(
        "lumio",
        "Lumio onboarding policy",
        "1",
        "Lumio requires the TalentBridge agency standard only and adds no requirements of its own.",
        country=("LK",),
    ),
    Clause(
        "lumio",
        "Lumio onboarding policy",
        "2",
        "When every check passes, the placement is "
        "approved automatically and the candidate is marked ready.",
        country=("LK",),
    ),
    Clause(
        "orbit",
        "Orbit Telecom onboarding policy",
        "1.1",
        "A police clearance certificate issued within the last 6 months before the start date.",
        country=("LK",),
        contract_type=("contractor",),
    ),
    Clause(
        "orbit",
        "Orbit Telecom onboarding policy",
        "1.3",
        "A superseded rule about police clearance issued within 12 months.",
        country=("LK",),
        effective=date(2025, 1, 1),
        valid_until=date(2026, 1, 1),
    ),
    Clause(
        "orbit",
        "Orbit Telecom onboarding policy",
        "9",
        "A future rule about police clearance renewal every year.",
        country=("LK",),
        effective=date(2027, 1, 1),
    ),
)


async def build_collection(
    client: AsyncQdrantClient, alias: str, clauses: Sequence[Clause], *, version: int = 1
) -> str:
    dense = HashDense()
    name = f"{alias}__v{version}"
    await client.create_collection(
        collection_name=name,
        vectors_config={"dense": models.VectorParams(size=DIMS, distance=models.Distance.COSINE)},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )
    for field, schema in (
        ("client", models.PayloadSchemaType.KEYWORD),
        ("tenant_id", models.PayloadSchemaType.KEYWORD),
        ("active", models.PayloadSchemaType.BOOL),
        ("effective_date", models.PayloadSchemaType.DATETIME),
        ("valid_until", models.PayloadSchemaType.DATETIME),
        ("country", models.PayloadSchemaType.KEYWORD),
        ("contract_type", models.PayloadSchemaType.KEYWORD),
    ):
        await client.create_payload_index(name, field_name=field, field_schema=schema, wait=True)
    points = [
        models.PointStruct(
            id=clause.point_id(),
            vector={
                "dense": dense.vector(f"{clause.document} {clause.text}"),
                "bm25": HashSparse.vector(f"{clause.document} {clause.text}"),
            },
            payload=clause.payload(i),
        )
        for i, clause in enumerate(clauses)
    ]
    if points:
        await client.upsert(name, points=points, wait=True)
    await client.update_collection_aliases(
        change_aliases_operations=[
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(collection_name=name, alias_name=alias)
            )
        ]
    )
    return name


async def build_corpus(client: AsyncQdrantClient, extra: Sequence[Clause] = ()) -> None:
    clauses = [*CORPUS, *extra]
    for scope in sorted({c.scope for c in clauses}):
        await build_collection(
            client, f"policies__{scope}", [c for c in clauses if c.scope == scope]
        )


ENTITIES: tuple[EntityPayload, ...] = (
    EntityPayload(
        tenant_id=TENANT,
        kind=EntityKind.CLIENT,
        entity_id="northbank",
        canonical_name="Northbank Financial",
        names=["Northbank Financial", "Northbank"],
        country=Country.GB,
        text="Northbank Financial; Northbank",
    ),
    EntityPayload(
        tenant_id=TENANT,
        kind=EntityKind.CLIENT,
        entity_id="orbit",
        canonical_name="Orbit Telecom",
        names=["Orbit Telecom", "Orbit"],
        country=Country.LK,
        text="Orbit Telecom; Orbit",
    ),
    EntityPayload(
        tenant_id=TENANT,
        kind=EntityKind.CLIENT,
        entity_id="lumio",
        canonical_name="Lumio",
        names=["Lumio"],
        country=Country.LK,
        text="Lumio",
    ),
    EntityPayload(
        tenant_id=TENANT,
        kind=EntityKind.INSTITUTION,
        entity_id="university-of-moratuwa",
        canonical_name="University of Moratuwa",
        names=["University of Moratuwa", "UoM", "Moratuwa University"],
        country=Country.LK,
        recognised=True,
        text="University of Moratuwa; UoM; Moratuwa University",
    ),
    EntityPayload(
        tenant_id=TENANT,
        kind=EntityKind.INSTITUTION,
        entity_id="university-of-colombo",
        canonical_name="University of Colombo",
        names=["University of Colombo", "UoC", "Colombo University"],
        country=Country.LK,
        recognised=True,
        text="University of Colombo; UoC; Colombo University",
    ),
)


async def build_entities(client: AsyncQdrantClient) -> None:
    dense = HashDense()
    for kind, alias in (
        (EntityKind.CLIENT, "entities__clients"),
        (EntityKind.INSTITUTION, "entities__institutions"),
    ):
        name = f"{alias}__v1"
        await client.create_collection(
            collection_name=name,
            vectors_config={
                "dense": models.VectorParams(size=DIMS, distance=models.Distance.COSINE)
            },
            sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
        )
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{e.kind}:{e.entity_id}")),
                vector={"dense": dense.vector(e.text), "bm25": HashSparse.vector(e.text)},
                payload=e.model_dump(mode="json"),
            )
            for e in ENTITIES
            if e.kind is kind
        ]
        await client.upsert(name, points=points, wait=True)
        await client.update_collection_aliases(
            change_aliases_operations=[
                models.CreateAliasOperation(
                    create_alias=models.CreateAlias(collection_name=name, alias_name=alias)
                )
            ]
        )
