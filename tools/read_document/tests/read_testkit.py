"""Test helpers for the reader: a model layer driven by the scripted fake, and raw-field builders.

Real model calls happen only in `make eval` (rule 5). Here the reader role's primary snapshot is
a `ScriptedFakeChatModel` whose every step is a `Responder`: it looks at the system prompt to see
what the reader asked for (a page classification, or a document type's reading) and answers
from a per-type queue, so the order in which documents are read does not matter.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from langchain_core.messages import AIMessage, BaseMessage
from lanyard_contracts.common import DocumentType
from lanyard_read_document import DocumentReader, ReadContext, ReaderSettings
from lanyard_read_document.schemas import field_kinds
from py_common.llm import ModelLayer, parse_models_config
from py_common.llm.fake import ScriptedFakeChatModel, answer

REPO = Path(__file__).resolve().parents[3]
READER_PRIMARY, READER_FALLBACK = "gpt-6.1-terra", "claude-sonnet-5-5"
TODAY = date(2026, 11, 27)
CONTEXT_LK = ReadContext(today=TODAY, country="LK")
CONTEXT_GB = ReadContext(today=TODAY, country="GB")
FILE_ID = UUID("0b6f2c1e-8a8e-4f4e-9b8a-1f2d3c4b5a69")

Answer = dict[str, Any] | str | BaseException


def fast_config() -> Any:
    data = yaml.safe_load((REPO / "config" / "models.yaml").read_text(encoding="utf-8"))
    data = copy.deepcopy(data)
    for role in data["roles"].values():
        role["retry"] = {**role["retry"], "initial_delay_s": 0.0, "max_delay_s": 0.0}
    return parse_models_config(data)


def found(
    value: str,
    quote: str | None = None,
    *,
    page: int | None = 1,
    confidence: float = 0.95,
    handwritten: bool = False,
) -> dict[str, Any]:
    return {
        "status": "found",
        "value": value,
        "quote": value if quote is None else quote,
        "page": page,
        "confidence": confidence,
        "handwritten": handwritten,
    }


def missing() -> dict[str, Any]:
    return {"status": "not_found", "value": None, "quote": None, "page": None, "confidence": 0.0}


def unreadable(confidence: float = 0.1) -> dict[str, Any]:
    return {
        "status": "unreadable",
        "value": None,
        "quote": None,
        "page": 1,
        "confidence": confidence,
    }


def reading(
    document_type: DocumentType, *, summary: str | None = None, **fields: dict[str, Any]
) -> dict[str, Any]:
    """A full reading for a type; fields not given are `not_found`."""
    out: dict[str, Any] = {"summary": summary}
    for name in field_kinds(document_type):
        out[name] = fields.get(name, missing())
    unknown = set(fields) - set(field_kinds(document_type))
    if unknown:
        raise KeyError(f"{document_type.value} has no fields {sorted(unknown)}")
    return out


def classification(
    document_type: str,
    confidence: float = 0.93,
    *,
    script: str = "latin",
    handwritten: bool = False,
) -> dict[str, Any]:
    return {
        "document_type": document_type,
        "confidence": confidence,
        "script": script,
        "handwritten": handwritten,
        "summary": f"{document_type} page",
    }


@dataclass
class Responder:
    """Answers reader calls by purpose. Each answer is used once, in order."""

    readings: dict[DocumentType, list[Answer]] = field(default_factory=dict)
    classifications: list[Answer] = field(default_factory=list)
    calls: list[tuple[str, list[BaseMessage]]] = field(default_factory=list)

    def _purpose(self, messages: list[BaseMessage]) -> str:
        system = str(messages[0].content)
        for line in system.splitlines():
            if line.startswith("Document type: "):
                return line.removeprefix("Document type: ").strip()
        if "say which kind of document it is" in system:
            return "classify"
        raise AssertionError("the reader sent an unexpected system prompt")

    def __call__(self, messages: list[BaseMessage]) -> AIMessage | BaseException:
        purpose = self._purpose(messages)
        self.calls.append((purpose, messages))
        queue = (
            self.classifications
            if purpose == "classify"
            else self.readings.get(DocumentType(purpose), [])
        )
        if not queue:
            raise AssertionError(f"no scripted answer left for {purpose}")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            return item
        text = item if isinstance(item, str) else json.dumps(item)
        return answer(text, input_tokens=100, output_tokens=50)

    def purposes(self) -> list[str]:
        return [p for p, _ in self.calls]


def make_reader(
    responder: Responder, *, settings: ReaderSettings | None = None
) -> tuple[DocumentReader, ScriptedFakeChatModel]:
    steps: list[Callable[[list[BaseMessage]], AIMessage | BaseException]] = [responder] * 60
    primary = ScriptedFakeChatModel(model_name="reader-fake", script=list(steps))
    fallback = ScriptedFakeChatModel(model_name="reader-fallback-fake", script=[])
    layer = ModelLayer(
        fast_config(), overrides={READER_PRIMARY: primary, READER_FALLBACK: fallback}
    )
    reader = DocumentReader(
        layer,
        settings=settings or ReaderSettings(prompts_dir=REPO / "prompts", concurrency=1),
    )
    return reader, primary


def human_content(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """The content blocks of the first human message the reader sent."""
    content = messages[1].content
    assert isinstance(content, list)
    return [block for block in content if isinstance(block, dict)]
