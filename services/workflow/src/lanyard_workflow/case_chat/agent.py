"""One turn of the case copilot (SPEC-35, ADR-0054).

A base LangChain agent (`langchain.agents.create_agent`) on the same model layer as the case
agent and the knowledge agent (`py_common.llm`: the `agent` role with its fallback, retry and
rate limit), with the prompt `lanyard/copilot/system` (primary and fallback variants).

Why not Deep Agents: ADR-0048 checked `deepagents.create_deep_agent` for this design. Its
harness adds planning, a filesystem with write tools and sub-agents by default; this agent must
have exactly its read and proposal tools and nothing that writes (rule 8). The case agent and
the knowledge agent are base agents on the same middleware, so this one is too.

LangChain practice followed here:
- the case, the asker and the turn's state reach the tools through the runtime context
  (`context_schema=CopilotContext`, `ToolRuntime`), never through a model argument;
- budgets are middleware: `ModelCallLimitMiddleware` (ends the run), `ToolCallLimitMiddleware`
  (refuses further calls, so the model answers from what it has) and `ToolErrorMiddleware`;
- human review is not a resumed graph interrupt: a proposed action is a stored card, and the
  person's Confirm runs it later in the API under their own identity (ADR-0054). Nothing with
  an effect runs in this process, so replaying a turn repeats no side effect.

Budgets per turn: `CASE_CHAT_MAX_MODEL_CALLS`, `CASE_CHAT_MAX_TOOL_CALLS`,
`CASE_CHAT_MAX_PROPOSALS` cards and `CASE_CHAT_TIMEOUT_S` seconds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from lanyard_contracts.api import KnowledgeChatStatus
from lanyard_contracts.case_chat import CaseChatStepKind, CaseCitation, CaseCitationKind
from py_common.db import Database
from py_common.llm import LlmError, ModelLayer, model_run
from py_common.masking import mask
from py_common.prompts import Prompt
from py_common.telemetry import current_trace_ids, set_io, start_span
from py_common.telemetry import genai as g
from py_common.telemetry.langfuse import langfuse_callback, trace_metadata
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from lanyard_workflow.agent.middleware import tool_error_message, with_prompt_variant
from lanyard_workflow.case_chat.case_data import CaseSnapshot, load_snapshot
from lanyard_workflow.case_chat.store import CaseTurn, CaseTurnWriter
from lanyard_workflow.case_chat.tools import (
    TAG_LETTERS,
    CopilotContext,
    CopilotSettingsView,
    CopilotState,
    copilot_tools,
)
from lanyard_workflow.chat.citations import check_answer
from lanyard_workflow.chat.policy import PolicyToolkit, citation_of
from lanyard_workflow.mcp import registry as mcp_registry
from lanyard_workflow.mcp.agent_tools import McpToolset, OutsideCall
from lanyard_workflow.mcp.gateway import CallBudget
from lanyard_workflow.mcp.mapping import CaseValues, load_case_values

log = logging.getLogger(__name__)

PROMPT = "lanyard/copilot/system"
NOT_FOUND = "I could not find that in this case's record."
TRACE_NAME = "case-chat"


class CaseChatSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CASE_CHAT_", extra="ignore")

    max_tool_calls: int = Field(default=10, ge=1, le=30)
    max_model_calls: int = Field(default=8, ge=2, le=30)
    max_proposals: int = Field(default=3, ge=0, le=10)
    timeout_s: float = Field(default=60.0, gt=0, le=300)
    action_ttl_s: int = Field(default=900, ge=60, le=86_400)
    max_passage_chars: int = Field(default=4000, ge=500, le=20_000)


@dataclass
class CopilotResult:
    status: KnowledgeChatStatus
    answer: str | None
    citations: list[CaseCitation]
    card_citations: dict[uuid.UUID, list[int]]
    model_calls: int
    cost_usd: Decimal | None
    error: str | None = None
    trace_id: str | None = None


def _cards_answer(count: int) -> str:
    return (
        f"I prepared {count} card{'s' if count != 1 else ''} below. Nothing happens until you "
        "confirm."
    )


class CopilotAgent:
    def __init__(
        self,
        *,
        layer: ModelLayer,
        policy: PolicyToolkit,
        db: Database,
        prompt: Callable[[], Prompt],
        settings: CaseChatSettings | None = None,
        clock: Callable[[], datetime] | None = None,
        gateway: Any = None,
    ) -> None:
        self.layer = layer
        self.policy = policy
        self.db = db
        self.prompt = prompt
        self.settings = settings or CaseChatSettings()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.tools = copilot_tools()
        self.gateway = gateway
        """The MCP gateway for the client's approved read tools (SPEC-32); None: none."""

    # ----------------------------------------------------------------------------- build

    def build(self, prompt: Prompt, extra_tools: Sequence[Any] = ()) -> Any:
        budgets: list[AgentMiddleware[Any, Any, Any]] = [
            ModelCallLimitMiddleware(run_limit=self.settings.max_model_calls, exit_behavior="end"),
            # "continue": a call past the limit is refused with a message, so the model answers
            # from what it has (the "end" behaviour only supports a single tool).
            ToolCallLimitMiddleware(run_limit=self.settings.max_tool_calls),
            ToolErrorMiddleware(tool_error_message),
        ]
        layer_stack = with_prompt_variant(
            self.layer.middleware("agent"), prompt.variant("fallback").text
        )
        return create_agent(
            model=self.layer.chat_model("agent"),
            tools=[*self.tools, *extra_tools],
            system_prompt=prompt.text,
            middleware=[*budgets, *layer_stack],
            context_schema=CopilotContext,
            name="lanyard_case_copilot",
        )

    def messages(self, turn: CaseTurn, snapshot: CaseSnapshot) -> list[BaseMessage]:
        context = {
            "case": snapshot.case_id,
            "state": snapshot.state,
            "client": snapshot.client_name,
            "today": self.clock().date().isoformat(),
            "asker_role": turn.role,
        }
        out: list[BaseMessage] = []
        for question, answer in turn.history:
            out.append(HumanMessage(f'<question type="data">{question}</question>'))
            out.append(AIMessage(answer))
        out.append(
            HumanMessage(
                '<context type="data">\n'
                + json.dumps(context, ensure_ascii=False)
                + '\n</context>\n<question type="data">'
                + turn.question
                + "</question>"
            )
        )
        return out

    def _outside(
        self,
        turn: CaseTurn,
        snapshot: CaseSnapshot,
        tools: list[Any],
        values: CaseValues | None,
        writer: CaseTurnWriter,
    ) -> list[Any]:
        """The client's approved outside read tools for this turn (SPEC-32); never a write."""
        if not tools or self.gateway is None or snapshot.client_id is None:
            return []

        async def told(call: OutsideCall) -> None:
            label = (
                f"Asked the outside tool {call.name.removeprefix('mcp__')}"
                if call.outcome == "ok"
                else f"An outside tool was not available ({call.outcome})"
            )
            await writer.step(CaseChatStepKind.CHECK, label[:300])

        toolset = McpToolset(
            gateway=self.gateway,
            tools=tools,
            tenant_id=turn.tenant_id,
            client_id=snapshot.client_id,
            case_id=snapshot.case_id,
            caller="copilot",
            budget=CallBudget(self.gateway.settings.case_call_budget),
            values=lambda: values or CaseValues(),
            on_call=told,
        )
        return toolset.langchain_tools()

    # ----------------------------------------------------------------------------- run

    async def answer(self, turn: CaseTurn, writer: CaseTurnWriter) -> CopilotResult:
        async with self.db.transaction(turn.tenant_id) as conn:
            snapshot = await load_snapshot(conn, turn.case_id)
            outside_tools = (
                await mcp_registry.enabled_tools(conn, snapshot.client_id, kind="read")
                if self.gateway is not None and snapshot is not None and snapshot.client_id
                else []
            )
            values = await load_case_values(conn, turn.case_id) if outside_tools else None
        if snapshot is None:
            return CopilotResult(
                status=KnowledgeChatStatus.FAILED,
                answer=None,
                citations=[],
                card_citations={},
                model_calls=0,
                cost_usd=None,
                error="This case no longer exists.",
            )
        state = CopilotState()
        context = CopilotContext(
            turn=turn,
            snapshot=snapshot,
            state=state,
            writer=writer,
            policy=self.policy,
            db=self.db,
            settings=CopilotSettingsView(
                max_proposals=self.settings.max_proposals,
                action_ttl_s=self.settings.action_ttl_s,
            ),
            clock=self.clock,
        )
        prompt = self.prompt()
        config: dict[str, Any] = {
            "recursion_limit": self.settings.max_model_calls * 3 + 10,
            "metadata": {
                **trace_metadata(
                    case_id=snapshot.case_id,
                    client_id=snapshot.client_id or "triage",
                    tags=["copilot"],
                ),
                "lanyard_case_chat_turn": str(turn.turn_id),
                "prompt_name": prompt.name,
                "prompt_version": prompt.version,
            },
            "run_name": TRACE_NAME,
        }
        handler = langfuse_callback()
        if handler is not None:
            config["callbacks"] = [handler]
        status, text_out, error = KnowledgeChatStatus.FAILED, "", None
        with (
            start_span(
                "case_chat",
                {
                    g.LF_TRACE_NAME: TRACE_NAME,
                    g.LF_SESSION_ID: snapshot.case_id,
                    g.LF_OBSERVATION_TYPE: "agent",
                    g.CASE_ID: snapshot.case_id,
                    g.CLIENT_ID: snapshot.client_id,
                    g.TENANT_ID: turn.tenant_id,
                    "lanyard.case_chat.turn_id": str(turn.turn_id),
                },
            ) as span,
            model_run() as ledger,
        ):
            set_io(span, input={"question": mask(turn.question), "case_id": snapshot.case_id})
            trace_id, _ = current_trace_ids()
            ledger.client_id = snapshot.client_id or "triage"
            try:
                agent = self.build(
                    prompt, self._outside(turn, snapshot, outside_tools, values, writer)
                )
                result = await asyncio.wait_for(
                    agent.ainvoke(
                        {"messages": self.messages(turn, snapshot)},
                        config=config,
                        context=context,
                    ),
                    timeout=self.settings.timeout_s,
                )
                last = result["messages"][-1] if result.get("messages") else None
                text_out = last.text if isinstance(last, AIMessage) and not last.tool_calls else ""
            except TimeoutError:
                error = f"The answer took longer than {int(self.settings.timeout_s)} seconds."
            except LlmError as exc:
                error = "The model is unavailable right now; try again shortly."
                log.warning("copilot model error", extra={"error": type(exc).__name__})
            model_calls = len(ledger.calls)
            cost = ledger.cost_usd
            citations, card_citations, answer = self._ground(state, writer, text_out)
            if error is None:
                status = (
                    KnowledgeChatStatus.ANSWERED
                    if answer != NOT_FOUND
                    else KnowledgeChatStatus.NO_ANSWER
                )
            set_io(
                span,
                output={
                    "status": status.value,
                    "answer": mask(answer or error or ""),
                    "cards": [str(c) for c in state.cards],
                },
            )
        if error is None:
            await writer.step(
                CaseChatStepKind.CHECK,
                f"Checked every claim against its source: {len(citations)} source"
                f"{'s' if len(citations) != 1 else ''} kept",
            )
        await writer.step(
            CaseChatStepKind.MODEL,
            f"{model_calls} model call{'s' if model_calls != 1 else ''} · ${cost:.4f}",
        )
        log.info(
            "copilot answered",
            extra={
                "turn_id": str(turn.turn_id),
                "case_id": snapshot.case_id,
                "status": status.value,
                "tool_calls": state.tool_calls,
                "cards": len(state.cards),
                "refused": len(state.refused),
                "model_calls": model_calls,
                "question": mask(turn.question)[:200],
            },
        )
        return CopilotResult(
            status=status,
            answer=answer if error is None else None,
            citations=citations,
            card_citations=card_citations,
            model_calls=model_calls,
            cost_usd=cost,
            error=error,
            trace_id=trace_id,
        )

    # ------------------------------------------------------------------------ grounding

    def _ground(
        self, state: CopilotState, writer: CaseTurnWriter, text_out: str
    ) -> tuple[list[CaseCitation], dict[uuid.UUID, list[int]], str]:
        """Keep only grounded sentences, number the citations, and point each card at them."""
        checked = check_answer(text_out or "", state.sources(), letters=TAG_LETTERS)
        order = list(checked.cited)
        cards = {action_id: card for action_id, card in writer.cards}
        for card in cards.values():
            for tag in card.citations:
                if tag not in order:
                    order.append(tag)
        citations = [self._citation(state, tag) for tag in order]
        numbers = {tag: index + 1 for index, tag in enumerate(order)}
        card_citations = {
            action_id: [numbers[t] for t in card.citations if t in numbers]
            for action_id, card in cards.items()
        }
        if checked.answer is not None:
            answer = checked.answer
        elif cards:
            answer = _cards_answer(len(cards))
        else:
            answer = NOT_FOUND
        return citations, card_citations, answer

    @staticmethod
    def _citation(state: CopilotState, tag: str) -> CaseCitation:
        if tag in state.facts:
            return state.facts[tag].citation
        passage = state.passages.get(tag)
        if passage is not None:
            cited = citation_of(passage.hit)
            place = ", ".join(
                part
                for part in (
                    f"section {cited.clause}" if cited.clause else None,
                    f"page {cited.page}" if cited.page else None,
                )
                if part
            )
            return CaseCitation(
                kind=CaseCitationKind.POLICY,
                label=f"{cited.document_title} {cited.document_version}"
                + (f", {place}" if place else ""),
                detail=passage.hit.chunk.text[:2000],
                document_id=cited.document_id,
                chunk_id=cited.chunk_id,
                chunk_index=cited.chunk_index,
                page=cited.page,
            )
        return CaseCitation(
            kind=CaseCitationKind.RULE,
            label=f"Rule: {state.rule_titles.get(tag, tag)}"[:200],
            detail=state.rules.get(tag, "")[:2000] or None,
        )
