"""What the knowledge process opens once and both chat agents share (SPEC-31, SPEC-35).

One model layer (so one shared rate limit and one set of HTTP clients), the case agent's policy
retrieval, and Qdrant's read key. `WORKFLOW_ROLE=knowledge` opens these and builds the knowledge
test agent and the case copilot over them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from lanyard_search_policy import PolicySearch, open_policy_search
from lanyard_search_policy.settings import SearchSettings
from py_common.llm import ModelLayer, open_model_layer
from py_common.vectors import qdrant_client
from qdrant_client import AsyncQdrantClient


@dataclass(frozen=True)
class ChatServices:
    layer: ModelLayer
    search: PolicySearch
    qdrant: AsyncQdrantClient


@asynccontextmanager
async def open_chat_services() -> AsyncIterator[ChatServices]:
    async with open_model_layer("WORKFLOW") as layer:
        qdrant = qdrant_client("read")
        try:
            async with open_policy_search(layer.embeddings(), settings=SearchSettings()) as search:
                yield ChatServices(layer=layer, search=search, qdrant=qdrant)
        finally:
            await qdrant.close()
