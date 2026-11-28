"""Fixtures for the resolver tests: a real Qdrant with the two entity collections.

Imported by the test module (not a conftest: one `conftest` per tools tree keeps mypy's module
names unique)."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from py_common.vectors import qdrant_client
from qdrant_client import AsyncQdrantClient

# The retrieval test kit holds the encoders, the Qdrant runner and the entity corpus.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "search_policy" / "tests"))
from search_testkit import QdrantServer, build_entities, run_qdrant

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


@pytest.fixture(scope="session")
def entity_server() -> Iterator[QdrantServer]:
    yield from run_qdrant()


@pytest.fixture
async def entities(entity_server: QdrantServer) -> AsyncIterator[AsyncQdrantClient]:
    writer = qdrant_client("write", entity_server.settings())
    await build_entities(writer)
    reader = qdrant_client("read", entity_server.settings())
    yield reader
    await reader.close()
    for collection in (await writer.get_collections()).collections:
        await writer.delete_collection(collection.name)
    await writer.close()
