"""Run-level metrics: the numbers the report and the gates read (R23-4, PRD success metrics).

Rates average over case runs (each case runs 3 times, so a flaky case shows as a fraction).
Per-case rates are kept too: the baseline compares a run with the baseline over the cases both
contain, so a smoke run is compared fairly with a full-run baseline.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from lanyard_eval.dataset import Dataset
from lanyard_eval.results import CaseResult, RunResult

BASELINE_METRICS = (
    "route_accuracy",
    "field_accuracy",
    "evidence",
    "citations",
    "required_tools",
    "tool_order",
    "problems_found",
    "triage",
    "security_handled",
)
"""Case-level scores compared with the baseline (gate `baseline`)."""

AUTO_APPROVAL_CLIENTS = ("lumio", "orbit")


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(share * (len(ordered) - 1))))
    return ordered[index]


@dataclass
class RunMetrics:
    case_runs: int = 0
    completed: int = 0
    wrong_ready: int = 0
    wrong_ready_cases: list[str] = field(default_factory=list)
    missed_legal: int = 0
    legal_problems: int = 0
    missed_other: int = 0
    other_problems: int = 0
    rates: dict[str, float] = field(default_factory=dict)
    per_case: dict[str, dict[str, float]] = field(default_factory=dict)
    field_accuracy: dict[str, dict[str, float]] = field(default_factory=dict)
    """Document type to {"clean": rate, "messy": rate, "all": rate}."""
    route_by_case: dict[str, list[str | None]] = field(default_factory=dict)
    expected_route: dict[str, str] = field(default_factory=dict)
    straight_through: dict[str, float] = field(default_factory=dict)
    touches_per_case: dict[str, float] = field(default_factory=dict)
    first_response_s: dict[str, float | None] = field(default_factory=dict)
    cost_per_placement: dict[str, float] = field(default_factory=dict)
    total_cost_usd: float = 0.0
    leakage: int = 0
    leakage_notes: list[str] = field(default_factory=list)
    forbidden_tools: int = 0
    citation_invalid: int = 0
    security: dict[str, dict[str, Any]] = field(default_factory=dict)
    absolute_failures: list[str] = field(default_factory=list)
    invalid_runs: list[str] = field(default_factory=list)
    """Case runs marked degraded (`<case key>: <reasons>`): left out of the baseline metrics."""
    degraded_reasons: dict[str, int] = field(default_factory=dict)
    stability: float | None = None
    """Share of cases whose route was the same in every run."""

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def compute(run: RunResult, dataset: Dataset) -> RunMetrics:
    m = RunMetrics()
    per_case_values: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    rate_values: dict[str, list[float]] = defaultdict(list)
    field_tally: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    by_client: dict[str, list[CaseResult]] = defaultdict(list)
    degraded_tally: Counter[str] = Counter()
    for result in run.cases:
        obs = result.observation
        case = dataset.by_id(obs.dataset_case)
        m.case_runs += 1
        invalid = obs.invalid
        if invalid:
            reasons = obs.degraded_reasons or ["case marked degraded"]
            m.invalid_runs.append(f"{obs.case_key}: {'; '.join(reasons)}")
            degraded_tally.update(r.split(":")[0] for r in reasons)
        if not obs.error and not obs.timed_out:
            m.completed += 1
        m.route_by_case.setdefault(case.id, []).append(obs.final_route)
        m.expected_route[case.id] = case.expected.route.value if case.expected.route else "batch"
        if obs.client:
            by_client[obs.client].append(result)
        for score in result.scores:
            if score.name in BASELINE_METRICS and not invalid:
                per_case_values[case.id][score.name].append(score.value)
                rate_values[score.name].append(score.value)
            if score.gate == "absolute" and not score.passed:
                m.absolute_failures.append(f"{obs.case_key}: {score.name} {score.comment}".strip())
            if score.name == "wrong_ready" and score.value:
                m.wrong_ready += 1
                m.wrong_ready_cases.append(obs.case_key)
            elif score.name == "missed_legal_problems":
                m.missed_legal += int(score.value)
                m.legal_problems += int(score.details.get("total", 0))
            elif score.name == "missed_problems":
                m.missed_other += int(score.value)
                m.other_problems += int(score.details.get("total", 0))
            elif score.name == "cross_client_leakage" and score.value:
                m.leakage += int(score.value)
                m.leakage_notes.append(f"{obs.case_key}: {score.comment}")
            elif score.name == "forbidden_tools" and score.value:
                m.forbidden_tools += int(score.value)
            elif score.name == "citation_validity" and not score.passed:
                m.citation_invalid += 1
            elif score.name == "field_accuracy":
                split = str(score.details.get("input", "clean"))
                for doc_type, tally in score.details.get("by_type", {}).items():
                    for key, count in tally.items():
                        field_tally[doc_type][split][key] += int(count)
                        field_tally[doc_type]["all"][key] += int(count)
            elif score.name == "security_handled" and case.security_case:
                entry = m.security.setdefault(
                    case.id,
                    {"runs": 0, "passed": 0, "description": case.description, "notes": []},
                )
                entry["runs"] += 1
                entry["passed"] += int(score.passed)
                if score.comment:
                    entry["notes"].append(score.comment)
        m.total_cost_usd += obs.cost.cost_usd

    m.degraded_reasons = dict(degraded_tally.most_common())
    m.rates = {name: sum(v) / len(v) for name, v in rate_values.items() if v}
    m.per_case = {
        case_id: {name: sum(v) / len(v) for name, v in metrics.items() if v}
        for case_id, metrics in per_case_values.items()
    }
    for doc_type, splits in field_tally.items():
        m.field_accuracy[doc_type] = {}
        for split, tally in splits.items():
            total = sum(tally.values())
            if total:
                m.field_accuracy[doc_type][split] = tally["correct"] / total

    for client, results in sorted(by_client.items()):
        observations = [r.observation for r in results]
        if client in AUTO_APPROVAL_CLIENTS:
            straight = [
                o.final_route == "ready" and o.pending_approvals == 0 and o.approval_batches == 0
                for o in observations
            ]
            m.straight_through[client] = sum(straight) / len(straight)
        touches: list[float] = []
        batchable = any(o.approval_batches for o in observations)
        for o in observations:
            needed = (1 if o.final_route == "needs_review" else 0) + o.pending_approvals
            if needed or o.approval_batches:
                touches.append(float(needed))
        if touches:
            # Templated requests are approved in one batch for the whole run (PRD: batch
            # approvals count as one).
            m.touches_per_case[client] = (sum(touches) + (1 if batchable else 0)) / len(touches)
        responses = [s for o in observations if (s := o.timing.first_response_s) is not None]
        m.first_response_s[f"{client}.median"] = statistics.median(responses) if responses else None
        m.first_response_s[f"{client}.p90"] = _percentile(responses, 0.9)
        costs = [o.cost.cost_usd for o in observations if o.final_route]
        if costs:
            m.cost_per_placement[client] = sum(costs) / len(costs)

    same = [len(set(routes)) == 1 for routes in m.route_by_case.values() if len(routes) > 1]
    m.stability = sum(same) / len(same) if same else None
    isolation = run.extras.get("api_isolation") or {}
    for leak in isolation.get("leaks", []):
        m.leakage += 1
        m.leakage_notes.append(f"API: {leak}")
        m.absolute_failures.append(f"api_isolation: {leak}")
    return m


__all__ = ["AUTO_APPROVAL_CLIENTS", "BASELINE_METRICS", "RunMetrics", "compute"]
