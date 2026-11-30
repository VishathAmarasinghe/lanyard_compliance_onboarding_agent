"""The collection template, versioned physical collections and the atomic alias swap (§12).

Every searchable name is an alias: `policies__<client>`, `policies__shared`, `entities__clients`,
`entities__institutions`. Each points to a physical collection `<alias>__v<n>`. A build writes a
complete new version, then moves the alias to it in one `update_collection_aliases` call, so a
search sees either the old collection or the new one, never a half-built one.

Each collection has a named dense vector (`dense`, OpenAI `text-embedding-3-large`, cosine) and
a named sparse vector (`bm25`, FastEmbed `Qdrant/bm25`) with the IDF modifier, so Qdrant applies
inverse document frequency over the collection at query time. Its metadata carries the
embedding stamp (R12-3) and which alias, scope and version it is.

Isolation (layer 1): a `ScopedCollections` is bound to one scope when a job starts, from the
job's own scope, and refuses any collection name that is not that scope's alias or one of its
versions. A job for Lumio cannot name Northbank's collection, whatever its input says.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from py_common.llm.embeddings import EmbeddingStamp
from py_common.vectors import ENTITY_ALIAS_PREFIX, POLICY_ALIAS_PREFIX
from qdrant_client import AsyncQdrantClient, models

log = logging.getLogger(__name__)

DENSE = "dense"
SPARSE = "bm25"
SCHEMA_VERSION = 1

SHARED_SCOPE = "shared"
CLIENTS_ENTITIES = f"{ENTITY_ALIAS_PREFIX}clients"
INSTITUTIONS_ENTITIES = f"{ENTITY_ALIAS_PREFIX}institutions"
ENTITY_ALIASES = (CLIENTS_ENTITIES, INSTITUTIONS_ENTITIES)

META_ALIAS = "lanyard_alias"
META_SCOPE = "lanyard_scope"
META_VERSION = "lanyard_version"
META_SCHEMA = "lanyard_schema"
META_KIND = "lanyard_kind"

_SCOPE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_VERSIONED = re.compile(r"^(?P<alias>[a-z][a-z0-9_-]*__[a-z][a-z0-9_-]*)__v(?P<version>[0-9]+)$")

# Payload indexes, created before any point is written (Qdrant's advice: an index added later
# needs the HNSW graph rebuilt before filters benefit).
POLICY_INDEXES: dict[str, models.PayloadSchemaType | models.KeywordIndexParams] = {
    "client": models.PayloadSchemaType.KEYWORD,
    "active": models.PayloadSchemaType.BOOL,
    "effective_date": models.PayloadSchemaType.DATETIME,
    "valid_until": models.PayloadSchemaType.DATETIME,
    "country": models.PayloadSchemaType.KEYWORD,
    "contract_type": models.PayloadSchemaType.KEYWORD,
    "document_type": models.PayloadSchemaType.KEYWORD,
    "document_key": models.PayloadSchemaType.KEYWORD,
    "document_id": models.PayloadSchemaType.KEYWORD,
    "clause": models.PayloadSchemaType.KEYWORD,
}
ENTITY_INDEXES: dict[str, models.PayloadSchemaType | models.KeywordIndexParams] = {
    "kind": models.PayloadSchemaType.KEYWORD,
    "entity_id": models.PayloadSchemaType.KEYWORD,
    "country": models.PayloadSchemaType.KEYWORD,
    "recognised": models.PayloadSchemaType.BOOL,
}


class CollectionScopeError(PermissionError):
    """A job tried to touch a collection outside its own scope."""


def check_scope(scope: str) -> str:
    """A slug with no `__`: the separator between alias parts and the version suffix, so a scope
    such as `lumio__v2` could otherwise name another alias's physical collection."""
    if not isinstance(scope, str) or not _SCOPE.match(scope) or "__" in scope:
        raise CollectionScopeError(f"invalid knowledge scope {scope!r}")
    return scope


def policy_alias(scope: str) -> str:
    """`policies__lumio`, or `policies__shared` for the agency standard and country rules."""
    return f"{POLICY_ALIAS_PREFIX}{check_scope(scope)}"


def versioned_name(alias: str, version: int) -> str:
    if version < 1:
        raise ValueError("collection versions start at 1")
    return f"{alias}__v{version}"


def parse_versioned(name: str) -> tuple[str, int] | None:
    """(`policies__lumio`, 3) for `policies__lumio__v3`; None for anything else."""
    match = _VERSIONED.match(name)
    return (match["alias"], int(match["version"])) if match else None


@dataclass(frozen=True)
class CollectionTemplate:
    """How every Lanyard collection is created: vectors, metadata and payload indexes."""

    stamp: EmbeddingStamp

    def metadata(self, *, alias: str, scope: str, version: int, kind: str) -> dict[str, Any]:
        return {
            **self.stamp.as_metadata(),
            META_ALIAS: alias,
            META_SCOPE: scope,
            META_VERSION: version,
            META_SCHEMA: SCHEMA_VERSION,
            META_KIND: kind,
        }

    async def create(
        self,
        client: AsyncQdrantClient,
        *,
        name: str,
        alias: str,
        scope: str,
        version: int,
        kind: str,
    ) -> None:
        """Create the physical collection with both vectors, its stamp and its indexes."""
        await client.create_collection(
            collection_name=name,
            vectors_config={
                DENSE: models.VectorParams(
                    size=self.stamp.dimensions, distance=models.Distance.COSINE
                )
            },
            sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
            metadata=self.metadata(alias=alias, scope=scope, version=version, kind=kind),
        )
        indexes = POLICY_INDEXES if kind == "policies" else ENTITY_INDEXES
        for field, schema in indexes.items():
            await client.create_payload_index(
                collection_name=name, field_name=field, field_schema=schema, wait=True
            )
        log.info("collection created", extra={"collection": name, "alias": alias})


