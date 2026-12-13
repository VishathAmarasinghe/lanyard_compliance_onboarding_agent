"""Wires the ingestion worker together: database, Qdrant (write key), model layer, encoders.

Before anything is indexed, the configured embedding model is checked against every live
collection's stamp (R12-3); a mismatch stops the process with a clear error.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from py_common.db import Database
from py_common.llm import ModelLayer, open_model_layer
from py_common.settings import postgres_url
from py_common.vectors import qdrant_client, verify_embedding_stamps
from qdrant_client import AsyncQdrantClient

from lanyard_ingestion.collections import (
    CollectionTemplate,
    entity_collections,
    policy_collections,
)
from lanyard_ingestion.context import ChunkHeaderWriter
from lanyard_ingestion.entities import EntityIndexer
from lanyard_ingestion.parse import DoclingParser
from lanyard_ingestion.pipeline import PolicyIngestor
from lanyard_ingestion.settings import IngestionSettings
from lanyard_ingestion.vectors import Bm25Encoder

log = logging.getLogger(__name__)


@dataclass
class Runtime:
    settings: IngestionSettings
    db: Database
    qdrant: AsyncQdrantClient
    layer: ModelLayer
    parser: DoclingParser
    ingestor: PolicyIngestor
    entities: EntityIndexer


@asynccontextmanager
async def open_runtime(settings: IngestionSettings | None = None) -> AsyncIterator[Runtime]:
    settings = settings or IngestionSettings()
    db = Database(postgres_url("INGESTION"), pool_size=4)
    qdrant = qdrant_client("write")
    try:
        async with open_model_layer("INGESTION") as layer:
            dense = layer.embeddings()
            await verify_embedding_stamps(qdrant, dense.stamp)
            template = CollectionTemplate(dense.stamp)
            sparse = Bm25Encoder(cache_dir=settings.fastembed_cache_dir)
            parser = DoclingParser(
                artifacts_path=settings.docling_artifacts_path,
                table_mode=settings.docling_table_mode,
            )
            ingestor = PolicyIngestor(
                db=db,
                collections=policy_collections(qdrant, template),
                parser=parser,
                headers=ChunkHeaderWriter(
                    layer,
                    prompts_dir=settings.prompts_dir,
                    concurrency=settings.header_concurrency,
                    max_document_tokens=settings.max_document_tokens,
                    window_tokens=settings.header_window_tokens,
                    max_wait_s=settings.header_max_wait_s,
                ),
                dense=dense,
                sparse=sparse,
                settings=settings,
            )
            entities = EntityIndexer(
                db=db,
                collections=entity_collections(qdrant, template),
                dense=dense,
                sparse=sparse,
                retired_versions_kept=settings.retired_versions_kept,
            )
            yield Runtime(settings, db, qdrant, layer, parser, ingestor, entities)
    finally:
        await qdrant.close()
        await db.dispose()
