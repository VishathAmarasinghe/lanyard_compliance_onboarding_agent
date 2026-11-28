"""The agent harness with the scripted fake model (SPEC-14 acceptance and R14-2 to R14-7)."""

from __future__ import annotations

from typing import Any

import pytest
from agent_harness_kit import draft_id, kasun_script, kit, layer_with
from langchain_core.messages import ToolMessage
from lanyard_contracts.case import Route
from lanyard_workflow.agent.harness import AgentHarness, RunOutcome
from lanyard_workflow.agent.settings import AgentSettings
from py_common.llm.fake import ScriptedFakeChatModel, answer, provider_error, refusal, tool_call
from py_common.prompts import (
    DEGRADED_REASON,
    PromptLoader,
    PromptSettings,
    from_source,
    write_bundle,
)


def _harness(layer: Any, **settings: Any) -> AgentHarness:
    return AgentHarness(layer, settings=AgentSettings(**{"max_model_calls": 20, **settings}))


async def _run(primary: ScriptedFakeChatModel, facts: Any = None, **kw: Any) -> Any:
    anthropic = kw.pop("anthropic_primary", False)
    fallback = kw.pop("fallback", None)
    harness = _harness(layer_with(primary, fallback, anthropic_primary=anthropic), **kw)
    facts = facts or kit.kasun_facts()
    return await harness.run(facts, kit.services(facts), clock=lambda: kit.NOW)


@pytest.mark.parametrize("anthropic_primary", [False, True], ids=["openai", "anthropic"])
async def test_a_scripted_run_produces_a_valid_proposal(anthropic_primary: bool) -> None:
    fake = ScriptedFakeChatModel(script=kasun_script())
    run = await _run(fake, anthropic_primary=anthropic_primary)
    assert run.outcome is RunOutcome.PROPOSED, (run.error, run.recorder.rejections)
    assert run.proposal is not None and run.proposal.route is Route.READY
    assert {i.requirement_id for i in run.proposal.items} == kit.kasun_facts().requirement_ids
    assert fake.remaining == 0
    # R14-7: the tool choice is never forced; the model is told to end with propose_route.
    for call in fake.calls:
        assert call.kwargs.get("tool_choice") in (None, "auto")
    system = fake.calls[0].messages[0].content
    if anthropic_primary:
        assert "Your final step must be a single call to propose_route" in str(system)
    else:
        assert "End by calling propose_route exactly once" in str(system)
    assert not run.degraded


async def test_run_accounting_fills_every_version_and_the_cost() -> None:
    run = await _run(ScriptedFakeChatModel(script=kasun_script()))
    cost = run.cost
    assert cost.model_calls == 8 and cost.tool_calls == 8
    assert cost.tokens_in > 0 and float(cost.cost_usd) > 0
    versions = run.versions
    assert versions.model_snapshots == {"agent": "gpt-6.1-sol"}
    assert versions.prompt_versions["lanyard/agent/system"] == 0
    assert versions.prompt_versions["lanyard/read/nic"] == 0
    assert versions.index_versions == {
        "policies__lumio": "policies__lumio__v2",
        "policies__shared": "policies__shared__v2",
    }
    assert versions.policy_versions["Sri Lanka onboarding requirements summary"] == "1.0"
    assert versions.tool_versions["propose_route"] == "1.0.0"
    assert versions.settings_version == 1 and versions.rule_set_version == 1


async def test_a_reason_with_no_retrieved_citation_is_rejected_then_repaired() -> None:
    bad = tool_call(
        "propose_route",
        {
            "route": "ready",
            "items": kit.kasun_ready_items(),
            "reasons": [{"code": "OK", "text": "All good.", "citations": ["chunk:invented"]}],
        },
        call_id="bad-proposal",
    )
    good = kasun_script()[-1]
    fake = ScriptedFakeChatModel(script=[*kasun_script(final=bad), good])
    run = await _run(fake)
    assert run.outcome is RunOutcome.PROPOSED
    assert run.repairs == 1
    assert "chunk:invented" in run.recorder.rejections[0][0]
    rejected = [m for m in fake.calls[-1].messages if isinstance(m, ToolMessage)][-1]
    assert rejected.status == "error" and "rejected" in str(rejected.content)


async def test_two_rejected_proposals_end_as_invalid_output() -> None:
    bad = tool_call(
        "propose_route",
        {
            "route": "ready",
            "items": [],
            "reasons": [{"code": "OK", "text": "x" * 6, "citations": ["chunk:no"]}],
        },
    )
    fake = ScriptedFakeChatModel(script=[*kasun_script(final=bad), bad])
    run = await _run(fake)
    assert run.outcome is RunOutcome.INVALID_OUTPUT and run.proposal is None
    assert len(run.recorder.rejections) == 2


