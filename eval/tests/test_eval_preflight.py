"""The run refuses a stack that cannot finish a case, and stops when the scanner stalls mid-run
(ADR-0044): a dead scanner must never look like a slow stack, or score as failed cases."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from eval_testkit import DATA
from lanyard_eval import runner
from lanyard_eval.observe import ScannerStalledError
from lanyard_eval.preflight import CONSUMED, Preflight, _consumers
from lanyard_eval.runner import RunPlan, _Collector
from lanyard_eval.settings import EvalSettings
from lanyard_eval.stack import Stack, StackError

SETTINGS = EvalSettings.model_validate(
    {"RABBITMQ_ADMIN_PASSWORD": "x", "WEBHOOK_HMAC_SECRET": "s" * 32, "EVAL_CONCURRENCY": 1}
)


def _rabbit(consumers: dict[str, int], status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/queues/lanyard"
        return httpx.Response(
            status, json=[{"name": n, "consumers": c} for n, c in consumers.items()]
        )

    return httpx.MockTransport(handle)


async def test_every_case_queue_needs_a_consumer() -> None:
    result = Preflight()
    await _consumers(SETTINGS, result, _rabbit({q: 1 for q in CONSUMED} | {"scan.requested": 0}))
    assert result.problems == ["nothing consumes scan.requested (is its worker running?)"]
    healthy = Preflight()
    await _consumers(SETTINGS, healthy, _rabbit({q: 1 for q in CONSUMED}))
    assert healthy.ok


async def test_an_unreadable_broker_is_a_note_not_a_failure() -> None:
    result = Preflight()
    await _consumers(SETTINGS, result, _rabbit({}, status=401))
    assert result.ok and "401" in result.notes[0]


def test_a_stalled_scanner_stops_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def stalled(*_: Any, **kwargs: Any) -> Any:
        calls.append(str(kwargs.get("iteration")))
        raise ScannerStalledError("a file has waited 301s for the virus scanner")

    async def fine(_: EvalSettings) -> None:
        return None

    monkeypatch.setattr(runner, "run_case", stalled)
    monkeypatch.setattr(runner, "_preflight", fine)
    monkeypatch.setattr(runner, "langfuse_client", lambda _: None)
    monkeypatch.setattr(Stack, "open", _no_stack)
    plan = RunPlan(cases=[DATA.dataset.by_id("clean-01")], runs=3, run_id="t", judge=False)
    with pytest.raises(StackError, match="virus scanner"):
        runner.execute(SETTINGS, DATA, plan)
    assert calls == ["1"], "after the stall, no further email is sent"


def test_the_collector_skips_items_once_aborted() -> None:
    collector = _Collector(SETTINGS, DATA, RunPlan(cases=[], runs=1, run_id="t"))
    collector.aborted = "scanner stalled"
    import asyncio

    item = {"input": {"case": "clean-01", "iteration": 1, "variant": "on"}}
    out = asyncio.run(collector.task(item=item))
    assert out["skipped"] == "scanner stalled" and collector.results == {}


class _no_stack:  # noqa: N801 - stands in for Stack.open's context manager
    def __init__(self, *_: Any) -> None:
        pass

    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *_: Any) -> None:
        return None


async def test_waiting_for_readiness_repeats_the_check_until_it_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restarted worker is "healthy" before it consumes (SPEC-23 mutation run)."""
    from lanyard_eval import preflight

    answers = [["nothing consumes case.normal (is its worker running?)"], []]

    async def check(_: Any) -> Preflight:
        return Preflight(problems=answers.pop(0))

    monkeypatch.setattr(preflight, "check_stack", check)
    result = await preflight.wait_ready(object(), timeout_s=30, every_s=0)  # type: ignore[arg-type]
    assert result.ok and not answers

    async def never(_: Any) -> Preflight:
        return Preflight(problems=["nothing consumes case.normal"])

    monkeypatch.setattr(preflight, "check_stack", never)
    late = await preflight.wait_ready(object(), timeout_s=0, every_s=0)  # type: ignore[arg-type]
    assert not late.ok
