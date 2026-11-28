"""Prompt sources in git: `prompts/**/*.yaml` (architecture section 14; SPEC-22 commit 1).

Each source file is one Langfuse prompt:

    name: lanyard/read/passport
    config:            # the prompt's model parameters, saved with each Langfuse version
      role: reader
      temperature: 0
    examples: [...]    # optional: IDs from prompts/examples/, rendered into `{{examples}}`
    variants:
      primary: |       # the text Langfuse serves
        ...
      fallback: |      # optional: the text for the fallback provider
        ...

One Langfuse version holds every variant: the primary is the prompt text and the others go in
`config.variants`, so a fallback can never be on a different version from its primary. The
version's config also carries `source_sha256`, the hash of what was published, so publishing an
unchanged source creates nothing.

Few-shot examples live in their own pool, `prompts/examples/*.yaml`, never in the evaluation set
(R22-2). They are rendered into the text before publishing, so each Langfuse version is the
complete prompt a model saw.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PRIMARY = "primary"
EXAMPLES_SLOT = "{{examples}}"
EXAMPLES_DIR = "examples"
HASH_KEY = "source_sha256"
VARIANTS_KEY = "variants"


class PromptError(RuntimeError):
    """A prompt source is missing or malformed, or a prompt cannot be loaded."""


@dataclass(frozen=True)
class Example:
    id: str
    refs: tuple[str, ...]
    variants: Mapping[str, str]


@dataclass(frozen=True)
class PromptSource:
    """One prompt as written in git, with its examples already rendered."""

    name: str
    text: str
    variants: Mapping[str, str] = field(default_factory=dict)
    config: Mapping[str, Any] = field(default_factory=dict)
    path: str = ""
    examples: tuple[str, ...] = ()

    @property
    def sha256(self) -> str:
        payload = {
            "name": self.name,
            "text": self.text,
            "variants": dict(sorted(self.variants.items())),
            "config": dict(sorted(self.config.items())),
        }
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def published_config(self) -> dict[str, Any]:
        """The config saved with the Langfuse version: parameters, other variants, the hash."""
        return {**self.config, VARIANTS_KEY: dict(self.variants), HASH_KEY: self.sha256}


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PromptError(f"{where}: must be non-empty text")
    return value.strip() + "\n"


def load_examples(root: Path) -> dict[str, Example]:
    """Every example in `prompts/examples/`, by ID."""
    examples: dict[str, Example] = {}
    folder = root / EXAMPLES_DIR
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for item in data.get("examples") or []:
            where = f"{path}: example {item.get('id')!r}"
            if not isinstance(item.get("id"), str):
                raise PromptError(f"{path}: every example needs a string id")
            variants = item.get("variants") or {}
            if PRIMARY not in variants:
                raise PromptError(f"{where}: needs a primary variant")
            if item["id"] in examples:
                raise PromptError(f"{where}: duplicate id")
            examples[item["id"]] = Example(
                id=item["id"],
                refs=tuple(str(r) for r in item.get("refs") or ()),
                variants={k: _text(v, f"{where} {k}").rstrip("\n") for k, v in variants.items()},
            )
    return examples


def _render(text: str, variant: str, ids: tuple[str, ...], pool: Mapping[str, Example]) -> str:
    if not ids:
        return text
    if EXAMPLES_SLOT not in text:
        raise PromptError(f"examples are listed but the {variant} text has no {EXAMPLES_SLOT}")
    parts = []
    for number, example_id in enumerate(ids, start=1):
        example = pool.get(example_id)
        if example is None:
            raise PromptError(f"unknown example {example_id!r}")
        body = example.variants.get(variant, example.variants[PRIMARY])
        parts.append(f"Example {number}. {body}")
    return text.replace(EXAMPLES_SLOT, "\n\n".join(parts))


def parse_source(
    data: Mapping[str, Any], *, path: str = "", pool: Mapping[str, Example] | None = None
) -> PromptSource:
    name = data.get("name")
    if not isinstance(name, str) or not name.startswith("lanyard/"):
        raise PromptError(f"{path}: name must start with lanyard/")
    variants = data.get(VARIANTS_KEY)
    if not isinstance(variants, Mapping) or PRIMARY not in variants:
        raise PromptError(f"{path}: needs variants with a primary")
    config = data.get("config") or {}
    if not isinstance(config, Mapping):
        raise PromptError(f"{path}: config must be a mapping")
    if VARIANTS_KEY in config or HASH_KEY in config:
        raise PromptError(f"{path}: config may not set {VARIANTS_KEY} or {HASH_KEY}")
    ids = tuple(data.get("examples") or ())
    try:
        rendered = {
            str(k): _render(_text(v, f"{path} {k}"), str(k), ids, pool or {})
            for k, v in variants.items()
        }
    except PromptError as error:
        raise PromptError(f"{path}: {error}") from None
    text = rendered.pop(PRIMARY)
    return PromptSource(
        name=name, text=text, variants=rendered, config=dict(config), path=path, examples=ids
    )


def load_sources(root: Path) -> dict[str, PromptSource]:
    """Every prompt source under `root` (except the example pool), by prompt name."""
    if not root.is_dir():
        raise PromptError(f"prompt folder not found: {root}")
    pool = load_examples(root)
    sources: dict[str, PromptSource] = {}
    for path in sorted(root.rglob("*.yaml")):
        if path.relative_to(root).parts[0] == EXAMPLES_DIR:
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        source = parse_source(data, path=str(path.relative_to(root)), pool=pool)
        if source.name in sources:
            raise PromptError(f"{path}: {source.name} is defined twice")
        sources[source.name] = source
    return sources
