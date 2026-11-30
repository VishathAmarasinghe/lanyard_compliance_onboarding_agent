"""Model server settings (`MODEL_SERVER_*`), with safe defaults; every one is in `.env.example`."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MODEL = "BAAI/bge-reranker-v2-m3-int8"


class ModelServerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MODEL_SERVER_", extra="ignore")

    host: str = "127.0.0.1"
    """Containers bind 0.0.0.0; the `core` network is internal, so nothing outside reaches it."""

    port: int = Field(default=8080, ge=1, le=65535)

    model: str = DEFAULT_MODEL
    """The cross-encoder, by its FastEmbed name. Changing it needs a retrieval re-evaluation."""

    cache_dir: Path | None = None
    """Where the ONNX model files are (baked into the image; fetched once locally)."""

    threads: int | None = Field(default=None, ge=1, le=64)
    """ONNX Runtime intra-op threads; None lets ONNX Runtime choose."""

    max_batch_pairs: int = Field(default=32, ge=1, le=512)
    """Query-document pairs scored in one forward pass, across concurrent requests."""

    batch_wait_ms: float = Field(default=8.0, ge=0, le=1000)
    """How long the first request of a batch waits for others to join it."""

    max_documents: int = Field(default=100, ge=1, le=1000)
    """Documents one request may send; retrieval sends at most 20."""

    max_query_chars: int = Field(default=2000, ge=1, le=100_000)
    max_document_chars: int = Field(default=8000, ge=1, le=200_000)
    """Longer texts are refused, not cut: a silent cut would score text nobody can see."""

    score_cache_size: int = Field(default=20_000, ge=0, le=1_000_000)
    """Pair scores kept in memory (by digest); a repeated question about the same policy chunk
    costs nothing the second time. 0 turns the cache off."""

    max_queue: int = Field(default=256, ge=1, le=100_000)
    """Pairs waiting at once; beyond it the server answers 503 so callers back off."""

    @field_validator("cache_dir", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """`CACHE_DIR=` in an env file means "not set", not the current directory."""
        return None if isinstance(value, str) and not value.strip() else value
