"""The workflow worker's embedding-stamp check at startup (SPEC-12 R12-3, architecture §13).

Retrieval (SPEC-13) embeds queries with the configured model. If any live collection was built
with a different model or size, every search would compare vectors from two spaces and return
confident nonsense, so the worker refuses to start. It reads Qdrant with the read-only key.

An unreachable Qdrant is not a mismatch: the worker starts, and retrieval degrades on its own
(BM25 only or "no rule found") until Qdrant is back.
"""

from __future__ import annotations

import logging

from py_common.llm import EmbeddingModelMismatch, load_models_config
from py_common.llm.embeddings import EmbeddingStamp
from py_common.vectors import QdrantSettings, qdrant_client, verify_embedding_stamps

log = logging.getLogger(__name__)


def configured_stamp() -> EmbeddingStamp:
    embeddings = load_models_config().embeddings
    return EmbeddingStamp(str(embeddings.provider), embeddings.model, embeddings.dimensions)


async def check_embedding_stamps(settings: QdrantSettings | None = None) -> None:
    """Raise `EmbeddingModelMismatch` on a mismatch; log and carry on if Qdrant is down."""
    stamp = configured_stamp()
    client = qdrant_client("read", settings)
    try:
        await verify_embedding_stamps(client, stamp)
    except EmbeddingModelMismatch:
        raise
    except Exception as error:
        log.warning(
            "could not check collection embedding stamps; Qdrant unreachable",
            extra={"error": type(error).__name__},
        )
    finally:
        await client.close()
