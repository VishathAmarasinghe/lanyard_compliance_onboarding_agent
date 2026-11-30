"""`resolve_client` and `resolve_institution` (SPEC-13 commit 4, architecture section 12).

A name from an email or a document is matched to a known entity in three steps, stopping at
the first that is confident:

1. **Exact**: the normalised name equals one of the entity's names.
2. **Fuzzy**: RapidFuzz token-set similarity over every name, accepted only above a high score
   and clearly ahead of the next entity ("Northbank Finance" -> Northbank Financial).
3. **Hybrid search** over `entities__clients` or `entities__institutions` (dense and BM25,
   fused with RRF), accepted only when both searches put the same entity first.

Anything else is `ambiguous` (with the candidates) or `not_found`: the resolver never guesses
between two entities. It reads the entity collections with the read-only key; entities are
tenant-wide names, never a client's policies or cases.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from lanyard_contracts.knowledge import EntityKind, EntityPayload
from lanyard_search_policy.encoders import DenseQueryEncoder, SparseQueryEncoder
from lanyard_search_policy.fusion import rrf
from py_common.entities import client_entities
from py_common.llm import EmbeddingsUnavailable
from py_common.vectors import ENTITY_ALIAS_PREFIX
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import AsyncQdrantClient, models
from rapidfuzz import fuzz

from lanyard_resolvers.names import normalise_name

log = logging.getLogger(__name__)

ALIASES = {
    EntityKind.CLIENT: f"{ENTITY_ALIAS_PREFIX}clients",
    EntityKind.INSTITUTION: f"{ENTITY_ALIAS_PREFIX}institutions",
}


class ResolverSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RESOLVER_", extra="ignore")

    fuzzy_min_score: float = Field(default=90.0, ge=50, le=100)
    """RapidFuzz token-set score (0-100) a fuzzy match needs."""

    fuzzy_margin: float = Field(default=5.0, ge=0, le=50)
    """How far ahead of the next entity a fuzzy match must be."""

    search_limit: int = Field(default=5, ge=1, le=50)
    cache_ttl_s: float = Field(default=300.0, ge=0, le=86_400)
    """Entity lists change only when the collections are rebuilt."""


class ResolutionStatus(StrEnum):
    MATCHED = "matched"
    AMBIGUOUS = "ambiguous"
    NOT_FOUND = "not_found"


class MatchMethod(StrEnum):
    EXACT = "exact"
    FUZZY = "fuzzy"
    SEARCH = "search"


@dataclass(frozen=True)
class EntityCandidate:
    entity_id: str
    canonical_name: str
    score: float


@dataclass(frozen=True)
class Resolution:
    kind: EntityKind
    query: str
    status: ResolutionStatus
    entity: EntityPayload | None = None
    method: MatchMethod | None = None
    matched_name: str | None = None
    score: float | None = None
    candidates: tuple[EntityCandidate, ...] = field(default_factory=tuple)
    degraded: bool = False

    @property
    def entity_id(self) -> str | None:
        return self.entity.entity_id if self.entity else None


class ClientDirectory(Protocol):
    """The tenant's clients as they are now: (id, name, country) rows from the `clients` table."""

    async def clients(self, tenant_id: str) -> list[tuple[str, str, str]]: ...


