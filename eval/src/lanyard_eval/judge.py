"""Judged metrics with DeepEval: faithfulness of reasons to the retrieved text, and a reason
clarity rubric (G-Eval). Report only, never a gate (ADR-0042).

Rules kept here, in one place:

- The judge comes from the provider not under test (`config/models.yaml` `judge:`, through
  `ModelLayer.judge_model`), so no model grades its own family (R23-5). It never falls back.
- DeepEval's telemetry is off for every run (`DEEPEVAL_TELEMETRY_OPT_OUT`), its hosted platform
  is never used, and its scores are written to Langfuse.
- Agreement with people is measured on `eval/datasets/judge_labels.yaml` (hand-labelled reasons)
  and shown beside the scores; under `MIN_LABELS` matched labels the scores are marked
  uncalibrated.
- The judge sees reasons and policy text only: no document, no personal data. Reasons are masked
  before they are sent.

DeepEval is not in the shared environment: `make eval` runs with
`uv run --with-requirements eval/requirements-judge.txt`, and without it the judge step reports
"not run" instead of failing.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Any

import yaml
from py_common.masking import mask

from lanyard_eval.observation import CaseObservation
from lanyard_eval.settings import ROOT

log = logging.getLogger(__name__)

CLARITY_PROMPT = ROOT / "prompts" / "judge" / "reason-clarity.yaml"
MIN_LABELS = 8
AGREEMENT_MARGIN = 0.25


@dataclass
class JudgeItem:
    """What the judge sees for one case run: the route, the reasons, the retrieved text."""

    key: str
    route: str
    reasons: list[str]
    context: list[str]

    @property
    def reasons_text(self) -> str:
        return "\n".join(f"- {r}" for r in self.reasons)


@dataclass
class JudgeReport:
    ran: bool
    provider: str | None = None
    model: str | None = None
    scores: dict[str, dict[str, float]] = field(default_factory=dict)
    """Case key to {"faithfulness": x, "reason_clarity": y}."""
    comments: dict[str, dict[str, str]] = field(default_factory=dict)
    agreement: dict[str, Any] = field(default_factory=dict)
    skipped: str | None = None

    def as_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def item_for(observation: CaseObservation) -> JudgeItem | None:
    if not observation.final_route or not observation.reasons:
        return None
    cited = observation.cited_chunk_ids
    context = [c.text for c in observation.chunks if c.chunk_id in cited] or [
        c.text for c in observation.chunks
    ]
    return JudgeItem(
        key=observation.case_key,
        route=observation.final_route,
        reasons=[mask(r.text) for r in observation.reasons],
        context=context[:12],
    )


def clarity_steps() -> list[str]:
    """The rubric's steps, from the judge prompt kept in git (one source for both judges)."""
    raw = yaml.safe_load(CLARITY_PROMPT.read_text(encoding="utf-8"))
    text: str = raw["variants"]["primary"]
    section = text.split("# What clear means", 1)[-1].split("# Output", 1)[0]
    steps = [
        line.strip()[2:].strip() for line in section.splitlines() if line.strip().startswith("- ")
    ]
    return steps or ["Each reason says what was found and why it matters, in plain words."]


def _content(message: Any) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
        )
    return str(content)


def build_judge_model(provider_under_test: str) -> tuple[Any, str, str]:
    """A DeepEval model backed by our model layer's judge (provider not under test)."""
    from deepeval.models import DeepEvalBaseLLM
    from py_common.llm import ModelLayer, Provider, load_models_config

    config = load_models_config()
    layer = ModelLayer(config)
    under_test = Provider(provider_under_test)
    choice = config.judge.for_provider_under_test(under_test)
    chat = layer.judge_model(under_test=under_test)
    provider = str(config.spec(choice.model).provider)

    class LayerJudge(DeepEvalBaseLLM):  # type: ignore[misc]
        def __init__(self) -> None:
            self._chat = chat
            super().__init__(model=choice.model)

        def load_model(self, *args: Any, **kwargs: Any) -> Any:
            return chat

        def generate(self, prompt: str, schema: Any = None, **kwargs: Any) -> Any:
            if schema is not None:
                return chat.with_structured_output(schema).invoke(prompt)
            return _content(chat.invoke(prompt))

        async def a_generate(self, prompt: str, schema: Any = None, **kwargs: Any) -> Any:
            if schema is not None:
                return await chat.with_structured_output(schema).ainvoke(prompt)
            return _content(await chat.ainvoke(prompt))

        def get_model_name(self, *args: Any, **kwargs: Any) -> str:
            return choice.model

        def supports_log_probs(self) -> bool:
            return False

        def supports_structured_outputs(self) -> bool:
            return True

    return LayerJudge(), provider, choice.model


