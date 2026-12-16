"""Ingestion worker settings (`INGESTION_*`), with safe defaults. Every one is in `.env.example`."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_prompts_dir() -> Path:
    """`prompts/` at the repository root, found by walking up from this file."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "prompts" / "rag"
        if candidate.is_dir():
            return parent / "prompts"
    return Path("prompts")


class IngestionSettings(BaseSettings):
    """How documents are split, headed and indexed."""

    model_config = SettingsConfigDict(env_prefix="INGESTION_", extra="ignore")

    max_chunk_tokens: int = Field(default=450, ge=64, le=4000)
    """Token cap per chunk. A section over it is split at paragraph, then sentence, boundaries."""

    min_chunk_tokens: int = Field(default=12, ge=0, le=500)
    """A section body shorter than this (a bare heading) is folded into the next chunk."""

    header_concurrency: int = Field(default=4, ge=1, le=32)
    """Chunk-header model calls in flight for one document (they share its cached prefix)."""

    max_document_tokens: int = Field(default=60_000, ge=1000, le=400_000)
    """Longest document the header step sends whole; longer ones fail instead of truncating."""

    header_window_tokens: int = Field(default=8_000, ge=0, le=400_000)
    """A document longer than this gets its chunk headers from its outline and the part around
    each chunk, not the whole document with every chunk (0 always sends the whole document)."""

    header_max_wait_s: float = Field(default=900.0, ge=0, le=3_600)
    """How long a chunk-header call waits for room in the shared rate limit before failing."""

    upsert_batch_size: int = Field(default=64, ge=1, le=1024)
    """Points per Qdrant upsert."""

    prefetch: int = Field(default=1, ge=1, le=16)
    """Ingestion jobs in flight per worker; each holds a whole document in memory."""

    max_file_bytes: int = Field(default=25 * 1024 * 1024, ge=1)

    retired_versions_kept: int = Field(default=2, ge=0, le=20)
    """Retired physical collections kept per alias after a swap, for rollback."""

    entity_sync_interval_s: float = Field(default=60.0, ge=0, le=86_400)
    """How often the worker checks `entities__clients` against the `clients` table and rebuilds
    it when a client was added or renamed (0 turns the check off)."""

    fastembed_cache_dir: Path | None = Field(
        default=None,
        description="FastEmbed BM25 files (baked into the image; fetched once locally).",
    )
    docling_artifacts_path: Path | None = Field(
        default=None,
        description="Docling layout and table models (baked into the image).",
    )
    docling_table_mode: Literal["fast", "accurate"] = "fast"
    """Docling's table-structure model: fast reads a page with tables about a third faster on
    the shared CPU and found the same tables in the dry-run policies; accurate is the fallback."""

    prompts_dir: Path = Field(
        default_factory=default_prompts_dir,
        validation_alias=AliasChoices("PROMPTS_DIR"),
        description="The prompt sources and the bundled copy (PROMPTS_SOURCE picks the source).",
    )
