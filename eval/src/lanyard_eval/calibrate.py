"""Confidence thresholds from the evaluation set (R23-5, architecture section 15).

For each client that may approve automatically (Northbank never does, so it is skipped) and
each field (`<document type>.<field>`, the key `confidence_thresholds` uses), the suggested
threshold is the lowest at which no wrongly read value would pass: every value read at or above
it in the set was correct. That gives the highest automatic-approval rate with zero wrong-Ready
coming from extraction. The output is a suggestion for a person to review and copy into
`config/clients/<client>/settings.yaml`; nothing is changed here.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import yaml

from lanyard_eval.dataset import EvalData
from lanyard_eval.evaluators.fields import pair_documents
from lanyard_eval.evaluators.normalise import matches
from lanyard_eval.results import RunResult
from lanyard_eval.settings import REPORTS, ROOT

AUTO_CLIENTS = ("lumio", "orbit")
FLOOR = 0.5
STEP = 0.01
MIN_READINGS = 5
"""Under this many readings a field keeps its threshold unless a value was read wrongly: one
correct reading says nothing about the next (the first SPEC-23 run read one degree certificate)."""


@dataclass
class FieldEvidence:
    points: list[tuple[float, bool]] = field(default_factory=list)
    """(confidence, value was correct) for every reading of this field."""

    def threshold(self, current: float) -> float:
        """Just above the highest wrongly read value (tighter, on any evidence). With no wrong
        reading: never stricter than `current` (SPEC-23: suggesting the lowest correct reading,
        0.99, blocked readings with no ground truth), and unchanged under MIN_READINGS."""
        wrong = [c for c, ok in self.points if not ok]
        if wrong:
            return round(min(1.0, max(wrong) + STEP), 2)
        if len(self.points) < MIN_READINGS:
            return current
        lowest = math.floor(min(c for c, _ in self.points) * 100) / 100
        return min(current, max(FLOOR, lowest))


def _current(client: str) -> tuple[float, dict[str, float]]:
    path = ROOT / "config" / "clients" / client / "settings.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return (
        float(raw.get("default_confidence_threshold", 0.9)),
        {str(k): float(v) for k, v in (raw.get("confidence_thresholds") or {}).items()},
    )


def collect(run: RunResult, data: EvalData) -> dict[str, dict[str, FieldEvidence]]:
    out: dict[str, dict[str, FieldEvidence]] = defaultdict(lambda: defaultdict(FieldEvidence))
    for result in run.cases:
        obs = result.observation
        if obs.client not in AUTO_CLIENTS or obs.final_route is None:
            continue
        case = data.dataset.by_id(obs.dataset_case)
        expected = [d for d in data.expected_documents(case) if d.get("fields")]
        for doc, extraction in pair_documents(expected, obs.extractions):
            if extraction is None:
                continue
            for name, want in doc["fields"].items():
                view = extraction.fields.get(name)
                if view is None or view.status != "found" or view.confidence is None:
                    continue
                ok = matches(name, want, view.value)
                out[obs.client][f"{doc['type']}.{name}"].points.append((view.confidence, ok))
    return out


def auto_rate(
    run: RunResult, data: EvalData, client: str, default: float, thresholds: dict[str, float]
) -> float | None:
    """Share of the client's expected-Ready case runs whose every read field clears its
    threshold (what automatic approval would let through)."""
    eligible = passed = 0
    for result in run.cases:
        obs = result.observation
        if obs.client != client:
            continue
        case = data.dataset.by_id(obs.dataset_case)
        if case.expected.route is None or case.expected.route.value != "ready":
            continue
        eligible += 1
        clear = all(
            (view.confidence or 0.0) >= thresholds.get(f"{e.type}.{name}", default)
            for e in obs.extractions
            for name, view in e.fields.items()
            if view.status == "found"
        )
        passed += int(clear)
    return passed / eligible if eligible else None


def calibrate(run: RunResult, data: EvalData) -> dict[str, Any]:
    evidence = collect(run, data)
    suggestion: dict[str, Any] = {
        "note": "Suggested confidence thresholds from the evaluation set (SPEC-23 R23-5). "
        "Review, then copy into config/clients/<client>/settings.yaml.",
        "run_id": run.run_id,
        "clients": {},
    }
    for client in AUTO_CLIENTS:
        default, current = _current(client)
        fields = evidence.get(client, {})
        suggested = {
            name: ev.threshold(current.get(name, default)) for name, ev in sorted(fields.items())
        }
        suggestion["clients"][client] = {
            "default_confidence_threshold": default,
            "current": current,
            "suggested": suggested,
            "readings": {name: len(ev.points) for name, ev in sorted(fields.items())},
            "wrong_readings": {
                name: sum(1 for _, ok in ev.points if not ok) for name, ev in sorted(fields.items())
            },
            "auto_approval_rate_current": auto_rate(run, data, client, default, current),
            "auto_approval_rate_suggested": auto_rate(run, data, client, default, suggested),
        }
    return suggestion


def write(suggestion: dict[str, Any]) -> str:
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / "suggested-thresholds.yaml"
    path.write_text(yaml.safe_dump(suggestion, sort_keys=False), encoding="utf-8")
    return str(path)


__all__ = ["FieldEvidence", "auto_rate", "calibrate", "collect", "write"]
