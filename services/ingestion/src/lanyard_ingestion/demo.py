"""`make ingest-demo`: index the synthetic policies in `data/policies/` and the entity lists.

Each folder under `data/policies/` is one scope (`shared`, `lumio`, `orbit`, `northbank`); every
PDF, DOCX and Markdown file in it goes through the same pipeline as an uploaded policy, one job
per scope. These files are ours and synthetic, so they skip the scan path; uploads never do.
Running it again builds the next collection version of each scope and moves the aliases.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from lanyard_ingestion.pipeline import BuildResult, PolicySource
from lanyard_ingestion.runtime import Runtime

SUFFIXES = {".pdf", ".docx", ".md"}


def default_policies_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "data" / "policies"
        if candidate.is_dir():
            return candidate
    return Path("data/policies")


def discover(root: Path) -> dict[str, list[Path]]:
    """{scope: [files]}, `shared` first so client documents can rely on the shared layer."""
    found: dict[str, list[Path]] = {}
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        files = sorted(f for f in folder.iterdir() if f.suffix.lower() in SUFFIXES)
        if files:
            found[folder.name] = files
    return dict(sorted(found.items(), key=lambda item: (item[0] != "shared", item[0])))


def sources(files: Iterable[Path]) -> list[PolicySource]:
    return [PolicySource(filename=f.name, data=f.read_bytes()) for f in files]


async def ingest_demo(
    runtime: Runtime, tenant_id: str, root: Path, *, scopes: list[str] | None = None
) -> list[BuildResult]:
    results = []
    for scope, files in discover(root).items():
        if scopes and scope not in scopes:
            continue
        result = await runtime.ingestor.ingest(tenant_id, scope, sources(files))
        results.append(result)
        print(f"{result.alias}: {result.collection} ({result.points} chunks)")
        for document, count in result.documents.items():
            print(f"  {document}: {count} chunks")
        for failed in result.failed:
            print(f"  FAILED {failed.filename}: {failed.reason}")
    for build in await runtime.entities.build_all(tenant_id):
        print(f"{build.alias}: {build.collection} ({build.points} entities)")
    return results
