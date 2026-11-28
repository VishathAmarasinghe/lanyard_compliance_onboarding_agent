"""The reader's prompts (architecture section 14; SPEC-22).

`lanyard/read/classify` classifies pages; reading a document uses the shared
`lanyard/read/reader` prompt followed by the type's field guide `lanyard/read/<document-type>`,
so the fixed part comes first and provider prompt caching applies. The prompts come from
`py_common.prompts.PromptLoader`: git sources locally, Langfuse by label in the stack. Every
reading records the name and version of each prompt it used, so a decision can be replayed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from lanyard_contracts.common import DocumentType
from py_common.prompts import Prompt, PromptError, PromptLoader

__all__ = ["ComposedPrompt", "Prompt", "PromptError", "PromptStore"]

CLASSIFY = "lanyard/read/classify"
READER = "lanyard/read/reader"


@dataclass(frozen=True)
class ComposedPrompt:
    """A system prompt built from several prompts."""

    text: str
    parts: tuple[Prompt, ...]

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(p.ref for p in self.parts)

    @property
    def main(self) -> Prompt:
        """The part that names this prompt on the model span: the type's guide, or the only one."""
        return self.parts[-1]


class PromptStore:
    """The reader prompts, fetched through the loader on each use (it caches)."""

    def __init__(self, root: Path | PromptLoader) -> None:
        self.loader = root if isinstance(root, PromptLoader) else PromptLoader.for_dir(root)

    def get(self, name: str) -> Prompt:
        """`classify`, `reader` or a document type, or a full name."""
        return self.loader.get(name if name.startswith("lanyard/") else f"lanyard/read/{name}")

    def classify(self) -> ComposedPrompt:
        prompt = self.get(CLASSIFY)
        return ComposedPrompt(prompt.text, (prompt,))

    def reader(self, document_type: DocumentType) -> ComposedPrompt:
        base, guide = self.get(READER), self.get(document_type.value)
        return ComposedPrompt(base.text + "\n# This document\n\n" + guide.text, (base, guide))
