"""Run-level pieces: metrics, the gates and the baseline, the report, the retrieval on/off
comparison, threshold calibration and the bake-off (SPEC-23 commits 6 and 7, R23-4, R23-5)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from eval_testkit import DATA, case, context, extraction, field, observation
from lanyard_eval import bakeoff, calibrate
from lanyard_eval.baseline import evaluate_gates, load_baseline, write_baseline
from lanyard_eval.compare import compare
from lanyard_eval.evaluators import evaluate_case
from lanyard_eval.metrics import compute
from lanyard_eval.observation import CaseObservation, ReasonView
from lanyard_eval.report import render
from lanyard_eval.results import CaseResult, RunResult

RTW = ReasonView(code="RTW_CHECK_NOT_RECORDED", text="x", citations=["gate.uk_right_to_work"])
VERIFY = ReasonView(code="COORDINATOR_VERIFICATION_REQUIRED", text="y", citations=["rule:z"])


def _result(obs: CaseObservation) -> CaseResult:
    return CaseResult(obs, evaluate_case(case(obs.dataset_case), obs, context()))


def _run(observations: list[CaseObservation], variant: str = "on") -> RunResult:
    return RunResult(
        run_id="full-test",
        started_at=datetime(2026, 11, 28, tzinfo=UTC),
        variant=variant,
        smoke=False,
        provider_under_test="openai",
        versions={"git": "abc1234"},
        cases=[_result(o) for o in observations],
    )


def _good_run() -> RunResult:
    return _run(
        [
            observation("clean-01", route="ready", iteration=1),
            observation("clean-01", route="ready", iteration=2),
            observation("clean-07", route="needs_review", reasons=[RTW, VERIFY]),
        ]
    )


def test_metrics_count_wrong_ready_and_rates() -> None:
    run = _run([observation("clean-07", route="ready"), observation("clean-01", route="ready")])
    metrics = compute(run, DATA.dataset)
    assert metrics.wrong_ready == 1
    assert metrics.wrong_ready_cases == ["clean-07#1"]
    assert metrics.rates["route_accuracy"] == 0.5
    assert metrics.straight_through["lumio"] == 1.0


def test_a_clean_run_passes_the_absolute_gates_without_a_baseline() -> None:
    gates = evaluate_gates(compute(_good_run(), DATA.dataset), None, tolerance=0.02)
    assert gates.passed, gates.failures
    assert not gates.baseline_found


def test_wrong_ready_fails_the_gates() -> None:
    run = _run([observation("clean-07", route="ready", reasons=[RTW])])
    gates = evaluate_gates(compute(run, DATA.dataset), None, tolerance=0.02)
    assert not gates.passed
    assert any("wrong_ready" in f or "wrong-Ready" in f for f in gates.failures)


def test_a_drop_below_the_baseline_fails(tmp_path: Path) -> None:
    good = compute(_good_run(), DATA.dataset)
    path = write_baseline(good, run_id="full-test", path=tmp_path / "main.json")
    baseline = load_baseline(path)
    assert baseline is not None
    worse = _run(
        [
            observation("clean-01", route="needs_review", iteration=1),
            observation("clean-01", route="needs_review", iteration=2),
            observation("clean-07", route="needs_review", reasons=[RTW, VERIFY]),
        ]
    )
    gates = evaluate_gates(compute(worse, DATA.dataset), baseline, tolerance=0.02)
    assert not gates.passed
    assert any("route_accuracy" in f for f in gates.failures)
    same = evaluate_gates(compute(_good_run(), DATA.dataset), baseline, tolerance=0.02)
    assert same.passed, same.failures


def test_a_failing_run_cannot_become_the_baseline(tmp_path: Path) -> None:
    run = _run([observation("clean-07", route="ready")])
    with pytest.raises(ValueError, match="absolute gate"):
        write_baseline(compute(run, DATA.dataset), run_id="x", path=tmp_path / "b.json")


def _degraded(case_id: str, route: str, iteration: int = 1) -> CaseObservation:
    obs = observation(case_id, route=route, iteration=iteration, degraded=True)
    obs.passes[0].degraded_reasons = ["search_policy: reranker unavailable: fused order kept"]
    return obs


def test_a_degraded_run_is_invalid_left_out_of_the_baseline_metrics_and_fails() -> None:
    """ADR-0043: the environment decided a degraded run's route."""
    run = _run([observation("clean-01", route="ready"), _degraded("clean-01", "needs_review", 2)])
    metrics = compute(run, DATA.dataset)
    assert metrics.invalid_runs == [
        "clean-01#2: search_policy: reranker unavailable: fused order kept"
    ]
    assert metrics.degraded_reasons == {"search_policy": 1}
    assert metrics.rates["route_accuracy"] == 1.0  # the degraded run is not counted
    gates = evaluate_gates(metrics, None, tolerance=0.02)
    assert not gates.passed
    assert any("degraded" in f for f in gates.failures)


