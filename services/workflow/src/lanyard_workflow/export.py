"""`make export-graphs`: the case graph as Mermaid and JSON in exports/ (SPEC-09 commit 5).

python -m lanyard_workflow.export          # write exports/case-graph.mmd and .json
python -m lanyard_workflow.export --check  # fail when the files do not match the code
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lanyard_workflow.graph import CaseNodes, build_case_graph

EXPORTS = Path(__file__).resolve().parents[4] / "exports"


def render() -> dict[str, str]:
    """The exported files, by name. Built without a database: nodes are never called."""
    graph = build_case_graph(CaseNodes(db=None)).get_graph()  # type: ignore[arg-type]
    shape: dict[str, Any] = graph.to_json()
    return {
        "case-graph.mmd": graph.draw_mermaid(),
        "case-graph.json": json.dumps(shape, indent=2, sort_keys=True, default=str) + "\n",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_workflow.export")
    parser.add_argument("--check", action="store_true", help="fail if exports/ is out of date")
    parser.add_argument("--out", type=Path, default=EXPORTS)
    args = parser.parse_args(argv)
    stale = []
    for name, content in render().items():
        path = args.out / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {path}")
    if stale:
        print(f"out of date: {', '.join(stale)}; run make export-graphs", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
