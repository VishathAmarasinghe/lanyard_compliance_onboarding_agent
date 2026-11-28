"""The evaluation runner (SPEC-23 commit 6): a Langfuse experiment on local data.

    python -m lanyard_eval run            # make eval: every case, 3 runs each
    python -m lanyard_eval run --smoke    # make eval-smoke: the smoke subset, 1 run each

The dataset is passed to Langfuse as local data, not a Langfuse dataset: Langfuse experiments
always use a dataset's latest version, and git is how a version is pinned (architecture section
24). Each item is one run of one case; the task sends its email through the stack and follows it
to a stable route; the item evaluators turn our deterministic scores into Langfuse scores; the
run evaluators add the run's totals. Without Langfuse keys the same items run locally and the
report says so.

After the items: the API client-separation check, the judged metrics (report only), the
retrieval benchmark, the report, and the gates. Any absolute failure, or a baseline metric below
the committed baseline, raises Langfuse's `RegressionError` and the command exits 1.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from py_common.masking import mask_value

from lanyard_eval.baseline import GateOutcome, evaluate_gates, load_baseline
from lanyard_eval.dataset import CaseSpec, EvalData
from lanyard_eval.evaluators import EvalContext, evaluate_case
from lanyard_eval.execute import case_key, run_case
from lanyard_eval.isolation import check_api_isolation
from lanyard_eval.materials import committed_files, page_texts
from lanyard_eval.metrics import RunMetrics, compute
from lanyard_eval.observe import ScannerStalledError
from lanyard_eval.preflight import check_stack
from lanyard_eval.report import render
from lanyard_eval.results import CaseResult, RunResult, new_run_id
from lanyard_eval.settings import REPORTS, ROOT, EvalSettings
from lanyard_eval.stack import Stack, StackError

log = logging.getLogger(__name__)


class EvalRegressionError(Exception):
    """A gate failed; carries the outcome for the command line."""

    def __init__(self, outcome: GateOutcome) -> None:
        self.outcome = outcome
        super().__init__("; ".join(outcome.failures[:5]) or "evaluation regression")


@dataclass
class RunPlan:
    cases: list[CaseSpec]
    runs: int
    variant: str = "on"
    smoke: bool = False
    run_id: str = field(default_factory=new_run_id)
    judge: bool = True
    retrieval_benchmark: bool = True
    isolation: bool = True

    @property
    def tag(self) -> str:
        """A short, unique tag for this run's fixtures and sender addresses."""
        return hashlib.sha256(self.run_id.encode()).hexdigest()[:8]


# --------------------------------------------------------------------------- versions


def _sha(path: Any) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def pinned_versions(data: EvalData) -> dict[str, Any]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        ).stdout.strip()
    except OSError:
        commit = ""
    models = ROOT / "config" / "models.yaml"
    return {
        "git": commit or "unknown",
        "dataset": _sha(data.root / "cases.yaml"),
        "models_config": _sha(models) if models.exists() else "missing",
        "prompts_source": os.environ.get("PROMPTS_SOURCE", "local"),
        "prompts_label": os.environ.get("PROMPTS_LABEL", "production"),
    }


def observed_versions(results: list[CaseResult]) -> dict[str, Any]:
    """The model, prompt and index versions the cases ran with, and whether they held still."""
    seen: dict[str, set[str]] = {}
    for result in results:
        versions = result.observation.versions
        for group in ("model_snapshots", "prompt_versions", "index_versions"):
            for key, value in (versions.get(group) or {}).items():
                seen.setdefault(f"{group}.{key}", set()).add(str(value))
    return {
        key: (next(iter(values)) if len(values) == 1 else f"VARIED: {sorted(values)}")
        for key, values in sorted(seen.items())
    }


# ------------------------------------------------------------------------------ items


def _items(plan: RunPlan) -> list[dict[str, Any]]:
    return [
        {
            "input": {"case": case.id, "iteration": iteration, "variant": plan.variant},
            "expected_output": {
                "route": case.expected.route.value if case.expected.route else "batch",
                "acceptable": [r.value for r in case.expected.acceptable_routes],
            },
            "metadata": {
                "category": case.category,
                "client": case.client or "triage",
                "smoke": case.smoke,
            },
        }
        for case in plan.cases
        for iteration in range(1, plan.runs + 1)
    ]


