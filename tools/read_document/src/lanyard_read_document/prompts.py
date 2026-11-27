"""Reader prompts as local files in `prompts/read/` (architecture section 14; Langfuse in SPEC-22).

Each file has a small front matter block with its Langfuse name and version, then the text:

    ---
    name: lanyard/read/passport
    version: 1
    ---
    Document type: passport ...

The system prompt for reading a document is the shared `reader` prompt followed by the type's
field guide, so the fixed part comes first and provider prompt caching applies. Every run
records the name and version of each prompt it used, so a decision can be replayed.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml
from lanyard_contracts.common import DocumentType


class PromptError(RuntimeError):
    """A prompt file is missing or malformed."""


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    @property
    def ref(self) -> str:
        """`lanyard/read/passport@1`, as recorded on the reading."""
        return f"{self.name}@{self.version}"


@dataclass(frozen=True)
class ComposedPrompt:
    """A system prompt built from several prompt files."""

    text: str
    parts: tuple[Prompt, ...]

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(p.ref for p in self.parts)


def parse_prompt(raw: str, *, source: str) -> Prompt:
    if not raw.startswith("---\n"):
        raise PromptError(f"{source}: no front matter")
    head, sep, body = raw[4:].partition("\n---\n")
    if not sep:
        raise PromptError(f"{source}: front matter is not closed")
    meta = yaml.safe_load(head) or {}
    name, version = meta.get("name"), meta.get("version")
    if not isinstance(name, str) or not isinstance(version, int):
        raise PromptError(f"{source}: front matter needs a string name and an integer version")
    return Prompt(name=name, version=version, text=body.strip() + "\n")


class PromptStore:
    """Loads and caches the reader prompts from a folder."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @cache  # noqa: B019 - one store per process; prompts never change while it runs
    def get(self, name: str) -> Prompt:
        path = self.root / "read" / f"{name}.md"
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise PromptError(f"prompt file not found: {path}") from None
        return parse_prompt(raw, source=str(path))

    def classify(self) -> ComposedPrompt:
        prompt = self.get("classify")
        return ComposedPrompt(prompt.text, (prompt,))

    def reader(self, document_type: DocumentType) -> ComposedPrompt:
        base, guide = self.get("reader"), self.get(document_type.value)
        return ComposedPrompt(base.text + "\n# This document\n\n" + guide.text, (base, guide))