async def _judge_one(
    item: JudgeItem, model: Any, steps: list[str]
) -> tuple[dict[str, float], dict[str, str]]:
    from deepeval.metrics import FaithfulnessMetric, GEval
    from deepeval.test_case import LLMTestCase, SingleTurnParams

    question = f"Why did the onboarding case take the route '{item.route}'?"
    scores: dict[str, float] = {}
    comments: dict[str, str] = {}
    clarity = GEval(
        name="Reason clarity",
        evaluation_params=[SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT],
        evaluation_steps=steps,
        model=model,
        async_mode=True,
    )
    case = LLMTestCase(input=question, actual_output=item.reasons_text)
    await clarity.a_measure(case, _show_indicator=False)
    scores["reason_clarity"] = float(clarity.score or 0.0)
    comments["reason_clarity"] = str(clarity.reason or "")[:500]
    if item.context:
        faithfulness = FaithfulnessMetric(model=model, include_reason=True, async_mode=True)
        case = LLMTestCase(
            input=question, actual_output=item.reasons_text, retrieval_context=item.context
        )
        await faithfulness.a_measure(case, _show_indicator=False)
        scores["faithfulness"] = float(faithfulness.score or 0.0)
        comments["faithfulness"] = str(faithfulness.reason or "")[:500]
    return scores, comments


def _label_items(labels: dict[str, dict[str, Any]]) -> list[tuple[JudgeItem, dict[str, Any]]]:
    out: list[tuple[JudgeItem, dict[str, Any]]] = []
    for key, label in labels.items():
        out.append(
            (
                JudgeItem(
                    key=f"label:{key}",
                    route=str(label.get("route", "needs_review")),
                    reasons=[str(r) for r in label.get("reasons", [])],
                    context=[str(c) for c in label.get("context", [])],
                ),
                label,
            )
        )
    return out


def agreement(
    judged: dict[str, dict[str, float]], labels: list[tuple[JudgeItem, dict[str, Any]]]
) -> dict[str, Any]:
    clarity_hits = clarity_total = faith_hits = faith_total = 0
    errors: list[float] = []
    for item, label in labels:
        scores = judged.get(item.key, {})
        if "reason_clarity" in scores and "reason_clarity" in label:
            clarity_total += 1
            error = abs(scores["reason_clarity"] - float(label["reason_clarity"]))
            errors.append(error)
            clarity_hits += int(error <= AGREEMENT_MARGIN)
        if "faithfulness" in scores and "faithful" in label:
            faith_total += 1
            faith_hits += int((scores["faithfulness"] >= 0.5) == bool(label["faithful"]))
    matched = max(clarity_total, faith_total)
    return {
        "labels": len(labels),
        "reason_clarity": clarity_hits / clarity_total if clarity_total else None,
        "reason_clarity_mae": sum(errors) / len(errors) if errors else None,
        "faithfulness": faith_hits / faith_total if faith_total else None,
        "calibrated": matched >= MIN_LABELS,
    }


async def judge_run(
    observations: list[CaseObservation],
    *,
    provider_under_test: str,
    labels: dict[str, dict[str, Any]],
    concurrency: int = 4,
) -> JudgeReport:
    os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"
    os.environ.setdefault("DEEPEVAL_DISABLE_PROGRESS_BAR", "1")
    try:
        model, provider, model_id = build_judge_model(provider_under_test)
    except ImportError:
        return JudgeReport(ran=False, skipped="DeepEval is not installed (requirements-judge.txt)")
    steps = clarity_steps()
    report = JudgeReport(ran=True, provider=provider, model=model_id)
    items = [i for o in observations if (i := item_for(o)) is not None]
    labelled = _label_items(labels)
    semaphore = asyncio.Semaphore(concurrency)

    async def run(item: JudgeItem) -> None:
        async with semaphore:
            try:
                scores, comments = await _judge_one(item, model, steps)
            except Exception as error:
                log.warning("judge failed on %s: %s", item.key, type(error).__name__)
                return
            report.scores[item.key] = scores
            report.comments[item.key] = comments

    await asyncio.gather(*(run(i) for i in [*items, *(i for i, _ in labelled)]))
    if not report.scores and (items or labelled):
        # Every call failed: most often no credentials for the judge's provider. Say so,
        # rather than reporting a judge that ran and scored nothing.
        return JudgeReport(
            ran=False,
            provider=provider,
            model=model_id,
            skipped=f"every judge call to {provider} failed (credentials?); see the log",
        )
    report.agreement = agreement(report.scores, labelled)
    return report


def post_scores(langfuse: Any, report: JudgeReport, trace_ids: dict[str, list[str]]) -> int:
    """Write judged scores to Langfuse: on the experiment item's trace and the case's trace."""
    if langfuse is None or not report.ran:
        return 0
    posted = 0
    for key, scores in report.scores.items():
        for trace_id in trace_ids.get(key, []):
            for name, value in scores.items():
                langfuse.create_score(
                    trace_id=trace_id,
                    name=f"judge.{name}",
                    value=float(value),
                    data_type="NUMERIC",
                    comment=mask(report.comments.get(key, {}).get(name, ""))[:500],
                    metadata={"judge_model": report.model, "judge_provider": report.provider},
                )
                posted += 1
    return posted


__all__ = ["JudgeItem", "JudgeReport", "agreement", "item_for", "judge_run", "post_scores"]
