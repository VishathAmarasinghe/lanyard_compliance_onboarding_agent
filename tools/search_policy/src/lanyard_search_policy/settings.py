"""Retrieval settings (`SEARCH_*`, `MODEL_SERVER_URL`), with safe defaults; all in `.env.example`.

The numbers follow architecture section 12: dense top 30 and BM25 top 30, fused with RRF to 20,
reranked to 5, then the threshold. They are tuned from the retrieval benchmark (eval/retrieval)
and the full evaluation (SPEC-23), never by feel.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class SearchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SEARCH_", extra="ignore")

    dense_limit: int = Field(default=30, ge=1, le=200)
    """Dense (embedding) candidates per collection."""

    sparse_limit: int = Field(default=30, ge=1, le=200)
    """BM25 candidates per collection."""

    fused_limit: int = Field(default=20, ge=1, le=100)
    """Candidates kept after RRF fusion, across both collections, and sent to the reranker."""

    top_k: int = Field(default=5, ge=1, le=20)
    """Chunks returned after reranking."""

    rerank_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    """A chunk whose rerank relevance (0 to 1) is below this is not a rule for the question.
    When nothing clears it, the search answers "no rule found"."""

    rrf_k: int = Field(default=60, ge=1, le=1000)
    """The RRF constant: a document's fused score is the sum of 1 / (k + rank) over the lists."""

    model_server_url: str = Field(
        default="http://127.0.0.1:8080",
        validation_alias=AliasChoices("SEARCH_MODEL_SERVER_URL", "MODEL_SERVER_URL"),
    )
    """The reranker (services/model-server). Containers use http://model-server:8080."""

    rerank_timeout_s: float = Field(default=20.0, gt=0, le=300)

    rerank_enabled: bool = True
    """Rescore the fused candidates with the cross-encoder. Off (`SEARCH_RERANK_ENABLED=false`)
    keeps the fused order for every caller: no threshold, so no "no rule found", and the search
    is not degraded. For a host whose CPU reranks slower than `rerank_timeout_s`."""

    fastembed_cache_dir: Path | None = None
    """FastEmbed BM25 files (baked into the image; fetched once locally)."""

    @field_validator("fastembed_cache_dir", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        """`FASTEMBED_CACHE_DIR=` in an env file means "not set", not the current directory."""
        return None if isinstance(value, str) and not value.strip() else value