class ScopedCollections:
    """Collection operations for one alias only (isolation layer 1, SPEC-12 acceptance 3)."""

    def __init__(self, client: AsyncQdrantClient, template: CollectionTemplate, alias: str) -> None:
        self.client = client
        self.template = template
        self.alias = alias

    @classmethod
    def for_policies(
        cls, client: AsyncQdrantClient, template: CollectionTemplate, scope: str
    ) -> ScopedCollections:
        return cls(client, template, policy_alias(scope))

    @property
    def scope(self) -> str:
        return self.alias.split("__", 1)[1]

    @property
    def kind(self) -> str:
        return self.alias.split("__", 1)[0]

    def own(self, name: str) -> str:
        """`name` if it is this alias or one of its versions; otherwise refuse."""
        if name == self.alias:
            return name
        parsed = parse_versioned(name)
        if parsed is None or parsed[0] != self.alias:
            raise CollectionScopeError(f"a job for {self.alias} may not touch collection {name!r}")
        return name

    async def versions(self) -> list[int]:
        """Every physical version of this alias that exists, oldest first."""
        response = await self.client.get_collections()
        found = []
        for description in response.collections:
            parsed = parse_versioned(description.name)
            if parsed is not None and parsed[0] == self.alias:
                found.append(parsed[1])
        return sorted(found)

    async def active(self) -> str | None:
        """The physical collection the alias points to now, if any."""
        response = await self.client.get_aliases()
        for alias in response.aliases:
            if alias.alias_name == self.alias:
                return self.own(alias.collection_name)
        return None

    async def create_next(self) -> tuple[str, int]:
        """Create the next version (one above the highest that ever existed)."""
        versions = await self.versions()
        version = (versions[-1] if versions else 0) + 1
        name = versioned_name(self.alias, version)
        await self.template.create(
            self.client,
            name=name,
            alias=self.alias,
            scope=self.scope,
            version=version,
            kind=self.kind,
        )
        return name, version

    async def upsert(self, name: str, points: list[models.PointStruct]) -> None:
        await self.client.upsert(collection_name=self.own(name), points=points, wait=True)

    async def count(self, name: str) -> int:
        result = await self.client.count(collection_name=self.own(name), exact=True)
        return int(result.count)

    async def payloads(self, tenant_id: str) -> dict[str, dict[str, Any]] | None:
        """Every point payload in the live collection for one tenant, by `entity_id`; None when
        the alias points nowhere yet. Used to tell whether an entity build is out of date."""
        live = await self.active()
        if live is None:
            return None
        found: dict[str, dict[str, Any]] = {}
        offset: Any = None
        flt = models.Filter(
            must=[models.FieldCondition(key="tenant_id", match=models.MatchValue(value=tenant_id))]
        )
        while True:
            points, offset = await self.client.scroll(
                live,
                scroll_filter=flt,
                limit=256,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for point in points:
                payload = dict(point.payload or {})
                found[str(payload.get("entity_id"))] = payload
            if offset is None:
                return found

    async def swap(self, new: str) -> str | None:
        """Point the alias at `new` in one atomic call. Returns the collection it left."""
        self.own(new)
        old = await self.active()
        operations: list[models.CreateAliasOperation | models.DeleteAliasOperation] = []
        if old is not None:
            operations.append(
                models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.alias))
            )
        operations.append(
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(collection_name=new, alias_name=self.alias)
            )
        )
        await self.client.update_collection_aliases(change_aliases_operations=operations)
        log.info("alias swapped", extra={"alias": self.alias, "from": old, "to": new})
        return old

    async def drop(self, name: str) -> None:
        """Delete a physical version. Never the one the alias points to."""
        self.own(name)
        if name == self.alias or name == await self.active():
            raise CollectionScopeError(f"refusing to drop the live collection {name}")
        await self.client.delete_collection(collection_name=name)

    async def prune(self, keep: int) -> list[str]:
        """Drop all but the newest `keep` retired versions (the live one is always kept)."""
        live = await self.active()
        retired = [
            versioned_name(self.alias, v)
            for v in await self.versions()
            if versioned_name(self.alias, v) != live
        ]
        doomed = retired[: max(0, len(retired) - keep)]
        for name in doomed:
            await self.drop(name)
        return doomed


def policy_collections(
    client: AsyncQdrantClient, template: CollectionTemplate
) -> Callable[[str], ScopedCollections]:
    """A factory a job calls with its own scope: `policies__<scope>` and nothing else."""

    def scoped(scope: str) -> ScopedCollections:
        return ScopedCollections.for_policies(client, template, scope)

    return scoped


def entity_collections(
    client: AsyncQdrantClient, template: CollectionTemplate
) -> Callable[[str], ScopedCollections]:
    """A factory for the two entity aliases only."""

    def scoped(alias: str) -> ScopedCollections:
        if alias not in ENTITY_ALIASES:
            raise CollectionScopeError(f"{alias!r} is not an entity collection")
        return ScopedCollections(client, template, alias)

    return scoped
