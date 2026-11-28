"""Fixtures for the retrieval tests: a real Qdrant server (the stack's image) with a write key
for building the test corpus and a read-only key for searching, as in production."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest
from py_common.vectors import qdrant_client
from qdrant_client import AsyncQdrantClient
from search_testkit import QdrantServer, run_qdrant

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


@pytest.fixture(scope="session")
def qdrant_server() -> Iterator[QdrantServer]:
    yield from run_qdrant()


@pytest.fixture
async def writer(qdrant_server: QdrantServer) -> AsyncIterator[AsyncQdrantClient]:
    """A write-key client on an empty server (every collection is deleted after the test)."""
    client = qdrant_client("write", qdrant_server.settings())
    yield client
    for collection in (await client.get_collections()).collections:
        await client.delete_collection(collection.name)
    await client.close()


@pytest.fixture
async def reader(qdrant_server: QdrantServer) -> AsyncIterator[AsyncQdrantClient]:
    client = qdrant_client("read", qdrant_server.settings())
    yield client
    await client.close()
