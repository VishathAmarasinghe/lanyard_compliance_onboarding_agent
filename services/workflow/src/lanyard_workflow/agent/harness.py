"""The agent harness (architecture section 9; SPEC-14 commits 4 and 5).

    harness = AgentHarness(layer)
    run = await harness.run(facts, services)
    run.outcome, run.proposal, run.forced_reasons, run.versions, run.cost

Around the model, the harness:

- builds the starting context (case summary, required items, files) as tagged data;
- injects the tenant, client and case into every tool call on the server side;
- runs the agent with the middleware stack and hard budgets;
- takes the proposal only from an accepted `propose_route` call. A run that ends without one
  is asked once more; then it ends as INVALID_OUTPUT (R14-7). Tool choice stays `auto`, so the
  same run works on the OpenAI primary and on the Anthropic fallback;
- adds the security and several-identities reasons itself when the model did not (R14-4);
- records cost, calls and every version used, so a decision can be replayed (R14-5);
- runs inside one `invoke_agent` span (budget used, proposed route, degraded flag; SPEC-21
  R21-1) with Langfuse's callback handler, so every step joins the case's trace (R21-2).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.errors import GraphRecursionError
from lanyard_agent_tools import (
    MULTIPLE_IDENTITIES,
    REGISTRY,
    SECURITY_SUSPECTED_INJECTION,
    CaseFacts,
    RunRecorder,
    ToolServices,
    standing_reviews,
    to_proposed_route,
)
from lanyard_checks.results import check_id as make_check_id
from lanyard_contracts.case import CostSummary, Reason, VersionsUsed
from lanyard_contracts.documents import CheckOutcome
from lanyard_contracts.proposal import ProposedRoute
from lanyard_read_document import NoteCode
from lanyard_tool_registry import ToolContext, ToolRegistry
from lanyard_workflow.agent.events import RUN_TRAIL
from lanyard_workflow.agent.middleware import build_middleware, with_prompt_variant
from lanyard_workflow.agent.prompts import AgentPrompts
from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.mcp.outside import outside_toolset
from py_common.llm import (
    LlmError,
    ModelLayer,
    ModelRefused,
    ModelUnavailable,
    RunLedger,
    model_run,
)
from py_common.llm.ledger import META_PROMPT_NAME, META_PROMPT_VERSION
from py_common.prompts import PromptLoader
from py_common.telemetry import agent_span, current_trace_ids, set_attributes, set_io
from py_common.telemetry import metrics as m
from py_common.telemetry.langfuse import langfuse_callback, trace_metadata

log = logging.getLogger(__name__)

RUN_NAMESPACE = uuid.UUID("b8e2f4a6-1c3d-4e5f-9a7b-2d4f6a8c0e13")


class RunOutcome(StrEnum):
    PROPOSED = "proposed"
    INVALID_OUTPUT = "invalid_output"
    MODEL_REFUSED = "model_refused"
    BUDGET = "budget"
    MODEL_UNAVAILABLE = "model_unavailable"


@dataclass
class AgentRun:
    run_id: uuid.UUID
    outcome: RunOutcome
    proposal: ProposedRoute | None
    forced_reasons: list[Reason]
    recorder: RunRecorder
    ledger: RunLedger
    started_at: datetime
    ended_at: datetime
    duration_ms: int
    versions: VersionsUsed
    error: str | None = None
    repairs: int = 0
    degraded_reasons: list[str] = field(default_factory=list)
    trace_id: str | None = None
    """The OpenTelemetry trace the run belongs to; the case page links to it (R21-2)."""
    span_id: str | None = None
    """The `invoke_agent` span: Langfuse scores attach to this observation (R21-4)."""

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons)

    @property
    def budget_hit(self) -> str | None:
        return self.recorder.budget_hit

    @property
    def cost(self) -> CostSummary:
        return self.ledger.cost_summary(
            tool_calls=len(self.recorder.tool_calls), duration_ms=self.duration_ms
        )

    @property
    def citation(self) -> str:
        """What a system reason about this run cites (budget, refusal, invalid output)."""
        return f"agent_run:{self.run_id}"


def run_id_for(case_id: str, case_version: int, attempt: int) -> uuid.UUID:
    return uuid.uuid5(RUN_NAMESPACE, f"{case_id}:{case_version}:{attempt}")


def starting_context(facts: CaseFacts, today: str) -> str:
    """The case summary the agent starts from, as data (rule 14)."""
    placement = facts.placement
    summary = {
        "case_id": facts.case_id,
        "client": facts.client_name,
        "country": placement.country if placement else None,
        "contract_type": placement.contract_type if placement else None,
        "role": placement.role if placement else None,
        "start_date": placement.start_date.isoformat() if placement else None,
        "today": today,
        "candidate_name": facts.candidate.full_name if facts.candidate else None,
        "files": {
            "documents": len(facts.documents),
            "refused": len(facts.refused_files),
            "links_found": len(facts.links),
            "email_body": facts.email_body is not None and bool(facts.email_body.text.strip()),
        },
        "required_items": [
            {"requirement_id": r.requirement_id, "title": r.requirement.title}
            for r in facts.requirements
        ],
    }
    return (
        '<case_summary type="data">\n'
        + json.dumps(summary, indent=2, ensure_ascii=False)
        + "\n</case_summary>\n\nCheck this case with the tools and end by calling propose_route."
    )


def forced_reasons(recorder: RunRecorder) -> list[Reason]:
    """Reasons the gate cannot drop: every review the model asked for and did not withdraw in
    its final proposal (SPEC-38), plus security and several-identities signals the harness adds
    itself when the model did not (R14-4)."""
    reasons = standing_reviews(recorder)
    codes = {r.code for r in reasons}

    def add(code: str, text: str, citation: str) -> None:
        reason = Reason(code=code, text=text, citations=[citation])
        if not any(r.code == code and citation in r.citations for r in reasons):
            reasons.append(reason)
            codes.add(code)

    for reading in recorder.unique_readings():
        key = reading.file_id
        for note in reading.all_notes:
            if note.code is NoteCode.SECURITY:
                add(
                    SECURITY_SUSPECTED_INJECTION,
                    "A document holds text that tries to instruct the system; it was treated "
                    "as data. A compliance lead must review the case.",
                    f"document:{note.document_id or key}",
                )
            elif note.code is NoteCode.SEVERAL_IDENTITIES:
                add(
                    MULTIPLE_IDENTITIES,
                    f"One file holds documents of more than one person: {note.message}",
                    f"document:{note.document_id or key}",
                )
    for document_id, extraction in recorder.extractions.items():
        if extraction.security_flags:
            add(
                SECURITY_SUSPECTED_INJECTION,
                "A document holds text that tries to instruct the system ("
                + ", ".join(sorted({f.kind.value for f in extraction.security_flags}))
                + "); it was treated as data.",
                f"document:{document_id}",
            )
        if extraction.identities_detected > 1:
            add(
                MULTIPLE_IDENTITIES,
                f"The file holds documents of {extraction.identities_detected} people.",
                f"document:{document_id}",
            )
    for check in recorder.checks.values():
        if check.check == "security" and check.outcome is CheckOutcome.FAIL:
            add(
                SECURITY_SUSPECTED_INJECTION,
                "Text that tries to instruct the system was found; it was treated as data.",
                check.check_id,
            )
    return reasons


class AgentHarness:
    def __init__(
        self,
        layer: ModelLayer,
        *,
        registry: ToolRegistry = REGISTRY,
        settings: AgentSettings | None = None,
        prompts: AgentPrompts | PromptLoader | None = None,
        gateway: Any = None,
    ) -> None:
        self.layer = layer
        self.registry = registry
        self.settings = settings or AgentSettings()
        self.gateway = gateway
        """The MCP gateway for the client's approved read tools (SPEC-32); None: no outside
        tools."""
        self._prompts: AgentPrompts | PromptLoader = prompts or PromptLoader.for_dir(
            self.settings.prompts_dir
        )
        self.current_prompts()  # a missing or broken prompt fails at start-up

    def current_prompts(self) -> AgentPrompts:
        """The prompts for the next run: fixed ones (tests), or the current version by label."""
        if isinstance(self._prompts, AgentPrompts):
            return self._prompts
        return AgentPrompts.load(self._prompts)

    @property
    def prompts(self) -> AgentPrompts:
        return self.current_prompts()

    # ----------------------------------------------------------------------------- build

    def build_agent(
        self,
        facts: CaseFacts,
        *,
        model_call_limit: int | None = None,
        tool_overrides: dict[str, bool] | None = None,
        started: float | None = None,
        prompts: AgentPrompts | None = None,
        extra_tools: Sequence[Any] = (),
    ) -> Any:
        specs = self.registry.enabled(facts.client_id, facts.settings.enabled_tools, tool_overrides)
        return self._build(
            specs,
            prompts=prompts or self.current_prompts(),
            tenant_id=facts.tenant_id,
            client_id=facts.client_id,
            case_id=facts.case_id,
            model_call_limit=model_call_limit,
            started=started,
            extra_tools=extra_tools,
        )

    def build_for_export(self) -> Any:
        """The agent with every registered tool, for `exports/agent-graph.*` (no case)."""
        return self._build(
            list(self.registry),
            prompts=self.current_prompts(),
            tenant_id="export",
            client_id="export",
            case_id="EX-0000-0000",
            model_call_limit=None,
        )

    def _build(
        self,
        specs: list[Any],
        *,
        prompts: AgentPrompts,
        tenant_id: str,
        client_id: str,
        case_id: str,
        model_call_limit: int | None,
        started: float | None = None,
        extra_tools: Sequence[Any] = (),
    ) -> Any:
        # The client's approved outside read tools (SPEC-32) come after the registry's; they
        # retry inside the gateway, so the retry middleware leaves them alone.
        tools = [self.registry.langchain_tool(s) for s in specs] + list(extra_tools)
        settings = self.settings
        if model_call_limit is not None:
            settings = settings.model_copy(update={"max_model_calls": max(1, model_call_limit)})
        ours = build_middleware(
            settings=settings,
            tenant_id=tenant_id,
            client_id=client_id,
            case_id=case_id,
            read_only_tools=[s.name for s in specs if s.read_only],
            all_tools=[s.name for s in specs] + [t.name for t in extra_tools],
            started=started,
        )
        layer_stack = with_prompt_variant(self.layer.middleware("agent"), prompts.fallback.text)
        return create_agent(
            model=self.layer.chat_model("agent"),
            tools=tools,
            system_prompt=prompts.primary.text,
            middleware=[*ours, *layer_stack],
            context_schema=ToolContext,
            name="lanyard_agent",
        )

    # ----------------------------------------------------------------------------- run

    async def run(
        self,
        facts: CaseFacts,
        services: ToolServices,
        *,
        run_id: uuid.UUID | None = None,
        clock: Any = None,
        tool_overrides: dict[str, bool] | None = None,
        outside_tools: Sequence[Any] = (),
    ) -> AgentRun:
        recorder = RunRecorder()
        outside = outside_toolset(
            self.gateway, outside_tools, facts=facts, recorder=recorder, caller="agent"
        )
        placement = facts.placement
        ctx = ToolContext(
            tenant_id=facts.tenant_id,
            client_id=facts.client_id,
            case_id=facts.case_id,
            case_version=facts.case_version,
            country=placement.country if placement else facts.settings.country.value,
            contract_type=placement.contract_type if placement else None,
            start_date=placement.start_date if placement else None,
            services=services,
            run=recorder,
            **({"clock": clock} if clock is not None else {}),
        )
        run_id = run_id or run_id_for(facts.case_id, facts.case_version, 1)
        started_at, started = datetime.now(UTC), time.monotonic()
        outcome, error, repairs = RunOutcome.INVALID_OUTPUT, None, 0
        messages: list[BaseMessage] = [HumanMessage(starting_context(facts, ctx.today.isoformat()))]
        config: dict[str, Any] = {
            "recursion_limit": self.settings.max_model_calls * 3 + 25,
            "metadata": {
                "lanyard_case_id": facts.case_id,
                **trace_metadata(case_id=facts.case_id, client_id=facts.client_id),
            },
            "run_name": "lanyard_agent",
        }
        handler = langfuse_callback()
        if handler is not None:
            config["callbacks"] = [handler]
        with (
            agent_span(
                case_id=facts.case_id,
                client_id=facts.client_id,
                tenant_id=facts.tenant_id,
                attributes={
                    "lanyard.agent.run_id": str(run_id),
                    "lanyard.agent.goal": "check the case and propose a route",
                    "lanyard.case.version": facts.case_version,
                    "lanyard.agent.budget.model_calls": self.settings.max_model_calls,
                    "lanyard.agent.budget.tool_calls": self.settings.max_tool_calls,
                    "lanyard.agent.budget.cost_usd": float(self.settings.max_cost_usd),
                },
            ) as span,
            model_run() as ledger,
        ):
            trace_id, span_id = current_trace_ids()
            # The task as the agent got it; the model calls below show the full prompts.
            set_io(span, input={"case_id": facts.case_id, "task": messages[0].content})
            ledger.client_id = facts.client_id
            # Fetched inside the run, so a bundled (fallback) prompt marks it degraded.
            prompts = self.current_prompts()
            config["metadata"][META_PROMPT_NAME] = prompts.primary.name
            config["metadata"][META_PROMPT_VERSION] = prompts.primary.version
            try:
                while True:
                    remaining = self.settings.max_model_calls - len(ledger.calls)
                    if remaining <= 0:
                        recorder.budget_hit = recorder.budget_hit or "model_calls"
                        break
                    agent = self.build_agent(
                        facts,
                        model_call_limit=remaining,
                        tool_overrides=tool_overrides,
                        started=started,
                        prompts=prompts,
                        extra_tools=outside.langchain_tools() if outside is not None else (),
                    )
                    result = await agent.ainvoke({"messages": messages}, config=config, context=ctx)
                    messages = list(result.get("messages", messages))
                    if recorder.budget_hit or recorder.proposals:
                        break
                    if repairs >= self.settings.repair_attempts:
                        break
                    repairs += 1
                    repair_text = self._repair_message(recorder)
                    messages.append(HumanMessage(repair_text))
                    trail = RUN_TRAIL.get()
                    if trail is not None:
                        await trail.repair(repair_text)
                    log.info("agent ended without a proposal; asking once more")
            except ModelUnavailable as exc:
                outcome, error = RunOutcome.MODEL_UNAVAILABLE, str(exc)
            except ModelRefused as exc:
                outcome, error = RunOutcome.MODEL_REFUSED, str(exc)
            except GraphRecursionError:
                recorder.budget_hit = recorder.budget_hit or "steps"
            except LlmError as exc:
                outcome, error = RunOutcome.INVALID_OUTPUT, f"{type(exc).__name__}: {exc}"
            else:
                error = None
            proposal: ProposedRoute | None = None
            if outcome not in (RunOutcome.MODEL_UNAVAILABLE, RunOutcome.MODEL_REFUSED):
                if recorder.budget_hit:
                    outcome = RunOutcome.BUDGET
                elif recorder.proposals:
                    proposal = to_proposed_route(recorder.proposals[-1], recorder, facts)
                    outcome = RunOutcome.PROPOSED
                else:
                    outcome = RunOutcome.INVALID_OUTPUT
                    error = error or "the run ended without an accepted propose_route call"
            _record_run_span(span, outcome, proposal, recorder, ledger, repairs)
            set_io(
                span,
                output={
                    "outcome": outcome.value,
                    "proposal": proposal.model_dump(mode="json") if proposal else None,
                    "error": error,
                    "model_calls": len(ledger.calls),
                    "tool_calls": len(recorder.tool_calls),
                },
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        degraded = list(recorder.degraded_reasons)
        for reason in ledger.degraded_reasons:
            if reason not in degraded:
                degraded.append(reason)
        if ledger.degraded and not degraded:
            degraded.append("a fallback model was used")
        run = AgentRun(
            run_id=run_id,
            outcome=outcome,
            proposal=proposal,
            forced_reasons=forced_reasons(recorder),
            recorder=recorder,
            ledger=ledger,
            started_at=started_at,
            ended_at=datetime.now(UTC),
            duration_ms=duration_ms,
            versions=self.versions(facts, recorder, ledger, prompts),
            error=error,
            repairs=repairs,
            degraded_reasons=degraded,
            trace_id=trace_id,
            span_id=span_id,
        )
        _count_run(run, facts.client_id)
        await _trail_end(run)
        log.info(
            "agent run finished",
            extra={
                "case_id": facts.case_id,
                "outcome": outcome.value,
                "model_calls": len(ledger.calls),
                "tool_calls": len(recorder.tool_calls),
                "degraded": run.degraded,
                "budget_hit": recorder.budget_hit,
                "repairs": repairs,
            },
        )
        return run

    @staticmethod
    def _repair_message(recorder: RunRecorder) -> str:
        problems = recorder.rejections[-1] if recorder.rejections else []
        lines = "\n".join(f"- {p}" for p in problems) or "- no propose_route call was made"
        return (
            "Your run ended without an accepted proposal. Problems:\n"
            f"{lines}\n"
            "Fix them and call propose_route now. The run ends only with propose_route."
        )

    def versions(
        self,
        facts: CaseFacts,
        recorder: RunRecorder,
        ledger: RunLedger,
        used: AgentPrompts | None = None,
    ) -> VersionsUsed:
        used = used or self.current_prompts()
        snapshots = dict(ledger.snapshots) or {
            "agent": self.layer.config.role("agent").primary.model
        }
        prompts: dict[str, int] = {used.primary.name: used.primary.version}
        if any(call.provider == "anthropic" and call.role == "agent" for call in ledger.calls):
            prompts[used.fallback.name] = used.fallback.version
        for name, version in ledger.prompt_versions.items():
            prompts[name] = version
        for reading in recorder.unique_readings():
            for document in reading.documents:
                for ref in document.prompts:
                    prompt_name, _, prompt_version = ref.rpartition("@")
                    if prompt_name and prompt_version.isdigit():
                        prompts[prompt_name] = int(prompt_version)
        if recorder.drafts:
            prompts[used.draft.name] = used.draft.version
        client_layer = facts.rule_set_versions.get(f"client:{facts.client_id}")
        agency_layer = facts.rule_set_versions.get("agency:shared")
        policy = {
            chunk.document_title[:200]: chunk.document_version for chunk in recorder.chunks.values()
        }
        policy.update({f"rules:{k}"[:200]: str(v) for k, v in facts.rule_set_versions.items()})
        return VersionsUsed(
            rule_set_version=client_layer or agency_layer,
            settings_version=facts.settings_version,
            model_snapshots={k[:63]: v[:200] for k, v in snapshots.items()},
            prompt_versions=prompts,
            index_versions=dict(recorder.index_versions),
            policy_versions=policy,
            tool_versions=recorder.tool_versions,
        )


def _record_run_span(
    span: Any,
    outcome: RunOutcome,
    proposal: ProposedRoute | None,
    recorder: RunRecorder,
    ledger: RunLedger,
    repairs: int,
) -> None:
    """Budget used, proposed route and degraded flag on the `invoke_agent` span (section 23)."""
    cost = ledger.cost_summary(tool_calls=len(recorder.tool_calls), duration_ms=0)
    set_attributes(
        span,
        {
            "lanyard.agent.outcome": outcome.value,
            "lanyard.agent.proposed_route": proposal.route.value if proposal else None,
            "lanyard.agent.steps": len(ledger.calls) + len(recorder.tool_calls),
            "lanyard.agent.model_calls": len(ledger.calls),
            "lanyard.agent.tool_calls": len(recorder.tool_calls),
            "lanyard.agent.repairs": repairs,
            "lanyard.agent.budget_hit": recorder.budget_hit,
            "lanyard.agent.cost_usd": float(cost.cost_usd),
            "lanyard.agent.degraded": bool(recorder.degraded_reasons or ledger.degraded),
            "lanyard.agent.degraded_reasons": [
                *recorder.degraded_reasons,
                *ledger.degraded_reasons,
            ],
            "gen_ai.usage.input_tokens": cost.tokens_in,
            "gen_ai.usage.output_tokens": cost.tokens_out,
        },
    )


async def _trail_end(run: AgentRun) -> None:
    """The proposal and how the run ended, on the run's trail (SPEC-33)."""
    trail = RUN_TRAIL.get()
    if trail is None:
        return
    if run.proposal is not None:
        await trail.proposal(run.proposal, drafts=len(run.recorder.drafts))
    cost = run.cost
    await trail.end(
        outcome=run.outcome.value,
        model_calls=cost.model_calls,
        tool_calls=cost.tool_calls,
        cost_usd=Decimal(str(cost.cost_usd)),
        duration_ms=run.duration_ms,
        degraded=run.degraded,
        fallback_used=any(call.degraded for call in run.ledger.calls),
        budget_hit=run.budget_hit,
        repairs=run.repairs,
    )


def _count_run(run: AgentRun, client_id: str) -> None:
    """Agent-run metrics behind the dashboard: outcomes, degraded share, budget hits, cost."""
    labels = {
        "client_id": client_id,
        "outcome": run.outcome.value,
        "route": run.proposal.route.value if run.proposal else "none",
        "degraded": str(run.degraded).lower(),
        "budget_hit": run.budget_hit or "none",
    }
    m.agent_runs.add(1, labels)
    m.agent_run_cost.record(float(run.cost.cost_usd), {"client_id": client_id})


def system_check_id(run_id: uuid.UUID, what: str) -> str:
    return make_check_id(what, str(run_id))


__all__: Sequence[str] = (
    "AgentHarness",
    "AgentRun",
    "RunOutcome",
    "forced_reasons",
    "run_id_for",
    "starting_context",
)