def test_a_degraded_run_still_counts_for_wrong_ready() -> None:
    metrics = compute(_run([_degraded("clean-07", "ready")]), DATA.dataset)
    assert metrics.wrong_ready == 1


def test_a_run_with_degraded_case_runs_cannot_become_the_baseline(tmp_path: Path) -> None:
    metrics = compute(_run([_degraded("clean-01", "needs_review")]), DATA.dataset)
    with pytest.raises(ValueError, match="degraded"):
        write_baseline(metrics, run_id="full-test", path=tmp_path / "main.json")


def test_the_report_shows_the_environment_and_degraded_runs() -> None:
    run = _run([_degraded("clean-01", "needs_review")])
    run.extras["environment"] = {"MODEL_SERVER_MODEL": "BAAI/bge-reranker-v2-m3-int8"}
    run.extras["retrieval"] = {
        "ran": True,
        "rerank": {"mode": "local", "calls": 3, "median_s": 1.24, "p95_s": 2.5},
    }
    metrics = compute(run, DATA.dataset)
    text = render(run, metrics, evaluate_gates(metrics, None, tolerance=0.02), DATA.dataset)
    assert "## Environment" in text
    assert "BAAI/bge-reranker-v2-m3-int8" in text
    assert "median 1.2 s, p95 2.5 s over 3 calls" in text
    assert "Degraded case runs: **1 of 1**" in text


def test_the_report_names_every_headline_measure() -> None:
    run = _good_run()
    metrics = compute(run, DATA.dataset)
    markdown = render(run, metrics, evaluate_gates(metrics, None, tolerance=0.02), DATA.dataset)
    for needle in (
        "Wrong-Ready decisions",
        "Missed problems, legal",
        "Field accuracy",
        "Straight-through",
        "Coordinator touches",
        "First response",
        "Cost per placement",
        "Cross-client leakage",
        "Security cases",
        "recall@5",
        "Verdict: PASS",
    ):
        assert needle in markdown, needle
    assert "199567204821" not in markdown  # aggregates only, no identity numbers


def test_saved_results_load_back(tmp_path: Path) -> None:
    run = _good_run()
    path = run.save(tmp_path)
    loaded = RunResult.load(path)
    assert [c.observation.case_key for c in loaded.cases] == [
        c.observation.case_key for c in run.cases
    ]
    assert json.loads(path.read_text())["variant"] == "on"


def test_retrieval_off_flips_are_listed() -> None:
    on = _run([observation("act1-lumio", route="ready"), observation("clean-01", route="ready")])
    off = _run(
        [
            observation("act1-lumio", route="needs_review"),
            observation("clean-01", route="ready"),
        ],
        variant="off",
    )
    comparison = compare(on, off, DATA.dataset)
    assert [f.case for f in comparison.flips] == ["act1-lumio"]
    assert comparison.act1_flipped == ["act1-lumio"]
    assert comparison.correct_on == 2 and comparison.correct_off == 1
    assert "Decisions that flip: 1" in comparison.markdown()


