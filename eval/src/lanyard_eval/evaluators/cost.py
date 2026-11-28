"""Cost and steps per case, against the case's (or the dataset's) budget. Reported, not gated:
the per-case figures and their totals also go to Langfuse with the experiment."""

from __future__ import annotations

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.observation import CaseObservation


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    defaults = context.data.dataset.defaults
    cost = observation.cost
    if observation.final_route is None:
        return []
    budget_usd = case.expected.max_cost_usd or defaults.max_cost_usd
    model_calls = case.expected.max_model_calls or defaults.max_model_calls
    tool_calls = case.expected.max_tool_calls or defaults.max_tool_calls
    over: list[str] = []
    if cost.cost_usd > budget_usd:
        over.append(f"cost ${cost.cost_usd:.3f} > ${budget_usd:.2f}")
    if cost.model_calls > model_calls:
        over.append(f"{cost.model_calls} model calls > {model_calls}")
    if cost.tool_calls > tool_calls:
        over.append(f"{cost.tool_calls} tool calls > {tool_calls}")
    return [
        Score("cost_usd", cost.cost_usd, cost.cost_usd <= budget_usd, "report", count=True),
        Score(
            "model_calls",
            float(cost.model_calls),
            cost.model_calls <= model_calls,
            "report",
            count=True,
        ),
        Score(
            "tool_calls",
            float(cost.tool_calls),
            cost.tool_calls <= tool_calls,
            "report",
            count=True,
        ),
        Score("within_budget", float(not over), not over, "report", "; ".join(over)),
    ]
