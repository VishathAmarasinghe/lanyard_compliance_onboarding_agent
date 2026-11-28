"""The deterministic evaluators (ADR-0042): plain Python, no model, unit-tested.

Each evaluator reads one `CaseObservation` and its `CaseSpec` and returns `Score`s. A score's
`gate` says how it can fail a run:

- `absolute`: any failure fails the run (wrong-Ready, a missed legal problem, cross-client
  leakage, a forbidden tool, an invalid citation, a security case not blocked or flagged).
- `baseline`: the run's rate must not fall below the committed baseline (route accuracy, field
  accuracy per document type, evidence, citations, required tools).
- `report`: shown, never gated (cost and steps, documents, duplicates).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from lanyard_eval.dataset import CaseSpec, EvalData
from lanyard_eval.observation import CaseObservation

Gate = Literal["absolute", "baseline", "report"]


@dataclass(frozen=True)
class Score:
    """One measured value. `value` is a rate in [0, 1] (or a count when `count` is set)."""

    name: str
    value: float
    passed: bool
    gate: Gate = "report"
    comment: str = ""
    count: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "passed": self.passed,
            "gate": self.gate,
            "comment": self.comment,
            "count": self.count,
            "details": self.details,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Score:
        return cls(
            name=raw["name"],
            value=float(raw["value"]),
            passed=bool(raw["passed"]),
            gate=raw.get("gate", "report"),
            comment=raw.get("comment", ""),
            count=bool(raw.get("count", False)),
            details=dict(raw.get("details", {})),
        )


@dataclass(frozen=True)
class EvalContext:
    """What an evaluator may read besides the observation."""

    data: EvalData
    forbidden_everywhere: Sequence[str] = ()
    page_texts: dict[str, list[str]] = field(default_factory=dict)
    """Attachment name to the text of each page (digital PDFs only), for the evidence check."""


Evaluator = Callable[[CaseSpec, CaseObservation, EvalContext], list[Score]]


def evaluate_case(
    case: CaseSpec, observation: CaseObservation, context: EvalContext
) -> list[Score]:
    """Every evaluator on one observation, in a fixed order."""
    from lanyard_eval.evaluators import (
        citations,
        cost,
        evidence,
        fields,
        leakage,
        route,
        trajectory,
    )

    evaluators: tuple[Evaluator, ...] = (
        route.evaluate,
        fields.evaluate,
        evidence.evaluate,
        citations.evaluate,
        trajectory.evaluate,
        leakage.evaluate,
        cost.evaluate,
    )
    scores: list[Score] = []
    for evaluator in evaluators:
        scores.extend(evaluator(case, observation, context))
    return scores


__all__ = ["EvalContext", "Evaluator", "Gate", "Score", "evaluate_case"]
