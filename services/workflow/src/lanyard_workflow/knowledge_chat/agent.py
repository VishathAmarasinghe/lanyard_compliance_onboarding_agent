"""One turn of the knowledge test agent (SPEC-31 build 5, ADR-0048).

A base LangChain agent (`langchain.agents.create_agent`), like the case agent and on the same
model layer (`py_common.llm`, the `agent` role with its fallback, retry and rate limit), with the
prompt `lanyard/knowledge/test` from the prompt registry. Deep Agents is not used: its harness
adds filesystem and planning tools, and this agent must have exactly three read tools.

Tools (every scope argument comes from the stored turn, never from the model):

- `get_rules_for_context`: the country, agency and client layers in effect on the date, the
  same data as the case agent's `get_client_rules`, without a case;
- `search_policy`: the case agent's retrieval (`lanyard_search_policy`), limited to the selected
  document versions, the client, country, contract type and date; without the reranker unless
  `KNOWLEDGE_CHAT_RERANK` is on, so hits keep their fused order and no threshold applies;
- `read_passage`: the full text of a passage this turn found, with its neighbours.

Budgets per turn: at most `KNOWLEDGE_CHAT_MAX_TOOL_CALLS` tool calls (further calls are refused
with a message, so the model answers from what it has), `KNOWLEDGE_CHAT_MAX_MODEL_CALLS` model
calls, and `KNOWLEDGE_CHAT_TIMEOUT_S` seconds. Document text is data (rule 14); every claim must
cite what it rests on (`citations`); logs carry no question text unmasked (rule 12).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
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
from langchain_core.tools import StructuredTool
from lanyard_contracts.api import (
    KnowledgeChatStatus,
    KnowledgeChatStepKind,
    KnowledgeCitation,
    RetrievalDetail,
)
from lanyard_search_policy import PolicySearch
from py_common.db import Database
from py_common.llm import LlmError, ModelLayer, model_run
from py_common.masking import mask
from py_common.prompts import Prompt
from py_common.telemetry import current_trace_ids, start_span
from py_common.telemetry.langfuse import langfuse_callback
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import AsyncQdrantClient

from lanyard_workflow.agent.middleware import tool_error_message, with_prompt_variant
from lanyard_workflow.chat.policy import (
    PolicyScope,
    PolicyState,
    PolicyToolkit,
    citation_of,
)
from lanyard_workflow.knowledge_chat.citations import NOT_FOUND, check_answer
from lanyard_workflow.knowledge_chat.store import Turn, TurnWriter

log = logging.getLogger(__name__)

PROMPT = "lanyard/knowledge/test"


class KnowledgeChatSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KNOWLEDGE_CHAT_", extra="ignore")

    max_tool_calls: int = Field(default=6, ge=1, le=20)
    max_model_calls: int = Field(default=8, ge=2, le=30)
    timeout_s: float = Field(default=60.0, gt=0, le=300)
    max_passage_chars: int = Field(default=4000, ge=500, le=20_000)
    rerank: bool = False
    """Rescore search hits with the cross-encoder. Off: the drawer keeps the fused order, so a
    question answers in seconds instead of timing out after two or three 20-second searches. The
    case agent and the case copilot always rerank."""


# ------------------------------------------------------------------------------- tool inputs


class NoArguments(BaseModel):
    pass


class SearchArgs(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=500,
        description="One short question about one item, by its title, abbreviations written out.",
    )


class ReadArgs(BaseModel):
    tag: str = Field(pattern=r"^P\d{1,3}$", description="The tag of a passage you found, e.g. P2.")


# ------------------------------------------------------------------------------- turn state


@dataclass
class TurnState(PolicyState):
    """What one turn found (the shared policy state) and how many tools it called."""

    tool_calls: int = 0


@dataclass
class TurnResult:
    status: KnowledgeChatStatus
    answer: str | None
    citations: list[KnowledgeCitation]
    retrieval: list[RetrievalDetail]
    model_calls: int
    cost_usd: Decimal | None
    error: str | None = None
    trace_id: str | None = None


def scope_of(turn: Turn) -> PolicyScope:
    """The policy scope of a knowledge turn: its context and its selected document versions."""
    return PolicyScope(
        tenant_id=turn.tenant_id,
        client_id=turn.client_id,
        client_name=turn.client_name,
        country=turn.country,
        contract_type=turn.contract_type,
        as_of=turn.as_of,
        document_ids=turn.document_ids,
    )


def context_label(turn: Turn) -> str:
    return scope_of(turn).label()


class KnowledgeAgent:
    def __init__(
        self,
        *,
        layer: ModelLayer,
        search: PolicySearch,
        qdrant: AsyncQdrantClient,
        db: Database,
        prompt: Callable[[], Prompt],
        settings: KnowledgeChatSettings | None = None,
    ) -> None:
        self.layer = layer
        self.search = search
        self.qdrant = qdrant
        self.db = db
        self.prompt = prompt
        self.settings = settings or KnowledgeChatSettings()
        self.policy = PolicyToolkit(
            search=search,
            qdrant=qdrant,
            db=db,
            max_passage_chars=self.settings.max_passage_chars,
            rerank=self.settings.rerank,
        )

    # ----------------------------------------------------------------------------- tools

    def tools(self, turn: Turn, state: TurnState, writer: TurnWriter) -> list[StructuredTool]:
        scope = scope_of(turn)

        async def step(kind: str, label: str, detail: str | None) -> None:
            await writer.step(KnowledgeChatStepKind(kind), label, detail)

        async def get_rules_for_context() -> str:
            state.tool_calls += 1
            return await self.policy.rules(scope, state, step)

        async def search_policy(query: str) -> str:
            state.tool_calls += 1
            return await self.policy.search(scope, state, step, query)

        async def read_passage(tag: str) -> str:
            state.tool_calls += 1
            return await self.policy.read(scope, state, step, tag)

        return [
            StructuredTool.from_function(
                coroutine=get_rules_for_context,
                name="get_rules_for_context",
                description=(
                    "Get the structured checklist (country, agency and client layers) in effect "
                    "for this context: each requirement's title, accepted document types, age "
                    "limit, checks and whether a coordinator must verify it. Call it first when "
                    "the question is about what is required."
                ),
                args_schema=NoArguments,
            ),
            StructuredTool.from_function(
                coroutine=search_policy,
                name="search_policy",
                description=(
                    "Search the selected policy documents for one question, for example 'How "
                    "recent must a police clearance be?'. Returns tagged passages (P1, P2…) to "
                    "cite, or no_rule_found."
                ),
                args_schema=SearchArgs,
            ),
            StructuredTool.from_function(
                coroutine=read_passage,
                name="read_passage",
                description=(
                    "Read the full text of a passage you found (by its tag) with the passages "
                    "before and after it, when a section continues."
                ),
                args_schema=ReadArgs,
            ),
        ]

    # ----------------------------------------------------------------------------- run

    def build(self, turn: Turn, state: TurnState, writer: TurnWriter, prompt: Prompt) -> Any:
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
            tools=self.tools(turn, state, writer),
            system_prompt=prompt.text,
            middleware=[*budgets, *layer_stack],
            name="lanyard_knowledge_test",
        )

    @staticmethod
    def messages(turn: Turn) -> list[BaseMessage]:
        context = {
            "client": turn.client_name or "shared rules only",
            "country": turn.country,
            "contract_type": turn.contract_type,
            "in_effect_on": turn.as_of.isoformat(),
            "selected_documents": len(turn.document_ids),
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

    async def answer(self, turn: Turn, writer: TurnWriter) -> TurnResult:
        state = TurnState()
        prompt = self.prompt()
        config: dict[str, Any] = {
            "recursion_limit": self.settings.max_model_calls * 3 + 10,
            "metadata": {
                "lanyard_knowledge_turn": str(turn.turn_id),
                "prompt_name": prompt.name,
                "prompt_version": prompt.version,
            },
            "run_name": "lanyard_knowledge_test",
        }
        handler = langfuse_callback()
        if handler is not None:
            config["callbacks"] = [handler]
        status, text_out, error = KnowledgeChatStatus.FAILED, None, None
        with (
            start_span(
                "knowledge_test",
                {
                    "lanyard.tenant_id": turn.tenant_id,
                    "lanyard.client_id": turn.client_id or "shared",
                    "lanyard.knowledge.turn_id": str(turn.turn_id),
                },
            ),
            model_run() as ledger,
        ):
            trace_id, _ = current_trace_ids()
            ledger.client_id = turn.client_id or "shared"
            try:
                agent = self.build(turn, state, writer, prompt)
                result = await asyncio.wait_for(
                    agent.ainvoke({"messages": self.messages(turn)}, config=config),
                    timeout=self.settings.timeout_s,
                )
                last = result["messages"][-1] if result.get("messages") else None
                text_out = last.text if isinstance(last, AIMessage) and not last.tool_calls else ""
            except TimeoutError:
                error = f"The answer took longer than {int(self.settings.timeout_s)} seconds."
            except LlmError as exc:
                error = "The model is unavailable right now; try again shortly."
                log.warning("knowledge test model error", extra={"error": type(exc).__name__})
            model_calls = len(ledger.calls)
            cost = ledger.cost_usd
        citations: list[KnowledgeCitation] = []
        answer: str | None = None
        if error is None:
            checked = check_answer(text_out or "", state.sources())
            if checked.answer is None:
                status, answer = KnowledgeChatStatus.NO_ANSWER, NOT_FOUND
            else:
                status, answer = KnowledgeChatStatus.ANSWERED, checked.answer
                for tag in checked.cited:
                    passage = state.passages.get(tag)
                    if passage is not None:
                        citations.append(citation_of(passage.hit))
                    else:
                        citations.append(
                            KnowledgeCitation(
                                chunk_id=f"rule:{tag}",
                                document_title="Rule checklist",
                                document_version=turn.as_of.isoformat(),
                                section_path=[state.rule_titles.get(tag, tag)[:200]],
                            )
                        )
            await writer.step(
                KnowledgeChatStepKind.CHECK,
                f"Checked every claim against its source: {checked.kept} kept, "
                f"{checked.removed} removed",
            )
        await writer.step(
            KnowledgeChatStepKind.MODEL,
            f"{model_calls} model call{'s' if model_calls != 1 else ''} · ${cost:.4f}",
        )
        log.info(
            "knowledge test answered",
            extra={
                "turn_id": str(turn.turn_id),
                "status": status.value,
                "tool_calls": state.tool_calls,
                "model_calls": model_calls,
                "question": mask(turn.question)[:200],
            },
        )
        return TurnResult(
            status=status,
            answer=answer,
            citations=citations,
            retrieval=state.retrieval,
            model_calls=model_calls,
            cost_usd=cost,
            error=error,
            trace_id=trace_id,
        )
