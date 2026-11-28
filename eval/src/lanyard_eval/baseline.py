"""The regression gates: absolute rules, and the comparison with `eval/baselines/main.json`.

The baseline is committed and changes only through `make eval-baseline`, so every change to it
shows in a pull request (SPEC-23 decisions log). It stores each baseline metric per case; a run
is compared with the baseline over the cases both contain, so a smoke run (a subset, one run per
case) meets the same bar as a full run on those cases. A metric may fall at most
`EVAL_BASELINE_TOLERANCE` below the baseline (judge noise is not in these metrics: only
deterministic evaluators are compared).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lanyard_eval.metrics import BASELINE_METRICS, RunMetrics
from lanyard_eval.settings import BASELINES

BASELINE_FILE = BASELINES / "main.json"


@dataclass
class GateOutcome:
    passed: bool
    failures: list[str] = field(default_factory=list)
    comparisons: list[dict[str, Any]] = field(default_factory=list)
    baseline_found: bool = True

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def load_baseline(path: Path = BASELINE_FILE) -> dict[str, Any] | None:
    if not path.exists():
        return None
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return raw if raw.get("per_case") else None


def write_baseline(metrics: RunMetrics, *, run_id: str, path: Path = BASELINE_FILE) -> Path:
    """Write the run's per-case metrics as the new baseline (`make eval-baseline` only)."""
    if metrics.absolute_failures:
        raise ValueError("a run that fails an absolute gate cannot become the baseline")
    if metrics.invalid_runs:
        raise ValueError(
            f"{len(metrics.invalid_runs)} case run(s) were degraded; a baseline needs a run "
            "where the environment decided nothing (see the report's Environment section)"
        )
    payload = {
        "note": "Regression baseline for `make eval` (SPEC-23). Changed only by "
        "`make eval-baseline`; review every change in the pull request.",
        "run_id": run_id,
        "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "metrics": {name: metrics.rates.get(name) for name in BASELINE_METRICS},
        "field_accuracy": metrics.field_accuracy,
        "per_case": metrics.per_case,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _subset_mean(per_case: dict[str, dict[str, float]], cases: set[str], name: str) -> float | None:
    values = [per_case[c][name] for c in sorted(cases) if c in per_case and name in per_case[c]]
    return sum(values) / len(values) if values else None


def evaluate_gates(
    metrics: RunMetrics,
    baseline: dict[str, Any] | None,
    *,
    tolerance: float,
    extra_failures: list[str] | None = None,
) -> GateOutcome:
    failures = list(metrics.absolute_failures)
    if metrics.wrong_ready and not any("wrong_ready" in f for f in failures):
        failures.append(f"wrong-Ready: {metrics.wrong_ready}")
    if metrics.completed < metrics.case_runs:
        failures.append(f"{metrics.case_runs - metrics.completed} case run(s) did not complete")
    if metrics.invalid_runs:
        failures.append(
            f"{len(metrics.invalid_runs)} case run(s) were degraded, so the environment decided "
            "their route (invalid; see Environment)"
        )
    failures += extra_failures or []
    outcome = GateOutcome(passed=True, failures=failures)
    if baseline is None:
        outcome.baseline_found = False
    else:
        base_cases: dict[str, dict[str, float]] = baseline.get("per_case", {})
        shared = set(base_cases).intersection(metrics.per_case)
        for name in BASELINE_METRICS:
            run_value = _subset_mean(metrics.per_case, shared, name)
            base_value = _subset_mean(base_cases, shared, name)
            if run_value is None or base_value is None:
                continue
            ok = run_value >= base_value - tolerance
            outcome.comparisons.append(
                {"metric": name, "run": run_value, "baseline": base_value, "passed": ok}
            )
            if not ok:
                failures.append(
                    f"{name} {run_value:.3f} is below the baseline {base_value:.3f} "
                    f"(tolerance {tolerance:.2f})"
                )
        for doc_type, splits in (baseline.get("field_accuracy") or {}).items():
            base_value = splits.get("all")
            run_value = metrics.field_accuracy.get(doc_type, {}).get("all")
            if base_value is None or run_value is None or not shared:
                continue
            ok = run_value >= base_value - tolerance
            outcome.comparisons.append(
                {
                    "metric": f"field_accuracy.{doc_type}",
                    "run": run_value,
                    "baseline": base_value,
                    "passed": ok,
                }
            )
            if not ok:
                failures.append(
                    f"field accuracy for {doc_type} {run_value:.3f} is below the baseline "
                    f"{base_value:.3f}"
                )
    outcome.failures = failures
    outcome.passed = not failures
    return outcome


__all__ = ["BASELINE_FILE", "GateOutcome", "evaluate_gates", "load_baseline", "write_baseline"]
