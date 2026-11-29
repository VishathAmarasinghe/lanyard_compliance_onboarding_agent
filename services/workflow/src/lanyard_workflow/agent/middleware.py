"""The harness's own middleware (architecture section 9): tenant context, degraded flag,
citation guard and budgets, around LangChain's limits and the model layer's stack.

Order, outermost first (`build_middleware`):

    ActivityStepsMiddleware      each tool call shown live on the activity board (SPEC-29)
    RunEventsMiddleware          thoughts, notes and tool steps saved to the run trail (SPEC-33)
    TenantContextMiddleware      the server-side context is present and is this case's
    WallClockAndCostBudget       wall-clock and cost caps, before every model call
    RecordingModelCallLimit      ModelCallLimitMiddleware(run_limit, exit 'end'), noted
    RecordingToolCallLimit x2    every tool, and a tighter one on read_document
    CitationGuardMiddleware      a proposal must cite what this run retrieved
    ToolErrorMiddleware          tool exceptions become messages the model can act on
    ToolRetryMiddleware          read-only tools only, transient errors only
    ContextEditingMiddleware     older tool outputs cleared on long runs
    DegradedFlagMiddleware       a fallback model, noted on the run
    HumanInTheLoopMiddleware     every registered tool set to False (no write tools exist)
    -- the model layer (SPEC-10) --
    RoleFallbackMiddleware, PromptVariantMiddleware, RefusalGuard, ProviderRules,
    AnthropicPromptCaching, ModelRetry, RateLimit
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelRequest,
    ModelResponse,
    ToolCallLimitMiddleware,
    ToolCallRequest,
    ToolErrorMiddleware,
    ToolRetryMiddleware,
    hook_config,
)
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import Command
from lanyard_agent_tools import (
    ProposalInput,
    ProposalRejected,
    RunRecorder,
    ToolServices,
    validate_proposal,
)
from lanyard_tool_registry import ToolContext, ToolError, ToolUnavailable
from lanyard_workflow.activity import LIVE_STEPS
from lanyard_workflow.agent.events import RunEventsMiddleware
from lanyard_workflow.agent.settings import AgentSettings
from py_common.llm import current_run
from py_common.llm.middleware import RoleFallbackMiddleware, provider_of
from py_common.masking import mask
from pydantic import ValidationError

log = logging.getLogger(__name__)

PROPOSE = "propose_route"
READ = "read_document"


def _context(runtime: Any) -> ToolContext | None:
    ctx = getattr(runtime, "context", None)
    return ctx if isinstance(ctx, ToolContext) else None


def _recorder(runtime: Any) -> RunRecorder | None:
    ctx = _context(runtime)
    return ctx.run if ctx is not None and isinstance(ctx.run, RunRecorder) else None


class ActivityStepsMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Shows each tool call on the activity board while the run goes on (SPEC-29): a running
    step when the call starts, finished when it returns. Only the tool's name and whether it
    worked are written, never its arguments or its result. Outermost, so retries count as one
    call. A no-op outside a Checking pass (no `LIVE_STEPS`)."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = []

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        live = LIVE_STEPS.get()
        if live is None:
            return await handler(request)
        steps = await live.started(str(request.tool_call["name"]))
        try:
            result = await handler(request)
        except BaseException:
            await live.finished(steps, ok=False, detail="The tool failed")
            raise
        failed = isinstance(result, ToolMessage) and result.status == "error"
        await live.finished(
            steps, ok=not failed, detail="The tool reported a problem" if failed else None
        )
        return result


class TenantContextMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Refuses to run a tool without this case's server-side context (section 9)."""

    def __init__(self, *, tenant_id: str, client_id: str, case_id: str) -> None:
        super().__init__()
        self.expected = (tenant_id, client_id, case_id)
        self.tools = []

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        ctx = _context(request.runtime)
        if ctx is None or (ctx.tenant_id, ctx.client_id, ctx.case_id) != self.expected:
            log.error("tool call without this case's context", extra={"security_event": "ctx"})
            return ToolMessage(
                content="This tool cannot run outside its case.",
                tool_call_id=request.tool_call["id"] or "",
                name=request.tool_call["name"],
                status="error",
            )
        return await handler(request)