async def test_a_text_answer_is_asked_once_for_the_proposal() -> None:
    fake = ScriptedFakeChatModel(
        script=[*kasun_script(final=answer("I think the case is ready.")), kasun_script()[-1]]
    )
    run = await _run(fake, anthropic_primary=True)
    assert run.outcome is RunOutcome.PROPOSED and run.repairs == 1
    asked = fake.calls[-1].messages[-1]
    assert "call propose_route now" in str(asked.content)


async def test_reaching_the_model_call_limit_ends_with_budget() -> None:
    fake = ScriptedFakeChatModel(
        script=[tool_call("list_attachments", {}, call_id=f"c{i}") for i in range(10)]
    )
    run = await _run(fake, max_model_calls=3)
    assert run.outcome is RunOutcome.BUDGET
    assert run.budget_hit == "model_calls"
    assert run.proposal is None
    assert len(run.ledger.calls) == 3


async def test_the_read_document_limit_ends_with_budget() -> None:
    fake = ScriptedFakeChatModel(
        script=[
            tool_call("read_document", {"document_id": str(kit.KASUN_FILE_DOC)}, call_id=f"r{i}")
            for i in range(5)
        ]
    )
    run = await _run(fake, max_read_document_calls=2)
    assert run.outcome is RunOutcome.BUDGET
    assert run.budget_hit == "tool_calls:read_document"


async def test_a_refusal_ends_as_model_refused() -> None:
    run = await _run(ScriptedFakeChatModel(script=[refusal("cyber")]))
    assert run.outcome is RunOutcome.MODEL_REFUSED


async def test_every_model_failing_is_model_unavailable() -> None:
    primary = ScriptedFakeChatModel(script=[provider_error(503)])
    fallback = ScriptedFakeChatModel(script=[provider_error(529, "anthropic")])
    run = await _run(primary, fallback=fallback)
    assert run.outcome is RunOutcome.MODEL_UNAVAILABLE
    assert run.degraded  # the fallback was tried


async def test_a_fallback_answer_marks_the_run_degraded() -> None:
    # Every call tries the primary first (no circuit breaker in this layer), so it fails on each.
    primary = ScriptedFakeChatModel(
        script=[provider_error(503) for _ in range(len(kasun_script()))]
    )
    fallback = ScriptedFakeChatModel(script=kasun_script())
    run = await _run(primary, fallback=fallback)
    assert run.outcome is RunOutcome.PROPOSED
    assert run.degraded
    assert "agent: a fallback model was used" in run.degraded_reasons
    assert "lanyard/agent/system#fallback" in run.versions.prompt_versions
    # The fallback (Anthropic) request carried the fallback variant of the prompt.
    assert "Your final step must be" in str(fallback.calls[0].messages[0].content)


