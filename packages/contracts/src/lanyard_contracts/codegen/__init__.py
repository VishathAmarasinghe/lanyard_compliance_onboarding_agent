"""Generate the JSON Schema, TypeScript types and Zod schemas from the contracts.

`make gen` writes the files; `make gen-check` fails if any of them is out of date.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from lanyard_contracts.codegen.schema import build_schema, dump_schema
from lanyard_contracts.codegen.typescript import render_types, render_zod

SCHEMA_FILE = Path("packages/contracts/schema/lanyard.schema.json")
TS_DIR = Path("packages/ts-common/src/contracts/generated")
TYPES_FILE = TS_DIR / "types.ts"
ZOD_FILE = TS_DIR / "zod.ts"

GENERATED_DIRS: tuple[Path, ...] = (SCHEMA_FILE.parent, TS_DIR)


def render_all(models: Sequence[type[BaseModel]] | None = None) -> dict[Path, str]:
    """Every generated file, keyed by its path relative to the repository root."""
    schema = build_schema(models)
    return {
        SCHEMA_FILE: dump_schema(schema),
        TYPES_FILE: render_types(schema),
        ZOD_FILE: render_zod(schema),
    }


def write_all(root: Path, rendered: dict[Path, str]) -> list[Path]:
    """Write the generated files under `root`, remove stale ones; return what changed."""
    changed: list[Path] = []
    for relative, content in rendered.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            target.write_text(content, encoding="utf-8")
            changed.append(relative)
    for stale in find_drift(root, rendered):
        (root / stale).unlink()
        changed.append(stale)
    return changed


def find_drift(root: Path, rendered: dict[Path, str]) -> list[Path]:
    """Generated files that are missing, different, or no longer produced."""
    drift: list[Path] = []
    for relative, content in rendered.items():
        target = root / relative
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            drift.append(relative)
    for directory in GENERATED_DIRS:
        if not (root / directory).is_dir():
            continue
        for existing in sorted((root / directory).iterdir()):
            relative = existing.relative_to(root)
            if existing.is_file() and relative not in rendered:
                drift.append(relative)
    return drift


__all__ = [
    "SCHEMA_FILE",
    "TYPES_FILE",
    "ZOD_FILE",
    "find_drift",
    "render_all",
    "write_all",
]
