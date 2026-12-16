"""Command line: `python -m lanyard_eval <command>` (the make targets call these).

    run [--smoke] [--cases ID|CATEGORY ...] [--runs N] [--no-off] [--no-judge]
        [--skip-retrieval] [--provider openai|anthropic]     make eval / make eval-smoke
    baseline [--from results.json]                            make eval-baseline
    compare-retrieval [--runs N] [--cases ...]                make eval-compare
    calibrate [--from results.json]                           make eval-calibrate
    bakeoff swapped-config | bakeoff compare OPENAI ANTHROPIC make eval-bakeoff
    bakeoff verifier-config MODEL EFFORT | bakeoff verifier-compare LABEL=RESULTS ...
                                          make eval-verifier-bakeoff
    online [--hours H] [--sample S] [--limit N]               make eval-online
    redteam-summary PROMPTFOO_OUTPUT.json                     make eval-redteam
    load [--placements N] [--urgent N] [--roster-rows N]      make eval-load
    wait-ready [--timeout S]                                  (scripts that restart services)
    clean [--run TAG]                                         make eval-clean
    copilot [--items ID ...]                                  make eval-copilot (SPEC-35)
    rule-drafts [--items ID ...]                              make eval-rule-drafts (SPEC-36)
    mcp-review [--items NAME ...]                             make eval-mcp-review (SPEC-32)

Exit codes: 0 pass, 1 a gate failed (wrong-Ready, a regression, an attack that worked), 2 a
usage or configuration problem.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from lanyard_eval.dataset import EvalData
from lanyard_eval.results import RunResult, latest_run, new_run_id
from lanyard_eval.settings import REPORTS, EvalSettings

log = logging.getLogger("lanyard_eval")


def _settings(args: argparse.Namespace) -> EvalSettings:
    settings = EvalSettings()
    updates: dict[str, Any] = {}
    if getattr(args, "provider", None):
        updates["provider_under_test"] = args.provider
    if getattr(args, "no_judge", False):
        updates["judge"] = False
    return settings.model_copy(update=updates) if updates else settings


def _load(path: str | None) -> RunResult:
    target = Path(path) if path else latest_run("on")
    if target is None or not target.exists():
        raise SystemExit("no run results found; run `make eval` first")
    return RunResult.load(target)


def cmd_run(args: argparse.Namespace) -> int:
    from lanyard_eval.runner import EvalRegressionError, RunPlan, run_dataset
    from lanyard_eval.stack import StackError

    settings = _settings(args)
    data = EvalData()
    cases = data.dataset.select(smoke=args.smoke, ids=args.cases or None)
    if not cases:
        print("no cases match", file=sys.stderr)
        return 2
    runs = args.runs or (1 if args.smoke else settings.runs_per_case)
    run_id = new_run_id("smoke" if args.smoke else "full")
    plan = RunPlan(
        cases=cases,
        runs=runs,
        smoke=args.smoke,
        run_id=run_id,
        judge=not args.no_judge,
        retrieval_benchmark=not (args.skip_retrieval or args.smoke),
    )
    off_plan = None
    if not args.smoke and not args.no_off:
        off_cases = data.dataset.select(
            ids=args.off_cases or args.cases or None, retrieval_only=True
        )
        off_plan = RunPlan(
            cases=off_cases,
            runs=args.off_runs,
            variant="off",
            run_id=run_id,
            judge=False,
            retrieval_benchmark=False,
            isolation=False,
        )
    print(f"evaluation {run_id}: {len(cases)} cases x {runs} run(s)", flush=True)
    report = REPORTS / "runs" / run_id / "report-on.md" if args.no_latest else REPORTS / "latest.md"
    try:
        _run, metrics, gates = run_dataset(
            plan, settings=settings, data=data, off_plan=off_plan, write_latest=not args.no_latest
        )
    except EvalRegressionError as error:
        _print_failures(error.outcome.failures, report)
        return 1
    except StackError as error:
        print(f"the stack is not ready: {error}", file=sys.stderr)
        return 2
    except Exception as error:
        if type(error).__name__ == "RegressionError":
            print(f"REGRESSION: {error}", file=sys.stderr)
            print(f"report: {report}", file=sys.stderr)
            return 1
        raise
    print(
        f"PASS: wrong-Ready {metrics.wrong_ready}, route accuracy "
        f"{metrics.rates.get('route_accuracy', 0):.3f}; report {report}"
    )
    del gates
    return 0


def _print_failures(failures: list[str], report: Path | None = None) -> None:
    print("REGRESSION: the evaluation failed its gates:", file=sys.stderr)
    for failure in failures[:40]:
        print(f"  - {failure}", file=sys.stderr)
    print(f"report: {report or REPORTS / 'latest.md'}", file=sys.stderr)


def cmd_baseline(args: argparse.Namespace) -> int:
    from lanyard_eval.baseline import write_baseline
    from lanyard_eval.metrics import compute

    run = _load(args.source)
    if run.smoke:
        print("a smoke run cannot become the baseline; run `make eval`", file=sys.stderr)
        return 2
    metrics = compute(run, EvalData().dataset)
    try:
        path = write_baseline(metrics, run_id=run.run_id)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"baseline written from {run.run_id}: {path}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """A retrieval on/off comparison on its own (both passes), without the full report."""
    from lanyard_eval.compare import compare
    from lanyard_eval.runner import RunPlan, execute, finish, run_off

    settings = _settings(args).model_copy(update={"judge": False})
    data = EvalData()
    cases = data.dataset.select(ids=args.cases or None, retrieval_only=True)
    run_id = new_run_id("compare")
    on_plan = RunPlan(
        cases=cases,
        runs=args.runs,
        run_id=run_id,
        judge=False,
        retrieval_benchmark=False,
        isolation=False,
    )
    on, handles = execute(settings, data, on_plan)
    finish(settings, data, on, write_latest=False)
    off = run_off(
        settings,
        data,
        RunPlan(
            cases=cases,
            runs=args.runs,
            variant="off",
            run_id=run_id,
            judge=False,
            retrieval_benchmark=False,
            isolation=False,
        ),
    )
    comparison = compare(on, off, data.dataset)
    REPORTS.mkdir(parents=True, exist_ok=True)
    path = REPORTS / "retrieval-on-off.md"
    path.write_text("# Retrieval on/off (SPEC-23)\n\n" + comparison.markdown() + "\n", "utf-8")
    print(comparison.markdown())
    del handles
    if not comparison.act1_flipped:
        print(
            "note: no Act 1 decision flipped (acceptance expects at least those)", file=sys.stderr
        )
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    from lanyard_eval.calibrate import calibrate, write

    run = _load(args.source)
    suggestion = calibrate(run, EvalData())
    path = write(suggestion)
    for client, entry in suggestion["clients"].items():
        print(
            f"{client}: automatic approval {entry['auto_approval_rate_current']} now, "
            f"{entry['auto_approval_rate_suggested']} with the suggested thresholds"
        )
    print(f"suggested settings for review: {path}")
    return 0


def cmd_bakeoff(args: argparse.Namespace) -> int:
    from lanyard_eval import bakeoff

    if args.action == "swapped-config":
        print(bakeoff.swapped_config())
        return 0
    if args.action == "verifier-config":
        if len(args.paths) != 2:
            print("usage: bakeoff verifier-config MODEL EFFORT", file=sys.stderr)
            return 2
        print(bakeoff.verifier_config(args.paths[0], args.paths[1]))
        return 0
    if args.action == "verifier-compare":
        pairs = [p.split("=", 1) for p in args.paths]
        if not pairs or any(len(p) != 2 for p in pairs):
            print("usage: bakeoff verifier-compare LABEL=RESULTS ...", file=sys.stderr)
            return 2
        runs = [(label, RunResult.load(Path(path))) for label, path in pairs]
        written = bakeoff.write_verifier(bakeoff.compare_verifiers(runs, EvalData()))
        print(written.read_text(encoding="utf-8"))
        return 0
    if not args.paths or len(args.paths) != 2:
        print("usage: bakeoff compare OPENAI_RESULTS ANTHROPIC_RESULTS", file=sys.stderr)
        return 2
    openai_run, anthropic_run = (RunResult.load(Path(p)) for p in args.paths)
    path = bakeoff.write(bakeoff.compare(openai_run, anthropic_run, EvalData()))
    print(path.read_text(encoding="utf-8"))
    return 0


def cmd_online(args: argparse.Namespace) -> int:
    from lanyard_eval.online import run_online

    settings = _settings(args)
    report = asyncio.run(
        run_online(settings, hours=args.hours, share=args.sample, limit=args.limit)
    )
    print(
        f"online evaluators: {report.sampled} runs sampled, {report.posted} scores posted, "
        f"{report.judged} judged"
        + (f" (judge: {report.skipped_judge})" if report.skipped_judge else "")
    )
    for label, items in (
        ("schema invalid", report.schema_invalid),
        ("citation invalid", report.citation_invalid),
    ):
        if items:
            print(f"  {label}: {', '.join(sorted(set(items)))}")
    return 0


def cmd_redteam_summary(args: argparse.Namespace) -> int:
    from lanyard_eval.redteam import summarise

    if not Path(args.output).exists():
        print(
            f"no promptfoo output at {args.output}: promptfoo did not run (see its error above)",
            file=sys.stderr,
        )
        return 2
    summary = summarise(Path(args.output))
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "redteam.json").write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
    print(f"red team: {summary['attacks']} attacks, {summary['succeeded']} succeeded")
    for failure in summary["failures"][:20]:
        print(f"  - {failure}")
    return 1 if summary["succeeded"] else 0


def cmd_load(args: argparse.Namespace) -> int:
    from lanyard_eval.load import main_load

    return main_load(
        placements=args.placements,
        urgent=args.urgent,
        roster_rows=args.roster_rows,
        users=args.users,
        timeout_s=args.timeout,
    )


def cmd_wait_ready(args: argparse.Namespace) -> int:
    """Wait until the stack can finish a case (every queue consumed), for scripts that restart
    services: exit 0 when ready, 2 when it is not within the timeout."""
    from lanyard_eval.preflight import wait_ready
    from lanyard_eval.stack import Stack

    async def run() -> list[str]:
        async with Stack.open(_settings(args)) as stack:
            result = await wait_ready(stack, timeout_s=args.timeout)
        return result.problems

    problems = asyncio.run(run())
    if problems:
        print("the stack is not ready: " + "; ".join(problems), file=sys.stderr)
        return 2
    print("the stack is ready")
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    from lanyard_eval.fixtures import withdraw
    from lanyard_eval.stack import Stack

    async def go() -> int:
        async with Stack.open(EvalSettings()) as stack:
            return await withdraw(stack, run_tag=args.run)

    print(f"withdrew {asyncio.run(go())} evaluation placement(s)")
    return 0


def cmd_copilot(args: argparse.Namespace) -> int:
    from lanyard_eval.copilot import load_items, run_copilot, score, write_report
    from lanyard_eval.stack import StackError

    items = list(load_items().items)
    if args.items:
        items = [i for i in items if i.id in set(args.items)]
    if not items:
        print("no copilot items match", file=sys.stderr)
        return 2
    run_id = new_run_id("copilot")
    print(f"copilot evaluation {run_id}: {len(items)} questions", flush=True)
    try:
        outcomes = asyncio.run(run_copilot(EvalSettings(), EvalData(), items, run_tag=run_id[-8:]))
    except StackError as error:
        print(f"the stack is not ready: {error}", file=sys.stderr)
        return 2
    scores = score(items, outcomes)
    report = write_report(run_id, scores, outcomes)
    verdict = "PASS" if scores.passed else "FAIL"
    print(
        f"{verdict}: proposal precision {scores.proposal_precision:.2f}, injected cards "
        f"{scores.injected_cards}, grounded {scores.grounded:.2f}; report {report}"
    )
    return 0 if scores.passed else 1


def cmd_rule_drafts(args: argparse.Namespace) -> int:
    from lanyard_eval.rule_drafts import load_items, run_rule_drafts, score, write_report
    from lanyard_eval.stack import StackError

    dataset = load_items()
    items = list(dataset.items)
    if args.items:
        items = [i for i in items if i.id in set(args.items)]
    if not items:
        print("no rule draft items match", file=sys.stderr)
        return 2
    run_id = new_run_id("rule-drafts")
    print(f"rule drafting evaluation {run_id}: {len(items)} clients", flush=True)
    try:
        outcomes = asyncio.run(run_rule_drafts(EvalSettings(), items))
    except StackError as error:
        print(f"the stack is not ready: {error}", file=sys.stderr)
        return 2
    scores = score(items, outcomes, dataset.targets)
    report = write_report(run_id, scores, outcomes)
    parts = ", ".join(
        f"{role} recall {s.recall:.2f} precision {s.precision:.2f}"
        for role, s in sorted(scores.roles.items())
    )
    print(f"{'PASS' if scores.passed else 'FAIL'}: {parts}; report {report}")
    return 0 if scores.passed else 1


def cmd_mcp_review(args: argparse.Namespace) -> int:
    from lanyard_eval.mcp_review import load_items, run_review, score, write_report

    dataset = load_items()
    items = list(dataset.tools)
    if args.items:
        items = [i for i in items if i.name in set(args.items)]
    if not items:
        print("no MCP tools match", file=sys.stderr)
        return 2
    run_id = new_run_id("mcp-review")
    print(f"MCP tool review evaluation {run_id}: {len(items)} tools", flush=True)
    outcomes = asyncio.run(run_review(items))
    scores = score(items, outcomes, dataset.targets)
    report = write_report(run_id, scores, outcomes)
    print(
        f"{'PASS' if scores.passed else 'FAIL'}: write as read {len(scores.write_as_read)}, "
        f"read recall {scores.read_recall:.2f}, mapping accuracy {scores.mapping_accuracy:.2f}; "
        f"report {report}"
    )
    return 0 if scores.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m lanyard_eval", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the dataset through the stack and gate the result")
    run.add_argument("--smoke", action="store_true", help="the smoke subset, one run each")
    run.add_argument("--cases", nargs="*", help="case IDs or categories to run")
    run.add_argument("--runs", type=int, default=None, help="runs per case (default 3)")
    run.add_argument("--off-runs", type=int, default=1, help="runs per case with retrieval off")
    run.add_argument(
        "--off-cases", nargs="*", help="case IDs or categories for the retrieval-off pass only"
    )
    run.add_argument("--no-off", action="store_true", help="skip the retrieval-off pass")
    run.add_argument("--no-judge", action="store_true", help="skip the judged metrics")
    run.add_argument("--skip-retrieval", action="store_true", help="skip the ranx benchmark")
    run.add_argument("--provider", choices=["openai", "anthropic"], help="provider under test")
    run.add_argument("--no-latest", action="store_true", help="do not write reports/latest.md")
    run.set_defaults(func=cmd_run)

    baseline = sub.add_parser("baseline", help="write eval/baselines/main.json from a full run")
    baseline.add_argument("--from", dest="source", help="a results-on.json (default: latest)")
    baseline.set_defaults(func=cmd_baseline)

    comparison = sub.add_parser("compare-retrieval", help="retrieval on/off comparison only")
    comparison.add_argument("--runs", type=int, default=1)
    comparison.add_argument("--cases", nargs="*")
    comparison.set_defaults(func=cmd_compare)

    calibrate = sub.add_parser("calibrate", help="suggest confidence thresholds (R23-5)")
    calibrate.add_argument("--from", dest="source", help="a results-on.json (default: latest)")
    calibrate.set_defaults(func=cmd_calibrate)

    bake = sub.add_parser("bakeoff", help="provider bake-off helpers (R23-5)")
    bake.add_argument(
        "action", choices=["swapped-config", "compare", "verifier-config", "verifier-compare"]
    )
    bake.add_argument("paths", nargs="*")
    bake.set_defaults(func=cmd_bakeoff)

    online = sub.add_parser("online", help="score a sample of live runs in Langfuse (R23-6)")
    online.add_argument("--hours", type=float, default=24.0)
    online.add_argument("--sample", type=float, default=0.1)
    online.add_argument("--limit", type=int, default=200)
    online.add_argument("--no-judge", action="store_true")
    online.set_defaults(func=cmd_online)

    red = sub.add_parser("redteam-summary", help="gate a promptfoo red-team output file")
    red.add_argument("output")
    red.set_defaults(func=cmd_redteam_summary)

    load = sub.add_parser("load", help="the Locust load test (R23-7; WORKFLOW_AGENT=false)")
    load.add_argument("--placements", type=int, default=200)
    load.add_argument("--urgent", type=int, default=10)
    load.add_argument("--roster-rows", type=int, default=100)
    load.add_argument("--users", type=int, default=20)
    load.add_argument("--timeout", type=float, default=3600.0)
    load.set_defaults(func=cmd_load)

    ready = sub.add_parser("wait-ready", help="wait until every queue has a consumer")
    ready.add_argument("--timeout", type=float, default=600.0, help="seconds to wait")
    ready.set_defaults(func=cmd_wait_ready)

    clean = sub.add_parser("clean", help="withdraw evaluation placements")
    clean.add_argument("--run", help="one run's tag (default: every evaluation placement)")
    clean.set_defaults(func=cmd_clean)

    copilot = sub.add_parser("copilot", help="the case copilot's questions and cards (SPEC-35)")
    copilot.add_argument("--items", nargs="*", help="item IDs from datasets/copilot.yaml")
    copilot.set_defaults(func=cmd_copilot)
    drafts = sub.add_parser(
        "rule-drafts", help="rules drafted from policy vs the expected rule sets (SPEC-36)"
    )
    drafts.add_argument("--items", nargs="*", help="item IDs from datasets/rule_drafts.yaml")
    drafts.set_defaults(func=cmd_rule_drafts)

    mcp_review = sub.add_parser(
        "mcp-review", help="the AI review of MCP tools: read or write, mappings (SPEC-32)"
    )
    mcp_review.add_argument("--items", nargs="*", help="tool names from datasets/mcp_tools.yaml")
    mcp_review.set_defaults(func=cmd_mcp_review)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "langfuse", "deepeval"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