class EntityResolver:
    """Resolves names for one process; entity lists are cached per tenant and kind.

    With a `ClientDirectory`, the client list comes from the database on every call, so a client
    added in admin a minute ago resolves by exact and fuzzy name at once, and a deleted one never
    does. The hybrid search step still reads `entities__clients`, which the ingestion worker keeps
    in step with the table.
    """

    def __init__(
        self,
        qdrant: AsyncQdrantClient,
        *,
        dense: DenseQueryEncoder | None,
        sparse: SparseQueryEncoder,
        settings: ResolverSettings | None = None,
        clients: ClientDirectory | None = None,
    ) -> None:
        self._qdrant = qdrant
        self._dense = dense
        self._sparse = sparse
        self._clients = clients
        self.settings = settings or ResolverSettings()
        self._cache: dict[tuple[str, EntityKind], tuple[float, dict[str, EntityPayload]]] = {}

    async def resolve_client(self, tenant_id: str, name: str) -> Resolution:
        return await self.resolve(tenant_id, EntityKind.CLIENT, name)

    async def resolve_institution(self, tenant_id: str, name: str) -> Resolution:
        return await self.resolve(tenant_id, EntityKind.INSTITUTION, name)

    async def resolve(self, tenant_id: str, kind: EntityKind, name: str) -> Resolution:
        query = " ".join(name.split())[:200]
        key = normalise_name(query)
        if not key:
            return Resolution(kind, query, ResolutionStatus.NOT_FOUND)
        entities = await self._entities(tenant_id, kind)
        if not entities:
            return Resolution(kind, query, ResolutionStatus.NOT_FOUND)

        exact = [
            (entity, alias)
            for entity in entities.values()
            for alias in entity.names
            if normalise_name(alias) == key
        ]
        if exact:
            entity, alias = exact[0]
            return Resolution(
                kind, query, ResolutionStatus.MATCHED, entity, MatchMethod.EXACT, alias, 1.0
            )

        ranked = self._fuzzy(key, entities)
        if ranked and ranked[0][2] >= self.settings.fuzzy_min_score:
            return fuzzy_resolution(kind, query, ranked, entities, self.settings)

        return await self._search(tenant_id, kind, query, entities)

    # ----------------------------------------------------------------------------- steps

    def _fuzzy(self, key: str, entities: dict[str, EntityPayload]) -> list[tuple[str, str, float]]:
        best: dict[str, tuple[str, float]] = {}
        for entity in entities.values():
            for alias in entity.names:
                score = float(fuzz.token_set_ratio(key, normalise_name(alias)))
                if score > best.get(entity.entity_id, ("", -1.0))[1]:
                    best[entity.entity_id] = (alias, score)
        ranked = sorted(
            ((eid, alias, score) for eid, (alias, score) in best.items()),
            key=lambda item: -item[2],
        )
        return ranked

    async def _search(
        self,
        tenant_id: str,
        kind: EntityKind,
        query: str,
        entities: dict[str, EntityPayload],
    ) -> Resolution:
        flt = models.Filter(
            must=[
                models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant_id)),
                models.FieldCondition(key="kind", match=models.MatchValue(value=kind.value)),
            ]
        )
        names: list[str] = []
        requests: list[models.QueryRequest] = []
        degraded = False
        if self._dense is not None:
            try:
                vector = await self._dense.aembed_query(query)
            except EmbeddingsUnavailable:
                degraded = True
            else:
                names.append("dense")
                requests.append(
                    models.QueryRequest(
                        query=vector,
                        using="dense",
                        filter=flt,
                        limit=self.settings.search_limit,
                        with_payload=True,
                    )
                )
        names.append("bm25")
        requests.append(
            models.QueryRequest(
                query=await self._sparse.encode_query(query),
                using="bm25",
                filter=flt,
                limit=self.settings.search_limit,
                with_payload=True,
            )
        )
        responses = await self._qdrant.query_batch_points(ALIASES[kind], requests=requests)
        lists: dict[str, list[str]] = {}
        for name, response in zip(names, responses, strict=True):
            lists[name] = [
                str((p.payload or {}).get("entity_id"))
                for p in response.points
                if (p.payload or {}).get("entity_id") in entities
            ]
        fused = rrf(lists, limit=self.settings.search_limit)
        candidates = tuple(
            EntityCandidate(f.key, entities[f.key].canonical_name, round(f.score, 6)) for f in fused
        )
        if not fused:
            return Resolution(kind, query, ResolutionStatus.NOT_FOUND, degraded=degraded)
        top = fused[0]
        agreed = all(ranked and ranked[0] == top.key for ranked in lists.values())
        # One list alone (embeddings down) is never enough to call it a match.
        if agreed and len(lists) > 1:
            return Resolution(
                kind,
                query,
                ResolutionStatus.MATCHED,
                entities[top.key],
                MatchMethod.SEARCH,
                entities[top.key].canonical_name,
                round(top.score, 6),
                candidates,
                degraded,
            )
        return Resolution(
            kind, query, ResolutionStatus.AMBIGUOUS, candidates=candidates, degraded=degraded
        )

    async def _entities(self, tenant_id: str, kind: EntityKind) -> dict[str, EntityPayload]:
        if kind is EntityKind.CLIENT and self._clients is not None:
            rows = await self._clients.clients(tenant_id)
            return {e.entity_id: e for e in client_entities(tenant_id, rows)}
        cache_key = (tenant_id, kind)
        cached = self._cache.get(cache_key)
        now = time.monotonic()
        if cached is not None and now - cached[0] < self.settings.cache_ttl_s:
            return cached[1]
        found: dict[str, EntityPayload] = {}
        offset: Any = None
        flt = models.Filter(
            must=[
                models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant_id)),
                models.FieldCondition(key="kind", match=models.MatchValue(value=kind.value)),
            ]
        )
        while True:
            points, offset = await self._qdrant.scroll(
                ALIASES[kind],
                scroll_filter=flt,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for point in points:
                try:
                    entity = EntityPayload.model_validate(point.payload or {})
                except ValidationError:
                    log.error(
                        "entity point with an invalid payload skipped",
                        extra={"security_event": "invalid_entity_payload", "kind": kind.value},
                    )
                    continue
                if entity.tenant_id == tenant_id and entity.kind is kind:
                    found[entity.entity_id] = entity
            if offset is None:
                break
        self._cache[cache_key] = (now, found)
        return found


def fuzzy_resolution(
    kind: EntityKind,
    query: str,
    ranked: Sequence[tuple[str, str, float]],
    entities: dict[str, EntityPayload],
    settings: ResolverSettings,
) -> Resolution:
    """For a best score above the fuzzy minimum: matched when it is clearly ahead of the next
    entity, ambiguous when another entity is close behind."""
    best_id, best_alias, best = ranked[0]
    runner_up = ranked[1][2] if len(ranked) > 1 else 0.0
    candidates = tuple(
        EntityCandidate(eid, entities[eid].canonical_name, round(score / 100, 4))
        for eid, _, score in ranked[:5]
    )
    if best - runner_up >= settings.fuzzy_margin:
        return Resolution(
            kind,
            query,
            ResolutionStatus.MATCHED,
            entities[best_id],
            MatchMethod.FUZZY,
            best_alias,
            round(best / 100, 4),
            candidates,
        )
    return Resolution(kind, query, ResolutionStatus.AMBIGUOUS, candidates=candidates)
