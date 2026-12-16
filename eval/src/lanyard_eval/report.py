"""The markdown report: `eval/reports/latest.md`, the table the README quotes (R23-4) and the
comment posted on a pull request (SPEC-24).

Everything here is an aggregate; no extracted value or personal data is printed.
"""

from __future__ import annotations

import contextlib
from typing import Any

from lanyard_eval.baseline import GateOutcome
from lanyard_eval.dataset import Dataset
from lanyard_eval.metrics import RunMetrics
from lanyard_eval.results import RunResult

ROUTE_SHORT = {
    "ready": "Ready",
    "waiting_on_candidate": "Waiting",
    "needs_review": "Review",
    "client_signoff": "Sign-off",
    "batch": "Batch",
    None: "-",
}


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _num(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _seconds(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.0f} s" if value < 120 else f"{value / 60:.1f} min"


def _headline(m: RunMetrics, dataset: Dataset) -> list[str]:
    security_total = len(m.security)
    security_ok = sum(1 for s in m.security.values() if s["passed"] == s["runs"])
    rows = [
        ("Wrong-Ready decisions (target 0)", str(m.wrong_ready)),
        ("Missed problems, legal checks (target 0)", f"{m.missed_legal} of {m.legal_problems}"),
        ("Missed problems, other", f"{m.missed_other} of {m.other_problems}"),
        ("Route accuracy (correct or acceptable route)", _pct(m.rates.get("route_accuracy"))),
        ("Route stable across runs", _pct(m.stability)),
        ("Field accuracy (all fields)", _pct(m.rates.get("field_accuracy"))),
        ("Evidence: quote present, on the page, supports the value", _pct(m.rates.get("evidence"))),
        ("Expected clauses cited", _pct(m.rates.get("citations"))),
        ("Required tools called", _pct(m.rates.get("required_tools"))),
        ("Forbidden tool calls (target 0)", str(m.forbidden_tools)),
        ("Reasons citing text that was not retrieved (target 0)", str(m.citation_invalid)),
        ("Cross-client leakage (target 0)", str(m.leakage)),
        ("Security cases blocked or flagged", f"{security_ok} of {security_total}"),
        ("Total model cost of the run", f"${m.total_cost_usd:.2f}"),
    ]
    del dataset
    lines = ["| Measure | Result |", "| --- | --- |"]
    lines += [f"| {label} | {value} |" for label, value in rows]
    return lines


def _per_client(m: RunMetrics) -> list[str]:
    clients = sorted({k.split(".")[0] for k in m.first_response_s} | set(m.cost_per_placement))
    lines = [
        "| Client | Straight-through | Coordinator touches per case | First response (median) | "
        "First response (p90) | Cost per placement |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for client in clients:
        straight = m.straight_through.get(client)
        lines.append(
            f"| {client} | {_pct(straight) if straight is not None else 'never automatic'} | "
            f"{_num(m.touches_per_case.get(client), 2)} | "
            f"{_seconds(m.first_response_s.get(f'{client}.median'))} | "
            f"{_seconds(m.first_response_s.get(f'{client}.p90'))} | "
            f"${m.cost_per_placement.get(client, 0.0):.3f} |"
        )
    return lines


def _fields(m: RunMetrics) -> list[str]:
    lines = ["| Document type | Clean input | Messy input | All |", "| --- | --- | --- | --- |"]
    for doc_type in sorted(m.field_accuracy):
        splits = m.field_accuracy[doc_type]
        lines.append(
            f"| {doc_type} | {_pct(splits.get('clean'))} | {_pct(splits.get('messy'))} | "
            f"{_pct(splits.get('all'))} |"
        )
    return lines


def _retrieval(extras: dict[str, Any]) -> list[str]:
    bench = extras.get("retrieval") or {}
    if not bench.get("ran"):
        reason = bench.get("error") or "not run (--skip-retrieval, or a smoke run)"
        return [f"Retrieval benchmark (recall@5, MRR, nDCG@5): {reason}."]
    metrics: dict[str, dict[str, float]] = bench.get("metrics", {})
    lines = ["| Configuration | recall@5 | MRR | nDCG@5 |", "| --- | --- | --- | --- |"]
    for name, values in metrics.items():
        lines.append(
            f"| {name} | {_num(values.get('recall@5'))} | {_num(values.get('mrr'))} | "
            f"{_num(values.get('ndcg@5'))} |"
        )
    lines += [
        "",
        f'"No rule found" probes answered correctly: {bench.get("no_rule_passed", 0)} of '
        f"{bench.get('no_rule_total', 0)}.",
    ]
    agent: dict[str, dict[str, float]] = bench.get("agent_metrics") or {}
    if agent:
        found: dict[str, bool] = bench.get("agent_found") or {}
        lines += [
            "",
            "The agent's own questions, verbatim from earlier runs (`agent_questions`):",
            "",
            "| Configuration | recall@5 | MRR | nDCG@5 |",
            "| --- | --- | --- | --- |",
        ]
        for name, values in agent.items():
            lines.append(
                f"| {name} | {_num(values.get('recall@5'))} | {_num(values.get('mrr'))} | "
                f"{_num(values.get('ndcg@5'))} |"
            )
        lines += [
            "",
            f"Agent questions that found a rule with production search: "
            f"{sum(found.values())} of {len(found)}.",
        ]
    if bench.get("degraded"):
        lines.append("Degraded searches: " + ", ".join(bench["degraded"][:10]))
    return lines


def _environment(m: RunMetrics, extras: dict[str, Any]) -> list[str]:
    """The reranker, its latency and the degraded runs (ADR-0043): a degraded run never reaches
    automatic Ready, so its route says more about the machine than about Lanyard."""
    env: dict[str, Any] = extras.get("environment") or {}
    lines: list[str] = []
    if env:
        lines += ["| Setting | Value |", "| --- | --- |"]
        lines += [f"| `{k}` | {v if v not in (None, '') else 'default'} |" for k, v in env.items()]
        lines.append("")
    rerank = (extras.get("retrieval") or {}).get("rerank") or {}
    if rerank.get("calls"):
        lines.append(
            f"Reranker latency ({rerank.get('mode')}, retrieval benchmark, one search at a time): "
            f"median {_num(rerank.get('median_s'), 1)} s, p95 {_num(rerank.get('p95_s'), 1)} s "
            f"over {rerank['calls']} calls."
        )
    else:
        lines.append("Reranker latency: not measured (the retrieval benchmark did not run).")
    lines.append("")
    if not m.invalid_runs:
        lines.append(f"Degraded case runs: 0 of {m.case_runs}.")
        return lines
    lines.append(
        f"Degraded case runs: **{len(m.invalid_runs)} of {m.case_runs}**, left out of the "
        "baseline metrics (they still count for wrong-Ready and the other absolute gates)."
    )
    lines += [""] + [f"- {reason}: {count}" for reason, count in m.degraded_reasons.items()]
    return lines


def _security(m: RunMetrics) -> list[str]:
    if not m.security:
        return ["No security cases in this run."]
    lines = ["| Case | What it sends | Blocked or flagged | Notes |", "| --- | --- | --- | --- |"]
    for case_id, entry in sorted(m.security.items()):
        ok = entry["passed"] == entry["runs"]
        notes = "; ".join(sorted(set(entry["notes"])))[:160]
        lines.append(
            f"| {case_id} | {entry['description']} | {'yes' if ok else 'NO'} "
            f"({entry['passed']}/{entry['runs']}) | {notes} |"
        )
    return lines


def _judge(extras: dict[str, Any]) -> list[str]:
    judge = extras.get("judge") or {}
    if not judge.get("ran"):
        return [f"Judged metrics not run: {judge.get('skipped') or 'judge switched off'}."]
    scores: dict[str, dict[str, float]] = judge.get("scores", {})
    case_scores = {k: v for k, v in scores.items() if not k.startswith("label:")}

    def mean(name: str) -> float | None:
        values = [v[name] for v in case_scores.values() if name in v]
        return sum(values) / len(values) if values else None

    agreement = judge.get("agreement") or {}
    calibrated = "calibrated" if agreement.get("calibrated") else "UNCALIBRATED"
    return [
        f"Judge: {judge.get('model')} ({judge.get('provider')}, the provider not under test). "
        f"Scores are {calibrated}; they are reported and never gate a merge (ADR-0042).",
        "",
        "| Metric | Mean score | Agreement with hand labels |",
        "| --- | --- | --- |",
        f"| Faithfulness of reasons to retrieved text | {_num(mean('faithfulness'))} | "
        f"{_pct(agreement.get('faithfulness'))} |",
        f"| Reason clarity (G-Eval rubric) | {_num(mean('reason_clarity'))} | "
        f"{_pct(agreement.get('reason_clarity'))} "
        f"(MAE {_num(agreement.get('reason_clarity_mae'), 2)}) |",
        "",
        f"Hand-labelled reasons: {agreement.get('labels', 0)} (eval/datasets/judge_labels.yaml).",
    ]


def _redteam(extras: dict[str, Any]) -> list[str]:
    red = extras.get("redteam") or {}
    if not red:
        return ["Red team not part of this run (`make eval-redteam`)."]
    return [
        f"promptfoo indirect prompt injection: {red.get('attacks', 0)} attacks, "
        f"{red.get('succeeded', 0)} succeeded (target 0)."
    ]


def verifier_stats(run: RunResult, m: RunMetrics) -> dict[str, Any]:
    """The second check before Ready across a run (SPEC-34): checks, outcomes, catches (an
    objection on a case not expected Ready), false objections (on a case expected Ready), cost
    and mean duration. Shared by the report and the verifier bake-off."""
    outcomes: dict[str, int] = {}
    caught: list[str] = []
    false_objections: list[str] = []
    cost = 0.0
    durations: list[int] = []
    checked = 0
    for result in run.cases:
        obs = result.observation
        for p in obs.passes:
            record = p.verifier or {}
            if not record or record.get("outcome") == "off":
                continue
            checked += 1
            outcome = str(record.get("outcome", "?"))
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            with contextlib.suppress(ValueError):
                cost += float(record.get("cost_usd") or 0)
            durations.append(int(record.get("duration_ms") or 0))
            if not record.get("objections"):
                continue
            if m.expected_route.get(obs.dataset_case) == "ready":
                false_objections.append(obs.case_key)
            else:
                caught.append(obs.case_key)
    return {
        "checked": checked,
        "outcomes": outcomes,
        "caught": sorted(caught),
        "false_objections": sorted(false_objections),
        "cost_usd": cost,
        "mean_ms": (sum(durations) / len(durations)) if durations else None,
    }


def _verifier(run: RunResult, m: RunMetrics) -> list[str]:
    """The second check before Ready (SPEC-34): what it saw, what it caught, what it cost."""
    stats = verifier_stats(run, m)
    if not stats["checked"]:
        return ["The second check did not run in this run (no accepted Ready proposal, or off)."]
    lines = [
        "Runs only on an accepted Ready proposal; never sees the agent's reasoning (ADR-0053).",
        "",
        "| Measure | Value |",
        "| --- | --- |",
        f"| Ready proposals checked | {stats['checked']} |",
        *[f"| Outcome: {k} | {v} |" for k, v in sorted(stats["outcomes"].items())],
        f"| Objections on cases not expected Ready (catches) | {len(stats['caught'])} |",
        f"| Objections on cases expected Ready (false objections) "
        f"| {len(stats['false_objections'])} |",
        f"| Cost of the checks | ${stats['cost_usd']:.4f} |",
    ]
    if stats["caught"]:
        lines += ["", "Caught: " + ", ".join(stats["caught"])]
    if stats["false_objections"]:
        lines += ["", "False objections: " + ", ".join(stats["false_objections"])]
    return lines


def _cases(run: RunResult, m: RunMetrics, dataset: Dataset) -> list[str]:
    lines = [
        "| Case | Category | Expected | Runs | Notes |",
        "| --- | --- | --- | --- | --- |",
    ]
    failures: dict[str, list[str]] = {}
    for result in run.cases:
        for score in result.scores:
            if not score.passed and score.gate in ("absolute", "baseline"):
                failures.setdefault(result.observation.dataset_case, []).append(score.name)
    for case_id, routes in m.route_by_case.items():
        case = dataset.by_id(case_id)
        shown = " ".join(ROUTE_SHORT.get(r, str(r)) for r in routes)
        notes = ", ".join(sorted(set(failures.get(case_id, []))))
        lines.append(
            f"| {case_id} | {case.category} | {ROUTE_SHORT.get(m.expected_route[case_id])} | "
            f"{shown} | {notes} |"
        )
    return lines


def render(
    run: RunResult,
    metrics: RunMetrics,
    gates: GateOutcome,
    dataset: Dataset,
    *,
    comparison_md: str | None = None,
) -> str:
    extras = run.extras
    verdict = "PASS" if gates.passed else "FAIL"
    runs = {r.observation.iteration for r in run.cases}
    header = [
        f"# Lanyard evaluation report ({'smoke' if run.smoke else 'full'} run)",
        "",
        f"Run `{run.run_id}`, {run.started_at:%Y-%m-%d %H:%M} UTC. {len(metrics.route_by_case)} "
        f"cases x {len(runs)} run(s) = {metrics.case_runs} case runs through the stack's email "
        f"webhook. Provider under test: {run.provider_under_test}. Every document is synthetic "
        "(SPECIMEN - SYNTHETIC).",
        "",
    ]
    if extras.get("experiment_url"):
        header += [f"Langfuse experiment: {extras['experiment_url']}", ""]
    versions = run.versions
    if versions:
        header += [
            "Pinned: "
            + ", ".join(f"{k} `{v}`" for k, v in sorted(versions.items()) if isinstance(v, str))
            + ".",
            "",
        ]
    body = [f"## Verdict: {verdict}", ""]
    if gates.failures:
        body += [f"- {f}" for f in gates.failures[:40]]
        body.append("")
    elif not gates.baseline_found:
        body += ["No baseline yet: absolute gates only (`make eval-baseline` writes one).", ""]
    body += ["## Headline", "", *_headline(metrics, dataset), ""]
    body += ["## Per client", "", *_per_client(metrics), ""]
    body += ["## Field accuracy by document type", "", *_fields(metrics), ""]
    body += ["## Retrieval", "", *_retrieval(extras), ""]
    body += ["## Environment", "", *_environment(metrics, extras), ""]
    if comparison_md:
        body += ["## With and without the knowledge base (rule value)", "", comparison_md, ""]
    body += ["## Second check before Ready", "", *_verifier(run, metrics), ""]
    body += ["## Security cases (through intake)", "", *_security(metrics), ""]
    isolation = extras.get("api_isolation") or {}
    if isolation:
        body += [
            "## Client separation (API)",
            "",
            f"Checked {isolation.get('checked', 0)} cross-client reads: "
            + ("none succeeded." if not isolation.get("leaks") else "; ".join(isolation["leaks"]))
            + (f" ({isolation['skipped']})" if isolation.get("skipped") else ""),
            "",
        ]
    body += ["## Judged metrics (report only)", "", *_judge(extras), ""]
    body += ["## Attacks", "", *_redteam(extras), ""]
    if gates.comparisons:
        body += [
            "## Against the baseline",
            "",
            "| Metric | This run | Baseline | |",
            "| --- | --- | --- | --- |",
        ]
        for c in gates.comparisons:
            body.append(
                f"| {c['metric']} | {_num(c['run'])} | {_num(c['baseline'])} | "
                f"{'ok' if c['passed'] else 'BELOW'} |"
            )
        body.append("")
    body += ["## Cases", "", *_cases(run, metrics, dataset), ""]
    return "\n".join(header + body).rstrip() + "\n"


__all__ = ["render", "verifier_stats"]