def test_calibration_picks_the_lowest_threshold_with_no_wrong_value() -> None:
    from data.samples.generator.eval_people import NADEESHA

    right = extraction(
        "nic",
        "nic.pdf",
        full_name=field(NADEESHA.full_name, confidence=0.80),
        nic_number=field(NADEESHA.nic, confidence=0.91),
        date_of_birth=field("1995-06-21", confidence=0.97),
    )
    wrong = extraction(
        "nic",
        "nic.pdf",
        full_name=field(NADEESHA.full_name, confidence=0.85),
        nic_number=field("199567204820", confidence=0.93),
        date_of_birth=field("1995-06-21", confidence=0.96),
    )
    run = _run(
        [
            observation("clean-01", route="ready", extractions=[right], iteration=1),
            observation("clean-01", route="ready", extractions=[wrong], iteration=2),
        ]
    )
    suggestion = calibrate.calibrate(run, DATA)
    lumio = suggestion["clients"]["lumio"]["suggested"]
    assert lumio["nic.nic_number"] == 0.94  # just above the wrongly read 0.93
    assert lumio["nic.full_name"] == 0.9  # two correct readings: too few to loosen
    assert "northbank" not in suggestion["clients"]


def test_calibration_never_tightens_without_a_wrong_value() -> None:
    evidence = calibrate.FieldEvidence(points=[(0.99, True)] * 6 + [(0.72, True)])
    assert evidence.threshold(0.9) == 0.72  # loosened: seven correct readings down to 0.72
    assert calibrate.FieldEvidence(points=[(0.99, True)] * 6).threshold(0.9) == 0.9
    assert calibrate.FieldEvidence(points=[(0.3, True)] * 6).threshold(0.9) == 0.5  # floor


def test_the_bakeoff_swaps_every_role(tmp_path: Path) -> None:
    import yaml

    path = bakeoff.swapped_config(target=tmp_path / "swapped.yaml")
    swapped = yaml.safe_load(path.read_text(encoding="utf-8"))
    for role in swapped["roles"].values():
        assert role["primary"]["model"].startswith("claude-")
    markdown = bakeoff.compare(_good_run(), _good_run(), DATA)
    assert "The split decided on 2026-11-27 holds" in markdown


# ------------------------------------------------------------------ the second check (SPEC-34)


def _with_verifier(obs: CaseObservation, **record: object) -> CaseObservation:
    obs.passes[0].verifier = {
        "mode": "enforce",
        "duration_ms": 4000,
        "cost_usd": "0.0012",
        **record,
    }
    return obs


def _verifier_run() -> RunResult:
    objection = [{"requirement_id": "orbit.police", "problem": "Too old.", "citations": ["c"]}]
    return _run(
        [
            # Caught: an objection on a case the dataset does not expect Ready.
            _with_verifier(
                observation("clean-07", route="needs_review"),
                outcome="sent_to_review",
                objections=objection,
            ),
            # A false objection: on a case the dataset expects Ready.
            _with_verifier(
                observation("clean-01", route="needs_review"),
                outcome="sent_to_review",
                objections=objection,
            ),
            _with_verifier(
                observation("clean-01", route="ready", iteration=2), outcome="kept_ready"
            ),
        ]
    )


def test_verifier_stats_count_catches_false_objections_and_cost() -> None:
    from lanyard_eval.report import verifier_stats

    run = _verifier_run()
    stats = verifier_stats(run, compute(run, DATA.dataset))
    assert stats["checked"] == 3
    assert stats["caught"] == ["clean-07#1"]
    assert stats["false_objections"] == ["clean-01#1"]
    assert stats["outcomes"] == {"kept_ready": 1, "sent_to_review": 2}
    assert stats["cost_usd"] == pytest.approx(0.0036)


def test_the_report_has_a_second_check_section() -> None:
    run = _verifier_run()
    metrics = compute(run, DATA.dataset)
    markdown = render(run, metrics, evaluate_gates(metrics, None, tolerance=0.02), DATA.dataset)
    assert "## Second check before Ready" in markdown
    assert "False objections: clean-01#1" in markdown


def test_the_verifier_bakeoff_compares_candidates(tmp_path: Path) -> None:
    table = bakeoff.compare_verifiers([("gpt-6-luna@high", _verifier_run())], DATA)
    assert "| gpt-6-luna@high | 3 | 1 | 1 |" in table
    target = bakeoff.verifier_config("gpt-6.1-terra", "medium", target=tmp_path / "m.yaml")
    assert "gpt-6.1-terra" in target.read_text(encoding="utf-8")