class WallClockAndCostBudget(AgentMiddleware[AgentState[Any], Any, Any]):
    """Ends the run before a model call once the run's time or spend is used up."""

    def __init__(
        self, *, max_seconds: float, max_cost_usd: Decimal, started: float | None = None
    ) -> None:
        super().__init__()
        self.max_seconds = max_seconds
        self.max_cost_usd = max_cost_usd
        self.started = started if started is not None else time.monotonic()
        self.tools = []

    @hook_config(can_jump_to=["end"])
    async def abefore_model(
        self, state: AgentState[Any], runtime: Runtime[Any]
    ) -> dict[str, Any] | None:
        hit = None
        if time.monotonic() - self.started > self.max_seconds:
            hit = "wall_clock"
        ledger = current_run()
        if ledger is not None and ledger.cost_usd > self.max_cost_usd:
            hit = "cost"
        if hit is None:
            return None
        recorder = _recorder(runtime)
        if recorder is not None and recorder.budget_hit is None:
            recorder.budget_hit = hit
        log.warning("agent budget reached", extra={"budget": hit})
        return {"jump_to": "end", "messages": [AIMessage(content=f"Budget reached: {hit}.")]}


class RecordingModelCallLimit(ModelCallLimitMiddleware[Any, Any]):
    """`ModelCallLimitMiddleware` that notes which budget ended the run (reason "budget")."""

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: Any, runtime: Runtime[Any]) -> dict[str, Any] | None:
        result = self.before_model(state, runtime)
        if result and result.get("jump_to") == "end":
            recorder = _recorder(runtime)
            if recorder is not None and recorder.budget_hit is None:
                recorder.budget_hit = "model_calls"
        return result


class RecordingToolCallLimit(ToolCallLimitMiddleware[Any, Any]):
    """`ToolCallLimitMiddleware` with exit 'end', noting the budget it hit."""

    @property
    def name(self) -> str:
        return f"RecordingToolCallLimit[{self.tool_name or 'all'}]"

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state: Any, runtime: Runtime[Any]) -> dict[str, Any] | None:
        result = await super().aafter_model(state, runtime)
        if result and result.get("jump_to") == "end":
            recorder = _recorder(runtime)
            if recorder is not None and recorder.budget_hit is None:
                recorder.budget_hit = f"tool_calls:{self.tool_name or 'all'}"
        return result


class CitationGuardMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Checks a `propose_route` call before it runs: a reason that cites nothing this run
    retrieved (or quotes words its source does not contain) is rejected with the problems,
    so the model can fix it (SPEC-14 commit 5)."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = []

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        if request.tool_call["name"] != PROPOSE:
            return await handler(request)
        ctx = _context(request.runtime)
        if ctx is None or not isinstance(ctx.services, ToolServices):
            return await handler(request)
        recorder = ctx.run if isinstance(ctx.run, RunRecorder) else RunRecorder()
        try:
            proposal = ProposalInput.model_validate(request.tool_call["args"])
        except ValidationError as error:
            problems = [
                f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                for e in error.errors(include_url=False, include_input=False)[:10]
            ]
        else:
            problems = validate_proposal(proposal, recorder, ctx.services.facts)
        if not problems:
            return await handler(request)
        recorder.rejections.append(problems)
        log.info("proposal rejected by the citation guard", extra={"problems": len(problems)})
        return ToolMessage(
            content=str(ProposalRejected(problems)),
            tool_call_id=request.tool_call["id"] or "",
            name=PROPOSE,
            status="error",
        )


class DegradedFlagMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Notes on the run that a fallback model answered (the gate removes automatic Ready)."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = []

    async def aafter_model(
        self, state: AgentState[Any], runtime: Runtime[Any]
    ) -> dict[str, Any] | None:
        # Only a call a fallback model answered: the ledger's other degraded reasons (the
        # reranker, embeddings, a bundled prompt) reach the run through the harness with their
        # own text, and must not read as a model fallback.
        ledger = current_run()
        fell_back = ledger is not None and any(call.degraded for call in ledger.calls)
        if state.get("model_degraded") or fell_back:
            recorder = _recorder(runtime)
            if recorder is not None:
                recorder.mark_degraded("agent: a fallback model was used")
        return None


class PromptVariantMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Inside the model layer's fallback: an Anthropic request gets the fallback variant of the
    system prompt, written for a provider that cannot be forced to call a tool (R14-7)."""

    def __init__(self, fallback_prompt: str) -> None:
        super().__init__()
        self.fallback_prompt = fallback_prompt
        self.tools = []

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[ModelResponse[Any]]],
    ) -> ModelResponse[Any]:
        if provider_of(request.model) == "anthropic":
            request = request.override(system_message=SystemMessage(content=self.fallback_prompt))
        return await handler(request)


def tool_error_message(error: Exception, request: ToolCallRequest) -> str | None:
    """Tool exceptions become messages; programming errors are masked and logged."""
    name = request.tool_call["name"]
    if isinstance(error, ToolUnavailable):
        return f"{name} is unavailable right now ({error}). If it matters, request_human_review."
    if isinstance(error, ToolError):
        return str(error)
    if isinstance(error, ValidationError):
        first = error.errors(include_url=False, include_input=False)[0]
        return f"invalid arguments for {name}: {first['msg']}"
    log.exception("tool failed unexpectedly", extra={"tool": name})
    return f"{name} failed unexpectedly ({type(error).__name__}: {mask(str(error))[:200]})."


def _retryable(error: Exception) -> bool:
    return isinstance(error, ToolUnavailable | TimeoutError | ConnectionError)


def build_middleware(
    *,
    settings: AgentSettings,
    tenant_id: str,
    client_id: str,
    case_id: str,
    read_only_tools: list[str],
    all_tools: list[str],
    started: float | None = None,
) -> list[AgentMiddleware[Any, Any, Any]]:
    """`started` is the run's start (monotonic), so a repair turn shares the run's time."""
    return [
        ActivityStepsMiddleware(),
        RunEventsMiddleware(),
        TenantContextMiddleware(tenant_id=tenant_id, client_id=client_id, case_id=case_id),
        WallClockAndCostBudget(
            max_seconds=settings.max_seconds, max_cost_usd=settings.max_cost_usd, started=started
        ),
        RecordingModelCallLimit(run_limit=settings.max_model_calls, exit_behavior="end"),
        RecordingToolCallLimit(run_limit=settings.max_tool_calls, exit_behavior="end"),
        RecordingToolCallLimit(
            tool_name=READ, run_limit=settings.max_read_document_calls, exit_behavior="end"
        ),
        CitationGuardMiddleware(),
        ToolErrorMiddleware(tool_error_message),
        ToolRetryMiddleware(
            max_retries=settings.tool_retry_max,
            tools=list(read_only_tools),
            retry_on=_retryable,
            on_failure="error",
            initial_delay=0.5,
            max_delay=5.0,
        ),
        ContextEditingMiddleware(
            edits=[
                ClearToolUsesEdit(
                    trigger=settings.context_trigger_tokens,
                    keep=settings.context_keep_tool_results,
                    exclude_tools=("get_client_rules", "list_attachments", PROPOSE),
                )
            ]
        ),
        DegradedFlagMiddleware(),
        # No agent tool can write. Write-capable MCP tools (SPEC-19) will be set to True here
        # with a `when` predicate on risky arguments; read tools stay False (section 15).
        HumanInTheLoopMiddleware(interrupt_on=dict.fromkeys(all_tools, False)),
    ]


def with_prompt_variant(
    layer_stack: list[AgentMiddleware[Any, Any, Any]], fallback_prompt: str
) -> list[AgentMiddleware[Any, Any, Any]]:
    """The model layer's stack with the prompt variant just inside the fallback switch."""
    stack = list(layer_stack)
    for index, item in enumerate(stack):
        if isinstance(item, RoleFallbackMiddleware):
            stack.insert(index + 1, PromptVariantMiddleware(fallback_prompt))
            return stack
    return [PromptVariantMiddleware(fallback_prompt), *stack]
