"""`entities__clients` and `entities__institutions` (architecture section 12, SPEC-12 commit 6).

`resolve_client` and `resolve_institution` (SPEC-13) search these with the same hybrid query as
policies: an email that says "Northbank" or a degree from "UoM" finds the right entity even when
the wording differs. Each entity is one point whose text is every name it goes by. A build writes
a new versioned collection and swaps the alias, like a policy build.

Clients come from the `clients` table plus simple variants: the slug and the name without a
trailing company word ("Orbit Telecom" -> "Orbit"), built by `py_common.entities`, the same
functions the resolver's live client directory uses. Institutions come from
`data/reference/universities.yaml`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from lanyard_contracts.knowledge import EntityKind, EntityPayload, UniversityList
from py_common.db import Database
from py_common.entities import client_entities, client_names
from qdrant_client import models
from sqlalchemy import text

from lanyard_ingestion import registry
from lanyard_ingestion.collections import (
    CLIENTS_ENTITIES,
    DENSE,
    INSTITUTIONS_ENTITIES,
    SPARSE,
    ScopedCollections,
)
from lanyard_ingestion.reference import load_universities, university_names
from lanyard_ingestion.vectors import DenseEncoder, SparseEncoder, encode

log = logging.getLogger(__name__)

__all__ = ["EntityIndexer", "client_entities", "client_names", "institution_entities"]

ENTITY_NAMESPACE = uuid.UUID("9a3c5e7f-1b2d-4f6a-8c0e-2d4f6a8c0e1b")


def institution_entities(tenant_id: str, universities: UniversityList) -> list[EntityPayload]:
    entities = []
    for university in universities.universities:
        names = university_names(university)
        entities.append(
            EntityPayload(
                tenant_id=tenant_id,
                kind=EntityKind.INSTITUTION,
                entity_id=university.id,
                canonical_name=university.name,
                names=names,
                country=university.country,
                recognised=university.recognised,
                text="; ".join(names),
            )
        )
    return entities


@dataclass(frozen=True)
class EntityBuild:
    alias: str
    collection: str
    version: int
    points: int
    previous: str | None


class EntityIndexer:
    """Builds both entity collections for one tenant."""

    def __init__(
        self,
        *,
        db: Database,
        collections: Callable[[str], ScopedCollections],
        dense: DenseEncoder,
        sparse: SparseEncoder,
        retired_versions_kept: int = 2,
    ) -> None:
        self._db = db
        self._collections = collections
        self._dense = dense
        self._sparse = sparse
        self._keep = retired_versions_kept

    async def _client_rows(self, tenant_id: str) -> list[tuple[str, str, str]]:
        async with self._db.transaction(tenant_id) as connection:
            result = await connection.execute(
                text("SELECT id, name, country FROM clients ORDER BY id")
            )
            return [(str(r[0]), str(r[1]), str(r[2])) for r in result.all()]

    async def sync_clients(self, tenant_id: str) -> EntityBuild | None:
        """Rebuild `entities__clients` when the `clients` table no longer matches it.

        A client added or renamed in admin must be findable by name without anyone running a
        command, so the worker calls this on start and then on a timer. It compares the payloads
        the table would produce with the points the live collection holds and rebuilds only when
        they differ; a missing collection counts as different.
        """
        wanted = {
            e.entity_id: e.model_dump(mode="json")
            for e in client_entities(tenant_id, await self._client_rows(tenant_id))
        }
        held = await self._collections(CLIENTS_ENTITIES).payloads(tenant_id)
        if held is not None and held == wanted:
            return None
        log.info(
            "client entities out of date; rebuilding",
            extra={"clients": len(wanted), "indexed": None if held is None else len(held)},
        )
        return await self.build(tenant_id, CLIENTS_ENTITIES, list(map(_payload, wanted.values())))

    async def build_all(
        self, tenant_id: str, universities: UniversityList | None = None
    ) -> list[EntityBuild]:
        rows = await self._client_rows(tenant_id)
        return [
            await self.build(tenant_id, CLIENTS_ENTITIES, client_entities(tenant_id, rows)),
            await self.build(
                tenant_id,
                INSTITUTIONS_ENTITIES,
                institution_entities(tenant_id, universities or load_universities()),
            ),
        ]

    async def build(self, tenant_id: str, alias: str, entities: list[EntityPayload]) -> EntityBuild:
        scoped = self._collections(alias)
        stamp = scoped.template.stamp
        async with self._db.transaction(tenant_id) as connection:
            await registry.lock_scope(connection, tenant_id, alias)
            name, version = await scoped.create_next()
            index_id = await registry.record_index_version(
                connection,
                tenant_id=tenant_id,
                scope=scoped.scope,
                alias=alias,
                collection=name,
                stamp=stamp,
            )
            vectors = await encode([e.text for e in entities], self._dense, self._sparse)
            points = [
                models.PointStruct(
                    id=str(uuid.uuid5(ENTITY_NAMESPACE, f"{e.kind}:{e.entity_id}")),
                    vector={DENSE: v.dense, SPARSE: v.sparse},
                    payload=e.model_dump(mode="json"),
                )
                for e, v in zip(entities, vectors, strict=True)
            ]
            if points:
                await scoped.upsert(name, points)
            stored = await scoped.count(name)
            if stored != len(points):
                raise RuntimeError(f"{name}: wrote {len(points)} points, collection holds {stored}")
            await registry.activate_index_version(
                connection, alias=alias, index_version_id=index_id
            )
            previous = await scoped.swap(name)
        try:
            await scoped.prune(self._keep)
        except Exception:
            log.warning("could not prune old entity collections", exc_info=True)
        log.info("entity collection built", extra={"alias": alias, "points": len(points)})
        return EntityBuild(alias, name, version, len(points), previous)


def _payload(data: dict[str, object]) -> EntityPayload:
    return EntityPayload.model_validate(data)