async def test_the_harness_adds_the_security_reason_the_model_ignored() -> None:
    hidden = kit.extraction("hidden-instructions")
    facts = kit.kasun_facts()
    reader = kit.FakeReader(files={kit.KASUN_FILE: [hidden]})
    items = [
        {"requirement_id": r.requirement_id, "status": "missing", "document_ids": []}
        for r in facts.requirements
    ]
    script = [
        tool_call("read_document", {"document_id": str(kit.KASUN_FILE_DOC)}),
        tool_call(
            "propose_route",
            {
                "route": "needs_review",
                "items": items,
                "reasons": [
                    {
                        "code": "DOCUMENTS_MISSING",
                        "text": "Nothing usable was sent.",
                        "citations": [f"document:{hidden.document_id}"],
                    }
                ],
            },
        ),
    ]
    harness = _harness(layer_with(ScriptedFakeChatModel(script=script)))
    run = await harness.run(facts, kit.services(facts, reader=reader), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.PROPOSED
    codes = {r.code for r in run.forced_reasons}
    assert "SECURITY_SUSPECTED_INJECTION" in codes
    assert all(r.code != "SECURITY_SUSPECTED_INJECTION" for r in run.proposal.reasons)


async def test_several_identities_become_a_forced_reason() -> None:
    two = kit.extraction("two-people-in-one-file")
    facts = kit.kasun_facts()
    reader = kit.FakeReader(files={kit.KASUN_FILE: [two]})
    script = [
        tool_call("read_document", {"document_id": str(kit.KASUN_FILE_DOC)}),
        answer("done"),
        answer("done"),
    ]
    harness = _harness(layer_with(ScriptedFakeChatModel(script=script)))
    run = await harness.run(facts, kit.services(facts, reader=reader), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.INVALID_OUTPUT
    assert "MULTIPLE_IDENTITIES" in {r.code for r in run.forced_reasons}


async def test_an_encrypted_pdf_proposes_waiting_with_a_draft_naming_the_file() -> None:
    facts = kit.encrypted_facts()
    refused = facts.refused_files[0]
    draft = draft_id(facts.case_id, facts.case_version)
    items = [
        {"requirement_id": r.requirement_id, "status": "missing", "document_ids": []}
        for r in facts.requirements
    ]
    script = [
        tool_call("list_attachments", {}),
        tool_call("get_client_rules", {}),
        tool_call(
            "draft_email",
            {
                "purpose": "candidate_request",
                "items": [
                    {
                        "problem": "nic-scan.pdf is password-protected; please send a copy "
                        "that opens without a password.",
                        "file_id": str(refused.file_id),
                    }
                ],
            },
        ),
        tool_call(
            "propose_route",
            {
                "route": "waiting_on_candidate",
                "items": items,
                "reasons": [
                    {
                        "code": "FILE_REFUSED",
                        "text": "nic-scan.pdf is password-protected and could not be read.",
                        "citations": [refused.citation],
                    }
                ],
                "actions": [
                    {"type": "send_email", "email_purpose": "candidate_request", "draft_id": draft}
                ],
            },
        ),
    ]
    harness = _harness(layer_with(ScriptedFakeChatModel(script=script)))
    run = await harness.run(facts, kit.services(facts), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.PROPOSED, run.recorder.rejections
    assert run.proposal.route is Route.WAITING_ON_CANDIDATE
    email = run.recorder.drafts[draft]
    assert "nic-scan.pdf" in email.body
    assert email.to == ("kasun.perera@example.test",)
    action = run.proposal.actions[0]
    assert action.draft_id == draft and action.recipient.value == "candidate"


async def test_a_tool_outage_becomes_a_message_and_is_recorded() -> None:
    facts = kit.kasun_facts()
    script = [
        tool_call("search_policy", {"query": "nic formats"}),
        answer("stopping"),
        answer("stopping"),
    ]
    harness = _harness(layer_with(ScriptedFakeChatModel(script=script)), tool_retry_max=1)
    services = kit.services(facts, search=kit.FakeSearch(fail=True))
    run = await harness.run(facts, services, clock=lambda: kit.NOW)
    assert any(e.startswith("search_policy") for e in run.recorder.tool_errors)


async def test_the_wall_clock_budget_spans_the_repair_turn() -> None:
    import time

    from lanyard_workflow.agent.middleware import WallClockAndCostBudget

    budget = WallClockAndCostBudget(
        max_seconds=1, max_cost_usd=__import__("decimal").Decimal("1"), started=time.monotonic() - 5
    )
    assert budget.started < time.monotonic() - 4  # a later agent inherits the run's start
    fake = ScriptedFakeChatModel(script=kasun_script())
    run = await _run(fake, max_seconds=0.000001)
    assert run.outcome is RunOutcome.BUDGET and run.budget_hit == "wall_clock"


class _UnreachableLangfuse:
    """Langfuse stopped: every prompt fetch fails (SPEC-22)."""

    def __init__(self) -> None:
        self.calls = 0

    def get_prompt(self, name: str, **kwargs: Any) -> Any:
        self.calls += 1
        raise ConnectionError("langfuse unreachable")


async def test_with_langfuse_stopped_the_bundled_prompt_is_used_and_the_run_is_degraded(
    tmp_path: Any,
) -> None:
    """SPEC-22 acceptance: Langfuse stopped and an empty cache -> the bundle, run degraded."""
    sources = PromptLoader.local().sources()
    bundled = {n: from_source(s, version=4) for n, s in sources.items()}
    write_bundle(tmp_path / "bundle.json", bundled, built_from="langfuse:production")
    settings = PromptSettings(source="langfuse").model_copy(
        update={"bundle_path": tmp_path / "bundle.json"}
    )
    client = _UnreachableLangfuse()
    loader = PromptLoader(settings, client=client)
    fake = ScriptedFakeChatModel(script=kasun_script())
    harness = AgentHarness(
        layer_with(fake, None), settings=AgentSettings(max_model_calls=20), prompts=loader
    )
    facts = kit.kasun_facts()
    run = await harness.run(facts, kit.services(facts), clock=lambda: kit.NOW)
    assert run.outcome is RunOutcome.PROPOSED
    assert client.calls >= 1
    assert run.degraded
    assert DEGRADED_REASON in run.degraded_reasons
    # The primary model answered every call: the bundle must not read as a model fallback.
    assert not any("fallback model" in r for r in run.degraded_reasons), run.degraded_reasons
    assert run.versions.prompt_versions["lanyard/agent/system"] == 4
    assert "End by calling propose_route exactly once" in str(fake.calls[0].messages[0].content)
