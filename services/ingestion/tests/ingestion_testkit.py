"""Helpers for the ingestion tests: deterministic encoders, a fast model config, policy builders."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import yaml
from py_common.db import Database
from py_common.llm import ModelsConfig, Provider, parse_models_config
from py_common.llm.embeddings import EmbeddingStamp
from py_common.llm.factory import HttpClients
from py_common.vectors import QdrantSettings
from pydantic import SecretStr
from qdrant_client import models
from sqlalchemy import URL, Engine

from data.samples.generator.common import WATERMARK

REPO_ROOT = Path(__file__).resolve().parents[3]
ADMIN = "lanyard_admin"
ADMIN_PASSWORD = "test-admin-password"  # noqa: S105 - throwaway test containers
INGESTION_PASSWORD = "test-ingestion-password"  # noqa: S105
WRITE_KEY = "test-qdrant-write"
READ_KEY = "test-qdrant-read"
TENANT = "talentbridge"
POLICIES = REPO_ROOT / "data" / "policies"
PROMPTS = REPO_ROOT / "prompts"
DIMS = 16
STAMP = EmbeddingStamp("openai", "text-embedding-3-large", DIMS)


def fast_config(**changes: Any) -> ModelsConfig:
    """The real models.yaml with no retry delays, plus dotted-path changes."""
    data: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8")
    )
    data = copy.deepcopy(data)
    for role in data["roles"].values():
        role["retry"] = {**role["retry"], "initial_delay_s": 0.0, "max_delay_s": 0.0}
    for path, value in changes.items():
        node = data
        *parents, leaf = path.split(".")
        for part in parents:
            node = node[part]
        node[leaf] = value
    return parse_models_config(data)


class HashDense:
    """A deterministic stand-in for `text-embedding-3-large`: a hashed bag of words."""

    def __init__(self, dims: int = DIMS) -> None:
        self.dims = dims
        self.calls: list[list[str]] = []

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            vector = [0.0] * self.dims
            for word in re.findall(r"\w+", text.lower()):
                digest = hashlib.sha256(word.encode()).digest()
                vector[digest[0] % self.dims] += 1.0
            norm = sum(v * v for v in vector) ** 0.5 or 1.0
            vectors.append([v / norm for v in vector])
        return vectors


class HashSparse:
    """A deterministic stand-in for FastEmbed BM25: term counts on hashed indices."""

    async def encode(self, texts: list[str]) -> list[models.SparseVector]:
        out = []
        for text in texts:
            counts: dict[int, float] = {}
            for word in re.findall(r"\w+", text.lower()):
                index = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
                counts[index] = counts.get(index, 0.0) + 1.0
            out.append(models.SparseVector(indices=list(counts), values=list(counts.values())))
        return out


def markdown_policy(
    title: str,
    *,
    version: str = "1.0",
    effective: str = "2026-01-01",
    document_type: str = "onboarding_policy",
    country: str = "GB",
    contract_types: str = "any",
    sections: list[tuple[str, str]] | None = None,
) -> bytes:
    """A small Markdown policy with the control block and numbered sections."""
    body = sections or [("1. Scope", "This policy applies to every placement.")]
    lines = [f"# {title}", "", WATERMARK, ""]
    for key, value in (
        ("Version", version),
        ("Effective date", effective),
        ("Document type", document_type),
        ("Country", country),
        ("Contract types", contract_types),
    ):
        lines.append(f"{key}: {value}  ")
    lines.append("")
    for heading, text in body:
        depth = heading.split()[0].rstrip(".").count(".") + 2
        lines += [f"{'#' * depth} {heading}", "", text, ""]
    return "\n".join(lines).encode()


def docx_policy(title: str, sections: list[tuple[str, str]]) -> bytes:
    import docx

    document = docx.Document()
    document.add_heading(title, level=0)
    document.add_paragraph("Version: 2.0")
    document.add_paragraph("Effective date: 2026-03-01")
    document.add_paragraph("Country: LK")
    for heading, text in sections:
        level = 2 if "." in heading.split()[0].rstrip(".") else 1
        document.add_heading(heading, level=level)
        document.add_paragraph(text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


@dataclass
class PgEnv:
    """One fresh database cloned from the migrated template, with the ingestion role's pool."""

    admin: Engine
    db: Database
    url: URL


@dataclass(frozen=True)
class QdrantServer:
    url: str

    def settings(self) -> QdrantSettings:
        return QdrantSettings(
            url=self.url, write_key=SecretStr(WRITE_KEY), read_key=SecretStr(READ_KEY)
        )


# ------------------------------------------------------------------- fake provider transports


@dataclass
class Recorder:
    """A mock HTTP server: records every request body and answers with `respond`."""

    respond: Callable[[httpx2.Request], httpx2.Response]
    requests: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.requests.append(request)
        return self.respond(request)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    def clients(self) -> HttpClients:
        transport = httpx2.MockTransport(self.handle)
        return HttpClients(
            sync=httpx2.Client(transport=transport), async_=httpx2.AsyncClient(transport=transport)
        )


def status(code: int) -> Callable[[httpx2.Request], httpx2.Response]:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(code, json={"error": {"message": f"simulated {code}"}})

    return respond


def anthropic_reply(
    text: str, *, cache_read: int = 0
) -> Callable[[httpx2.Request], httpx2.Response]:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "content": [{"type": "text", "text": text}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {
                    "input_tokens": 40,
                    "output_tokens": 12,
                    "cache_read_input_tokens": cache_read,
                    "cache_creation_input_tokens": 0,
                },
            },
        )

    return respond


def openai_reply(text: str, *, cached: int = 0) -> Callable[[httpx2.Request], httpx2.Response]:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-6-luna",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": text},
                    }
                ],
                "usage": {
                    "prompt_tokens": 1500,
                    "completion_tokens": 20,
                    "total_tokens": 1520,
                    "prompt_tokens_details": {"cached_tokens": cached},
                },
            },
        )

    return respond


def http(
    openai: Recorder | None = None, anthropic: Recorder | None = None
) -> dict[Provider, HttpClients]:
    clients: dict[Provider, HttpClients] = {}
    if openai is not None:
        clients[Provider.OPENAI] = openai.clients()
    if anthropic is not None:
        clients[Provider.ANTHROPIC] = anthropic.clients()
    return clients
