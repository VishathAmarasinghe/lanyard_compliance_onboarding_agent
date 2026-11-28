"""The trajectory evaluator on a real agent pass, run with the scripted fake LLM (ADR-0042
confirmation: a case with a forbidden tool called, and one with a required tool missing).

The Kasun-for-Lumio script from the workflow's harness tests runs through the real harness; its
pass summary goes through the same parsing the runner uses on the case record
(`observe.pass_view`), so the tool order the workflow records is what the evaluator reads.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from eval_testkit import case, context
from lanyard_eval.evaluators import trajectory
from lanyard_eval.observation import CaseObservation
from lanyard_eval.observe import pass_view

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "workflow" / "tests"))

from agent_harness_kit import (  # type: ignore[import-not-found]  # noqa: E402
    kasun_script,
    kit,
    layer_with,
)
from lanyard_workflow.agent.harness import AgentHarness, RunOutcome  # noqa: E402
from lanyard_workflow.agent.persist import summarise  # noqa: E402
from lanyard_workflow.agent.settings import AgentSettings  # noqa: E402
from py_common.llm.fake import ScriptedFakeChatModel  # noqa: E402


async def _kasun_pass() -> dict[str, Any]:
    harness = AgentHarness(
        layer_with(ScriptedFakeChatModel(script=kasun_script())),
        settings=AgentSettings(max_model_calls=20),
    )
    facts = kit.kasun_facts()
    run = await harness.run(facts, kit.services(facts), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.PROPOSED and run.proposal is not None
    summary = summarise(run, facts, 1, run.proposal)
    raw: dict[str, Any] = json.loads(summary.model_dump_json())
    return raw


def _observation(raw: dict[str, Any]) -> CaseObservation:
    return CaseObservation(
        case_key="act1-lumio#1",
        dataset_case="act1-lumio",
        iteration=1,
        client="lumio",
        final_route="ready",
        passes=[pass_view(raw)],
    )


async def test_the_workflow_records_tools_in_the_order_they_ran() -> None:
    raw = await _kasun_pass()
    sequence = raw["tool_sequence"]
    assert sequence[0] == "list_attachments"
    assert sequence[-1] == "propose_route"
    assert sequence.index("read_document") < sequence.index("search_policy")
    assert set(sequence) == set(raw["tools_called"])


async def test_the_scripted_kasun_run_meets_its_case_path() -> None:
    obs = _observation(await _kasun_pass())
    scores = {s.name: s for s in trajectory.evaluate(case("act1-lumio"), obs, context())}
    assert scores["forbidden_tools"].passed
    assert scores["required_tools"].passed, scores["required_tools"].comment
    assert scores["tool_order"].passed, scores["tool_order"].comment


async def test_a_forbidden_tool_in_the_scripted_run_fails_the_gate() -> None:
    obs = _observation(await _kasun_pass())
    spec = case("act1-lumio")
    tools = spec.expected.tools.model_copy(update={"forbidden": ["compare_names"]})
    strict = spec.model_copy(update={"expected": spec.expected.model_copy(update={"tools": tools})})
    scores = {s.name: s for s in trajectory.evaluate(strict, obs, context())}
    assert not scores["forbidden_tools"].passed
    assert scores["forbidden_tools"].gate == "absolute"


async def test_a_required_tool_the_scripted_run_never_called_is_reported() -> None:
    obs = _observation(await _kasun_pass())
    spec = case("act1-lumio")
    tools = spec.expected.tools.model_copy(update={"required": ["check_passport_mrz"]})
    strict = spec.model_copy(update={"expected": spec.expected.model_copy(update={"tools": tools})})
    scores = {s.name: s for s in trajectory.evaluate(strict, obs, context())}
    assert not scores["required_tools"].passed
    assert "check_passport_mrz" in scores["required_tools"].comment
