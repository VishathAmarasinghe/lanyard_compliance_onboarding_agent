"""Qdrant access shared by the workers that touch the vector store (architecture section 12).

    client = qdrant_client("write")               # ingestion worker only (QDRANT_WRITE_KEY)
    client = qdrant_client("read")                # workflow worker (QDRANT_READ_KEY)
    await verify_embedding_stamps(client, stamp)  # refuse to start on an embedding mismatch

Every Lanyard collection stores the embedding model that made its vectors in the collection's
metadata (SPEC-12 R12-3, section 13). Vectors from different models cannot be compared, so a
worker whose configured model differs from any live collection's stamp must not start: it would
index or query in the wrong vector space and return nonsense with full confidence.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import AsyncQdrantClient

from py_common.llm.embeddings import EmbeddingStamp
from py_common.llm.errors import EmbeddingModelMismatch

log = logging.getLogger(__name__)

# Aliases every Lanyard collection lives behind. Physical collections are `<alias>__v<n>`.
POLICY_ALIAS_PREFIX = "policies__"
ENTITY_ALIAS_PREFIX = "entities__"
LANYARD_ALIAS_PREFIXES = (POLICY_ALIAS_PREFIX, ENTITY_ALIAS_PREFIX)


class QdrantSettings(BaseSettings):
    """Where Qdrant is, and the two keys: write (ingestion only) and read-only (everyone else)."""

    model_config = SettingsConfigDict(env_prefix="QDRANT_", extra="ignore")

    url: str = Field(default="http://127.0.0.1:6333", description="Qdrant REST endpoint")
    write_key: SecretStr = SecretStr("")
    read_key: SecretStr = SecretStr("")
    timeout_s: int = Field(default=30, ge=1, le=600)


def qdrant_client(
    access: Literal["read", "write"], settings: QdrantSettings | None = None
) -> AsyncQdrantClient:
    """A client with the key for one access level. Only the ingestion worker asks for "write"."""
    settings = settings or QdrantSettings()
    key = settings.write_key if access == "write" else settings.read_key
    secret = key.get_secret_value()
    with warnings.catch_warnings():
        # A key over plain http is expected on the internal `core` network (no route out); a
        # deployment that crosses a public network sets an https URL (SPEC-25).
        warnings.filterwarnings("ignore", message="Api key is used with an insecure connection")
        return AsyncQdrantClient(
            url=settings.url,
            api_key=secret or None,
            timeout=settings.timeout_s,
            https=settings.url.startswith("https://"),
        )


async def collection_metadata(client: AsyncQdrantClient, name: str) -> Mapping[str, Any]:
    """The custom metadata of a collection (or of the collection an alias points to)."""
    info = await client.get_collection(name)
    return dict(info.config.metadata or {})


async def lanyard_aliases(client: AsyncQdrantClient) -> dict[str, str]:
    """Every Lanyard alias and the physical collection it points to."""
    response = await client.get_aliases()
    return {
        alias.alias_name: alias.collection_name
        for alias in response.aliases
        if alias.alias_name.startswith(LANYARD_ALIAS_PREFIXES)
    }


async def verify_embedding_stamps(
    client: AsyncQdrantClient,
    stamp: EmbeddingStamp,
    *,
    aliases: Iterable[str] | None = None,
) -> list[str]:
    """Raise `EmbeddingModelMismatch` unless every live collection was embedded with `stamp`.

    Checks the given aliases, or every Lanyard alias when none are given. Returns the aliases
    checked. No collections yet (a fresh stack) is not a mismatch: there is nothing to compare.
    """
    live = await lanyard_aliases(client)
    names = sorted(live) if aliases is None else [a for a in aliases if a in live]
    for alias in names:
        stored = EmbeddingStamp.from_metadata(await collection_metadata(client, alias))
        if stored != stamp:
            raise EmbeddingModelMismatch(
                f"collection {live[alias]} (alias {alias}) was embedded with {stored.model} "
                f"({stored.dimensions} dims, {stored.provider}); this worker is configured for "
                f"{stamp.model} ({stamp.dimensions} dims, {stamp.provider}). Re-index into a new "
                "collection and swap the alias before changing the embedding model "
                "(architecture section 13)."
            )
    log.info("embedding stamp verified", extra={"collections": len(names), "model": stamp.model})
    return names