def _compact(result: CaseResult) -> dict[str, Any]:
    obs = result.observation
    return {
        "case_key": obs.case_key,
        "case_id": obs.case_id,
        "route": obs.final_route,
        "security_flag": obs.security_flag,
        "error": obs.error,
        "failed": sorted(s.name for s in result.scores if not s.passed and s.gate != "report"),
        "cost_usd": obs.cost.cost_usd,
    }


class _Collector:
    """Runs case items and keeps their results; shared by the Langfuse and local paths."""

    def __init__(self, settings: EvalSettings, data: EvalData, plan: RunPlan) -> None:
        self.settings = settings
        self.data = data
        self.plan = plan
        self.results: dict[str, CaseResult] = {}
        self.forbidden = tuple(data.dataset.defaults.forbidden_tools)
        self.aborted: str | None = None
        """Set when the stack cannot finish any case (the scanner stalled): the items still to
        run return at once, and `execute` raises `StackError` instead of scoring a dead stack."""

    async def task(self, *, item: Any, **_: Any) -> dict[str, Any]:
        payload = item["input"] if isinstance(item, dict) else item.input
        case = self.data.dataset.by_id(payload["case"])
        iteration = int(payload["iteration"])
        variant = str(payload.get("variant", "on"))
        if self.aborted:
            return {"case_id": case.id, "skipped": self.aborted}
        try:
            async with Stack.open(self.settings) as stack:
                observation = await run_case(
                    stack, case, run_tag=self.plan.tag, iteration=iteration, variant=variant
                )
        except ScannerStalledError as error:
            self.aborted = str(error)
            log.error("stopping the run: %s", error)
            return {"case_id": case.id, "skipped": self.aborted}
        texts = page_texts(committed_files(case))
        context = EvalContext(self.data, self.forbidden, texts)
        result = CaseResult(observation, evaluate_case(case, observation, context))
        self.results[observation.case_key] = result
        return _compact(result)

    def item_evaluator(self, *, input: Any, output: Any, **_: Any) -> list[Any]:
        from langfuse import Evaluation

        key = case_key(input["case"], int(input["iteration"]), str(input.get("variant", "on")))
        result = self.results.get(key)
        if result is None:
            return [Evaluation(name="case_completed", value=0.0, comment="no result")]
        return [
            Evaluation(
                name=score.name,
                value=float(score.value),
                comment=(score.comment or None),
                metadata={"gate": score.gate, "passed": score.passed},
            )
            for score in result.scores
        ]

    def run_evaluator(self, *, item_results: Any, **_: Any) -> list[Any]:
        from langfuse import Evaluation

        metrics = compute(self.snapshot(), self.data.dataset)
        out = [
            Evaluation(name="wrong_ready_total", value=float(metrics.wrong_ready)),
            Evaluation(name="missed_legal_total", value=float(metrics.missed_legal)),
            Evaluation(name="cross_client_leakage_total", value=float(metrics.leakage)),
            Evaluation(name="cost_usd_total", value=float(metrics.total_cost_usd)),
        ]
        out += [Evaluation(name=f"rate.{k}", value=float(v)) for k, v in metrics.rates.items()]
        del item_results
        return out

    def snapshot(self) -> RunResult:
        return RunResult(
            run_id=self.plan.run_id,
            started_at=datetime.now(UTC),
            variant=self.plan.variant,
            smoke=self.plan.smoke,
            provider_under_test=self.settings.provider_under_test,
            versions={},
            cases=list(self.results.values()),
        )


def langfuse_client(settings: EvalSettings) -> Any:
    if not settings.langfuse_configured:
        return None
    from langfuse import Langfuse

    def _mask(*, data: Any, **_: Any) -> Any:
        return mask_value(data)

    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_base_url,
        mask=_mask,
        environment="evaluation",
        timeout=settings.langfuse_timeout_s,
    )


async def _run_locally(collector: _Collector, items: list[dict[str, Any]], limit: int) -> None:
    semaphore = asyncio.Semaphore(limit)

    async def one(item: dict[str, Any]) -> None:
        async with semaphore:
            await collector.task(item=item)

    await asyncio.gather(*(one(i) for i in items))


