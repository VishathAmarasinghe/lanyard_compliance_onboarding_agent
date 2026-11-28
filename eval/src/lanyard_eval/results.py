"""A run's results on disk: every observation and its scores, for the report, the baseline, the
retrieval on/off comparison, the threshold calibration and the bake-off.

Written to `eval/reports/runs/<run>/results.json` (git-ignored: it holds the synthetic people's
extracted values). Only aggregates go into `eval/reports/latest.md`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lanyard_eval.evaluators import Score
from lanyard_eval.observation import CaseObservation
from lanyard_eval.settings import RUNS


@dataclass
class CaseResult:
    observation: CaseObservation
    scores: list[Score]
    judged: dict[str, Any] = field(default_factory=dict)
    trace_id: str | None = None
    """The Langfuse experiment item's trace (the case's own trace is `observation.trace_id`)."""

    def score(self, name: str) -> Score | None:
        return next((s for s in self.scores if s.name == name), None)

    def as_json(self) -> dict[str, Any]:
        return {
            "observation": json.loads(self.observation.model_dump_json()),
            "scores": [s.as_json() for s in self.scores],
            "judged": self.judged,
            "trace_id": self.trace_id,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CaseResult:
        return cls(
            observation=CaseObservation.model_validate(raw["observation"]),
            scores=[Score.from_json(s) for s in raw.get("scores", [])],
            judged=dict(raw.get("judged") or {}),
            trace_id=raw.get("trace_id"),
        )


@dataclass
class RunResult:
    run_id: str
    started_at: datetime
    variant: str
    smoke: bool
    provider_under_test: str
    versions: dict[str, Any]
    cases: list[CaseResult]
    extras: dict[str, Any] = field(default_factory=dict)
    """Run-level results: API isolation, retrieval benchmark, red team, experiment URL."""

    @property
    def folder(self) -> Path:
        return RUNS / self.run_id

    def save(self, folder: Path | None = None) -> Path:
        target = folder or self.folder
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"results-{self.variant}.json"
        path.write_text(json.dumps(self.as_json(), indent=1, default=str) + "\n", encoding="utf-8")
        return path

    def as_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(),
            "variant": self.variant,
            "smoke": self.smoke,
            "provider_under_test": self.provider_under_test,
            "versions": self.versions,
            "extras": self.extras,
            "cases": [c.as_json() for c in self.cases],
        }

    @classmethod
    def load(cls, path: Path) -> RunResult:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            run_id=raw["run_id"],
            started_at=datetime.fromisoformat(raw["started_at"]),
            variant=raw.get("variant", "on"),
            smoke=bool(raw.get("smoke", False)),
            provider_under_test=raw.get("provider_under_test", "openai"),
            versions=dict(raw.get("versions") or {}),
            cases=[CaseResult.from_json(c) for c in raw.get("cases", [])],
            extras=dict(raw.get("extras") or {}),
        )


def new_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"


def latest_run(variant: str = "on") -> Path | None:
    candidates = sorted(RUNS.glob(f"*/results-{variant}.json"), key=lambda p: p.stat().st_mtime)
    return candidates[-1] if candidates else None


__all__ = ["CaseResult", "RunResult", "latest_run", "new_run_id"]
