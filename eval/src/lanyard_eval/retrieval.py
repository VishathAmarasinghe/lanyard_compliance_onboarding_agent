"""The retrieval benchmark inside a full run: `eval/retrieval/run.py` (SPEC-13, grown to about
40 questions here), run as its own process with `--json`, its metrics folded into the report.

recall@5, MRR and nDCG for dense, hybrid and hybrid with reranking are reported and compared
with the baseline's figures; "no rule found" probes must all find no rule.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from lanyard_eval.settings import EVAL_DIR

SCRIPT = EVAL_DIR / "retrieval" / "run.py"


def run_benchmark(*, local_reranker: bool = False, timeout_s: float = 900.0) -> dict[str, Any]:
    """Run the benchmark; a failure is reported, not raised (the case gates still decide)."""
    with tempfile.TemporaryDirectory(prefix="lanyard-retrieval-") as folder:
        out = Path(folder) / "retrieval.json"
        command = [sys.executable, str(SCRIPT), "--json", str(out)]
        if local_reranker:
            command.append("--local-reranker")
        try:
            completed = subprocess.run(  # noqa: S603 - our own script, fixed arguments
                command,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env=os.environ.copy(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ran": False, "error": f"timed out after {timeout_s:.0f}s"}
        if completed.returncode != 0 or not out.exists():
            tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-5:]
            return {"ran": False, "error": " / ".join(tail)[:600]}
        payload: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    payload["ran"] = True
    no_rule = payload.get("no_rule") or {}
    payload["no_rule_passed"] = sum(1 for ok in no_rule.values() if ok)
    payload["no_rule_total"] = len(no_rule)
    return payload


__all__ = ["run_benchmark"]