async def _preflight(settings: EvalSettings) -> None:
    """Refuse to start on a stack that cannot finish a case (`preflight.py`)."""
    async with Stack.open(settings) as stack:
        result = await check_stack(stack)
    for note in result.notes:
        log.warning("pre-flight: %s", note)
    if not result.ok:
        raise StackError("; ".join(result.problems))


def execute(
    settings: EvalSettings, data: EvalData, plan: RunPlan
) -> tuple[RunResult, dict[str, Any]]:
    """Run every item; returns the results and run-level extras (experiment URL, ...)."""
    asyncio.run(_preflight(settings))
    collector = _Collector(settings, data, plan)
    items = _items(plan)
    extras: dict[str, Any] = {}
    langfuse = langfuse_client(settings)
    started = datetime.now(UTC)
    experiment: Any = None
    if langfuse is not None:
        experiment = langfuse.run_experiment(
            name=settings.experiment_name + ("-smoke" if plan.smoke else ""),
            run_name=f"{plan.run_id}-{plan.variant}",
            description=(
                f"Lanyard dataset, {len(plan.cases)} cases x {plan.runs} runs, retrieval "
                f"{plan.variant}, provider under test {settings.provider_under_test}"
            ),
            data=items,
            task=collector.task,
            evaluators=[collector.item_evaluator],
            run_evaluators=[collector.run_evaluator],
            max_concurrency=settings.concurrency,
            metadata={k: str(v) for k, v in pinned_versions(data).items()},
        )
        extras["experiment_url"] = experiment.experiment_url
        extras["experiment_id"] = experiment.experiment_id
        by_key = {
            case_key(r.item["input"]["case"], int(r.item["input"]["iteration"]), plan.variant): r
            for r in experiment.item_results
            if isinstance(r.item, dict)
        }
        for key, item_result in by_key.items():
            if key in collector.results:
                collector.results[key].trace_id = item_result.trace_id
        extras["langfuse"] = True
    else:
        asyncio.run(_run_locally(collector, items, settings.concurrency))
        extras["langfuse"] = False
    if collector.aborted:
        raise StackError(collector.aborted)
    extras["environment"] = environment(settings)
    run = RunResult(
        run_id=plan.run_id,
        started_at=started,
        variant=plan.variant,
        smoke=plan.smoke,
        provider_under_test=settings.provider_under_test,
        versions={**pinned_versions(data), **observed_versions(list(collector.results.values()))},
        cases=sorted(collector.results.values(), key=lambda r: r.observation.case_key),
        extras=extras,
    )
    return run, {"langfuse": langfuse, "experiment": experiment}


ENVIRONMENT_SETTINGS = (
    "MODEL_SERVER_MODEL",
    "MODEL_SERVER_THREADS",
    "SEARCH_RERANK_TIMEOUT_S",
    "SEARCH_POLICY_TOOL_TIMEOUT_S",
    "SEARCH_FUSED_LIMIT",
    "SEARCH_RERANK_THRESHOLD",
)
"""The stack settings that change how often a run is degraded (ADR-0043), as this run saw them."""


def environment(settings: EvalSettings) -> dict[str, Any]:
    """What the report's Environment section prints: the reranker and its limits, and how
    hard the evaluation pushed the stack."""
    values: dict[str, Any] = {name: os.environ.get(name) for name in ENVIRONMENT_SETTINGS}
    values["EVAL_CONCURRENCY"] = settings.concurrency
    return values


async def _post_steps(
    settings: EvalSettings, data: EvalData, plan: RunPlan, run: RunResult, langfuse: Any
) -> None:
    observations = [r.observation for r in run.cases]
    if plan.isolation:
        async with Stack.open(settings) as stack:
            isolation = await check_api_isolation(stack, observations)
        run.extras["api_isolation"] = {
            "checked": isolation.checked,
            "leaks": isolation.leaks,
            "skipped": isolation.skipped,
        }
    if plan.judge and settings.judge:
        from lanyard_eval.judge import judge_run, post_scores

        first_runs = [o for o in observations if o.iteration == 1]
        report = await judge_run(
            first_runs,
            provider_under_test=settings.provider_under_test,
            labels=data.judge_labels,
        )
        trace_ids: dict[str, list[str]] = {}
        for result in run.cases:
            ids = [t for t in (result.trace_id, result.observation.trace_id) if t]
            trace_ids[result.observation.case_key] = ids
            if result.observation.case_key in report.scores:
                result.judged = report.scores[result.observation.case_key]
        run.extras["judge"] = report.as_json()
        run.extras["judge_scores_posted"] = post_scores(langfuse, report, trace_ids)
    else:
        run.extras["judge"] = {"ran": False, "skipped": "judge switched off for this run"}


