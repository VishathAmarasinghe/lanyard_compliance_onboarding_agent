"""The second check before Ready (SPEC-34) with scripted fake models (rule 5).

A real scripted agent run (Kasun for Lumio, ending Ready) gives the verifier a real recorder:
readings, checks and retrieved policy. The verifier's own model is a second scripted fake in its
`verifier` role (gpt-6-luna in `config/models.yaml`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest
from agent_harness_kit import REPO, kasun_script, kit, layer_with, models_config
from langchain_core.messages import AIMessage
from lanyard_contracts.agent_run import VerifierOutcome
from lanyard_contracts.case import Route
from lanyard_contracts.proposal import (
    VERIFIER_OBJECTION,
    VERIFIER_UNAVAILABLE,
    VerifierMode,
    VerifierVerdict,
)
from lanyard_workflow.agent.events import RunTrail
from lanyard_workflow.agent.harness import AgentHarness, AgentRun, RunOutcome
from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.agent.verifier import (
    PROMPT,
    Verifier,
    VerifierSettings,
    build_packet,
    eligible,
    record_reasons,
)
from py_common.llm import ModelLayer, parse_models_config
from py_common.llm.config import Role
from py_common.llm.errors import ModelConfigError
from py_common.llm.fake import ScriptedFakeChatModel, answer, provider_error
from py_common.prompts import PromptLoader

TODAY = kit.NOW.date().isoformat()
NIC = "199712345678"


async def ready_run() -> AgentRun:
    harness = AgentHarness(
        layer_with(ScriptedFakeChatModel(script=kasun_script())),
        settings=AgentSettings(max_model_calls=20),
    )
    facts = kit.kasun_facts()
    run = await harness.run(facts, kit.services(facts), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.PROPOSED and run.proposal is not None
    assert run.proposal.route is Route.READY
    return run


def verifier(script: list[Any], mode: VerifierMode = VerifierMode.ENFORCE) -> Verifier:
    config = models_config()
    role = config.role(Role.VERIFIER)
    agent = config.role(Role.AGENT)
    layer = ModelLayer(
        config,
        overrides={
            role.primary.model: ScriptedFakeChatModel(model_name=role.primary.model, script=script),
            role.fallback.model: ScriptedFakeChatModel(script=[]),
            agent.primary.model: ScriptedFakeChatModel(script=[]),
            agent.fallback.model: ScriptedFakeChatModel(script=[]),
        },
    )
    prompt = PromptLoader.local(REPO / "prompts").get(PROMPT)
    return Verifier(layer, settings=VerifierSettings(mode=mode, timeout_s=30), prompts=prompt)


def verdict(**data: Any) -> AIMessage:
    return answer(json.dumps(data), input_tokens=3000, output_tokens=200)


def packet_ids(run: AgentRun) -> tuple[dict[str, Any], frozenset[str]]:
    assert run.proposal is not None
    return build_packet(kit.kasun_facts(), run.recorder, run.proposal, TODAY)


def a_chunk(allowed: frozenset[str]) -> str:
    return sorted(c for c in allowed if c.startswith("chunk:"))[0]


@dataclass
class FakeTrail:
    """Collects what the verifier writes to the run trail."""

    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def verifier_start(self, payload: Any) -> None:
        self.calls.append(("start", payload))

    async def verifier_thought(self, text: str) -> None:
        self.calls.append(("thought", text))

    async def verifier_item(self, payload: Any) -> None:
        self.calls.append(("item", payload))

    async def verifier_end(self, payload: Any) -> None:
        self.calls.append(("end", payload))

    def kinds(self) -> list[str]:
        return [k for k, _ in self.calls]


# ------------------------------------------------------------------------------ the packet


async def test_the_packet_carries_evidence_and_nothing_the_agent_said() -> None:
    run = await ready_run()
    packet, allowed = packet_ids(run)
    text = json.dumps(packet)
    items = {i["requirement_id"] for i in packet["items"]}
    assert items == kit.kasun_facts().requirement_ids
    assert packet["policy_passages"] and packet["placement"]["client"]
    assert any(c.startswith("document:") for c in allowed)
    # Blind: no route, no reason codes, none of the agent's own sentences.
    for said in ("ALL_ITEMS_SATISFIED", "NAMES_MATCH", "its number matches the birth date"):
        assert said not in text
    assert '"route"' not in text


async def test_only_an_accepted_ready_from_a_clean_run_is_checked() -> None:
    run = await ready_run()
    assert eligible(run)
    run.degraded_reasons.append("a fallback model was used")
    assert not eligible(run)


# ------------------------------------------------------------------------------ verdicts


async def test_a_cited_objection_sends_the_case_to_review_in_enforce() -> None:
    run = await ready_run()
    _, allowed = packet_ids(run)
    chunk = a_chunk(allowed)
    trail = FakeTrail()
    calls_before = len(run.ledger.calls)
    check = verifier(
        [
            verdict(
                items_reviewed=sorted(kit.kasun_facts().requirement_ids),
                objections=[
                    {
                        "requirement_id": "agency.contract",
                        "problem": "The contract start date is after the placement start.",
                        "citations": [chunk],
                    }
                ],
            )
        ]
    )
    record = await check.check(run, kit.kasun_facts(), trail=trail, today=TODAY)  # type: ignore[arg-type]
    assert record.outcome is VerifierOutcome.SENT_TO_REVIEW
    reasons = record_reasons(record, run)
    assert [r.code for r in reasons] == [VERIFIER_OBJECTION]
    assert reasons[0].citations == [chunk]
    # The check's cost joins the run's ledger (case cost includes it).
    assert len(run.ledger.calls) == calls_before + 1
    assert Decimal_like(record.cost_usd)
    kinds = trail.kinds()
    assert kinds[0] == "start" and kinds[-1] == "end"
    assert kinds.count("item") == len(kit.kasun_facts().requirement_ids)
    objection = next(p for k, p in trail.calls if k == "item" and p.objection)
    assert objection.requirement_id == "agency.contract"


async def test_no_objection_keeps_ready() -> None:
    run = await ready_run()
    check = verifier([verdict(items_reviewed=sorted(kit.kasun_facts().requirement_ids))])
    record = await check.check(run, kit.kasun_facts(), trail=None, today=TODAY)
    assert record.outcome is VerifierOutcome.KEPT_READY
    assert record_reasons(record, run) == []


async def test_objections_citing_outside_the_packet_or_misquoting_are_dropped() -> None:
    run = await ready_run()
    _, allowed = packet_ids(run)
    chunk = a_chunk(allowed)
    check = verifier(
        [
            verdict(
                items_reviewed=["agency.contract"],
                objections=[
                    {
                        "requirement_id": "agency.contract",
                        "problem": "Invented evidence.",
                        "citations": ["chunk:not-in-this-run"],
                    },
                    {
                        "requirement_id": "agency.contract",
                        "problem": 'The policy says "candidates must be over ninety".',
                        "citations": [chunk],
                    },
                ],
            )
        ]
    )
    record = await check.check(run, kit.kasun_facts(), trail=None, today=TODAY)
    assert record.outcome is VerifierOutcome.KEPT_READY
    assert len(record.dropped) == 2
    assert record_reasons(record, run) == []


async def test_shadow_records_the_objection_and_changes_nothing() -> None:
    run = await ready_run()
    _, allowed = packet_ids(run)
    check = verifier(
        [
            verdict(
                items_reviewed=["agency.contract"],
                objections=[
                    {
                        "requirement_id": "agency.contract",
                        "problem": "Unsigned.",
                        "citations": [a_chunk(allowed)],
                    }
                ],
            )
        ],
        mode=VerifierMode.SHADOW,
    )
    record = await check.check(run, kit.kasun_facts(), trail=None, today=TODAY)
    assert record.outcome is VerifierOutcome.SHADOW_OBJECTED
    assert len(record.objections) == 1
    assert record_reasons(record, run) == []


# ------------------------------------------------------------------------------ failures


@pytest.mark.parametrize("mode", [VerifierMode.ENFORCE, VerifierMode.SHADOW])
async def test_a_check_that_cannot_run_fails_safe_in_enforce_only(mode: VerifierMode) -> None:
    run = await ready_run()
    check = verifier([provider_error(503), provider_error(503)], mode=mode)
    record = await check.check(run, kit.kasun_facts(), trail=None, today=TODAY)
    assert record.outcome is VerifierOutcome.UNAVAILABLE and record.error
    reasons = record_reasons(record, run)
    if mode is VerifierMode.ENFORCE:
        assert [r.code for r in reasons] == [VERIFIER_UNAVAILABLE]
    else:
        assert reasons == []


async def test_output_invalid_after_one_repair_is_unavailable() -> None:
    run = await ready_run()
    check = verifier([answer("not json"), answer("still not json")])
    record = await check.check(run, kit.kasun_facts(), trail=None, today=TODAY)
    assert record.outcome is VerifierOutcome.UNAVAILABLE


async def test_off_writes_one_line_and_runs_nothing() -> None:
    trail = FakeTrail()
    check = verifier([], mode=VerifierMode.OFF)
    record = await check.off(trail)  # type: ignore[arg-type]
    assert record.outcome is VerifierOutcome.OFF
    assert trail.kinds() == ["end"]


# ------------------------------------------------------------------------------ the model


async def test_the_reasoning_is_written_and_masked_in_the_trail() -> None:
    run = await ready_run()
    body = json.dumps({"items_reviewed": ["agency.contract"], "objections": []})
    reply = AIMessage(
        content=[
            {"type": "reasoning", "reasoning": f"The NIC {NIC} matches; dates look fine."},
            {"type": "text", "text": body},
        ],
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )
    trail = FakeTrail()
    check = verifier([reply])
    record = await check.check(run, kit.kasun_facts(), trail=trail, today=TODAY)  # type: ignore[arg-type]
    assert record.outcome is VerifierOutcome.KEPT_READY
    thoughts = [p for k, p in trail.calls if k == "thought"]
    assert thoughts and "dates look fine" in thoughts[0]
    # RunTrail masks before it stores (the fake trail sees the raw text; the real one does not).
    written: list[dict[str, Any]] = []

    async def capture(kind: Any, **cols: Any) -> int:
        written.append(cols)
        return 0

    real = RunTrail(db=None, facts=kit.kasun_facts(), run_id=run.run_id)  # type: ignore[arg-type]
    real._insert = capture  # type: ignore[method-assign]
    await real.verifier_thought(thoughts[0])
    assert NIC not in written[0]["text"]


def test_the_verifier_asks_for_a_strict_schema() -> None:
    check = verifier([])
    assert check._caller.strategy(VerifierVerdict).schema_spec.strict is True
    assert check._caller.role is Role.VERIFIER


def test_the_verifier_is_swapped_in_config_and_never_the_agents_model() -> None:
    data = models_config().model_dump(mode="json")
    data["roles"]["verifier"]["primary"]["model"] = "gpt-6.1-terra"
    data["roles"]["verifier"]["primary"]["effort"] = "medium"
    assert parse_models_config(data).role(Role.VERIFIER).primary.model == "gpt-6.1-terra"
    data["roles"]["verifier"]["primary"]["model"] = data["roles"]["agent"]["primary"]["model"]
    with pytest.raises((ModelConfigError, ValueError), match="different model"):
        parse_models_config(data)


def Decimal_like(value: str) -> bool:  # noqa: N802 - reads as a check
    from decimal import Decimal

    return Decimal(value) >= 0


async def test_a_needs_review_proposal_is_never_checked() -> None:
    run = await ready_run()
    assert run.proposal is not None
    run.proposal = run.proposal.model_copy(update={"route": Route.NEEDS_REVIEW})
    assert not eligible(run)


async def test_a_verdict_from_the_fallback_model_is_marked() -> None:
    run = await ready_run()
    config = models_config()
    role = config.role(Role.VERIFIER)
    agent = config.role(Role.AGENT)
    body = verdict(items_reviewed=["agency.contract"])
    layer = ModelLayer(
        config,
        overrides={
            role.primary.model: ScriptedFakeChatModel(
                model_name=role.primary.model, script=[provider_error(503)]
            ),
            role.fallback.model: ScriptedFakeChatModel(
                model_name=role.fallback.model, script=[body]
            ),
            agent.primary.model: ScriptedFakeChatModel(script=[]),
            agent.fallback.model: ScriptedFakeChatModel(script=[]),
        },
    )
    check = Verifier(
        layer,
        settings=VerifierSettings(mode=VerifierMode.ENFORCE, timeout_s=30),
        prompts=PromptLoader.local(REPO / "prompts").get(PROMPT),
    )
    trail = FakeTrail()
    record = await check.check(run, kit.kasun_facts(), trail=trail, today=TODAY)  # type: ignore[arg-type]
    assert record.outcome is VerifierOutcome.KEPT_READY
    assert record.fallback is True and record.model == role.fallback.model
    end = next(p for k, p in trail.calls if k == "end")
    assert end.fallback is True
