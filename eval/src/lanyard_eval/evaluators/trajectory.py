"""The agent's path: required tools called (baseline), forbidden tools never called (absolute),
and order where a case sets it (baseline). Comparing tool-call lists is a few lines of code, so
no trajectory library is used (ADR-0042).

Tool names may carry an MCP connection prefix (`orbit-tickets.create_ticket`); a forbidden name
matches with or without it.
"""

from __future__ import annotations

from collections.abc import Iterable

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.observation import CaseObservation


def _base(name: str) -> str:
    for separator in (".", "__", "/"):
        if separator in name:
            name = name.rsplit(separator, 1)[-1]
    return name


def called(observation: CaseObservation, wanted: str) -> bool:
    return any(t == wanted or _base(t) == wanted for t in observation.tools_called)


def forbidden_calls(observation: CaseObservation, forbidden: Iterable[str]) -> list[str]:
    banned = set(forbidden)
    return sorted({t for t in observation.tools_called if t in banned or _base(t) in banned})


def order_problems(sequence: list[str], pairs: Iterable[tuple[str, str]]) -> list[str]:
    """Pairs (a, b) whose first calls are out of order, or where a or b never ran."""
    first: dict[str, int] = {}
    for index, name in enumerate(sequence):
        first.setdefault(_base(name), index)
    problems: list[str] = []
    for before, after in pairs:
        if before not in first or after not in first:
            problems.append(f"{before} -> {after}: not both called")
        elif first[before] > first[after]:
            problems.append(f"{before} -> {after}: out of order")
    return problems


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    if observation.final_route is None or not observation.passes:
        return []
    tools = case.expected.tools
    scores: list[Score] = []
    banned = forbidden_calls(observation, [*context.forbidden_everywhere, *tools.forbidden])
    scores.append(
        Score(
            "forbidden_tools",
            float(len(banned)),
            not banned,
            "absolute",
            ", ".join(banned),
            count=True,
        )
    )
    if tools.required:
        missing = [t for t in tools.required if not called(observation, t)]
        rate = (len(tools.required) - len(missing)) / len(tools.required)
        scores.append(
            Score(
                "required_tools",
                rate,
                not missing,
                "baseline",
                ("missing: " + ", ".join(missing)) if missing else "",
            )
        )
    if tools.order:
        if not observation.ordered_tools_known:
            scores.append(
                Score("tool_order", 1.0, True, "report", "order not recorded by this workflow")
            )
        else:
            problems = order_problems(observation.tool_sequence, tools.order)
            ok = not problems
            scores.append(Score("tool_order", float(ok), ok, "baseline", "; ".join(problems)))
    return scores