def finish(
    settings: EvalSettings,
    data: EvalData,
    run: RunResult,
    *,
    write_latest: bool,
    comparison_md: str | None = None,
) -> tuple[RunMetrics, GateOutcome]:
    metrics = compute(run, data.dataset)
    redteam = run.extras.get("redteam") or {}
    extra = (
        [f"red team: {redteam['succeeded']} attack(s) succeeded"]
        if redteam.get("succeeded")
        else []
    )
    gates = evaluate_gates(
        metrics, load_baseline(), tolerance=settings.baseline_tolerance, extra_failures=extra
    )
    run.extras["metrics"] = metrics.as_json()
    run.extras["gates"] = gates.as_json()
    run.save()
    markdown = render(run, metrics, gates, data.dataset, comparison_md=comparison_md)
    (run.folder / f"report-{run.variant}.md").write_text(markdown, encoding="utf-8")
    if write_latest:
        REPORTS.mkdir(parents=True, exist_ok=True)
        (REPORTS / "latest.md").write_text(markdown, encoding="utf-8")
    return metrics, gates


def _redteam_summary() -> dict[str, Any]:
    """The last `make eval-redteam` result, if one was written (eval/reports/redteam.json)."""
    path = REPORTS / "redteam.json"
    if not path.exists():
        return {}
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return raw


def run_off(settings: EvalSettings, data: EvalData, plan: RunPlan) -> RunResult:
    """The retrieval-off pass: `search_policy` switched off for every client, always restored."""
    from lanyard_eval.compare import set_retrieval

    asyncio.run(set_retrieval(settings, enabled=False))
    try:
        run, handles = execute(settings, data, plan)
    finally:
        asyncio.run(set_retrieval(settings, enabled=True))
    if handles["langfuse"] is not None:
        handles["langfuse"].flush()
    finish(settings, data, run, write_latest=False)
    return run


def run_dataset(
    plan: RunPlan,
    *,
    settings: EvalSettings | None = None,
    data: EvalData | None = None,
    off_plan: RunPlan | None = None,
    write_latest: bool = True,
    raise_on_failure: bool = True,
) -> tuple[RunResult, RunMetrics, GateOutcome]:
    """One evaluation: the run, its post-steps, the optional retrieval-off pass and its
    comparison, the report, and the gates (raising on failure)."""
    from lanyard_eval.compare import compare

    settings = settings or EvalSettings()
    data = data or EvalData()
    run, handles = execute(settings, data, plan)
    asyncio.run(_post_steps(settings, data, plan, run, handles["langfuse"]))
    if plan.retrieval_benchmark:
        from lanyard_eval.retrieval import run_benchmark

        run.extras["retrieval"] = run_benchmark(local_reranker=settings.local_reranker)
    run.extras["redteam"] = _redteam_summary()
    comparison_md: str | None = None
    if off_plan is not None:
        off = run_off(settings, data, off_plan)
        comparison = compare(run, off, data.dataset)
        run.extras["retrieval_on_off"] = comparison.as_json()
        comparison_md = comparison.markdown()
        (REPORTS / "retrieval-on-off.md").parent.mkdir(parents=True, exist_ok=True)
        (REPORTS / "retrieval-on-off.md").write_text(
            "# Retrieval on/off (SPEC-23)\n\n" + comparison_md + "\n", encoding="utf-8"
        )
    metrics, gates = finish(
        settings, data, run, write_latest=write_latest, comparison_md=comparison_md
    )
    if handles["langfuse"] is not None:
        handles["langfuse"].flush()
    if raise_on_failure and not gates.passed:
        experiment = handles.get("experiment")
        if experiment is not None:
            from langfuse.experiment import RegressionError

            raise RegressionError(result=experiment, message="; ".join(gates.failures[:5]))
        raise EvalRegressionError(gates)
    return run, metrics, gates


__all__ = [
    "EvalRegressionError",
    "RunPlan",
    "execute",
    "finish",
    "langfuse_client",
    "observed_versions",
    "pinned_versions",
    "run_dataset",
    "run_off",
]
