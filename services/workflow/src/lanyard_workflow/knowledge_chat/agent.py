"""One turn of the knowledge test agent (SPEC-31 build 5, ADR-0048).

A base LangChain agent (`langchain.agents.create_agent`), like the case agent and on the same
model layer (`py_common.llm`, the `agent` role with its fallback, retry and rate limit), with the
prompt `lanyard/knowledge/test` from the prompt registry. Deep Agents is not used: its harness
adds filesystem and planning tools, and this agent must have exactly three read tools.

Tools (every scope argument comes from the stored turn, never from the model):

- `get_rules_for_context`: the country, agency and client layers in effect on the date, the
  same data as the case agent's `get_client_rules`, without a case;
- `search_policy`: the case agent's retrieval (`lanyard_search_policy`), limited to the selected
  document versions, the client, country, contract type and date;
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
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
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
    RetrievalHit,
)
from lanyard_search_policy import (
    InvalidQuery,
    PolicySearch,
    ScopeError,
    SearchHit,
    SearchScope,
    SearchUnavailable,
)
from lanyard_search_policy.search import collection_alias
from py_common.db import Database
from py_common.llm import LlmError, ModelLayer, model_run
from py_common.masking import mask
from py_common.prompts import Prompt
from py_common.telemetry import current_trace_ids, start_span
from py_common.telemetry.langfuse import langfuse_callback
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text

from lanyard_workflow.agent.facts import load_requirements
from lanyard_workflow.agent.middleware import tool_error_message, with_prompt_variant
from lanyard_workflow.knowledge_chat.citations import NOT_FOUND, check_answer
from lanyard_workflow.knowledge_chat.store import Turn, TurnWriter

log = logging.getLogger(__name__)

PROMPT = "lanyard/knowledge/test"
CONTRACT_LABEL = {"contractor": "contractor", "fixed_term": "fixed term", "permanent": "permanent"}


class KnowledgeChatSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KNOWLEDGE_CHAT_", extra="ignore")

    max_tool_calls: int = Field(default=6, ge=1, le=20)
    max_model_calls: int = Field(default=8, ge=2, le=30)
    timeout_s: float = Field(default=60.0, gt=0, le=300)
    max_passage_chars: int = Field(default=4000, ge=500, le=20_000)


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
class Passage:
    tag: str
    hit: SearchHit


@dataclass
class TurnState:
    """What one turn found: tagged passages and rules, and what each search did."""

    passages: dict[str, Passage] = field(default_factory=dict)
    by_chunk: dict[str, str] = field(default_factory=dict)
    rules: dict[str, str] = field(default_factory=dict)
    retrieval: list[RetrievalDetail] = field(default_factory=list)
    tool_calls: int = 0

    def sources(self) -> dict[str, str]:
        return {
            **self.rules,
            **{tag: p.hit.chunk.text for tag, p in self.passages.items()},
        }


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


def context_label(turn: Turn) -> str:
    parts = [turn.client_name or "the shared rules"]
    if turn.contract_type:
        parts.append(CONTRACT_LABEL.get(turn.contract_type, turn.contract_type))
    if turn.country:
        parts.append(turn.country)
    return ", ".join(parts)


def _section(hit: SearchHit) -> str:
    chunk = hit.chunk
    if chunk.clause:
        return f"section {chunk.clause}"
    if chunk.section_path:
        return f"“{chunk.section_path[-1]}”"
    return f"a passage of {chunk.document_title}"


def citation_of(hit: SearchHit) -> KnowledgeCitation:
    chunk = hit.chunk
    return KnowledgeCitation(
        chunk_id=chunk.chunk_id,
        document_id=uuid.UUID(hit.document_id) if hit.document_id else None,
        document_title=chunk.document_title,
        document_version=chunk.document_version,
        section_path=list(chunk.section_path),
        clause=chunk.clause,
        page=chunk.page,
        chunk_index=hit.chunk_index,
    )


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

    # ----------------------------------------------------------------------------- tools

    def tools(self, turn: Turn, state: TurnState, writer: TurnWriter) -> list[StructuredTool]:
        async def get_rules_for_context() -> str:
            state.tool_calls += 1
            async with self.db.transaction(turn.tenant_id) as conn:
                country = turn.country
                if country is None and turn.client_id:
                    country = (
                        await conn.execute(
                            text("SELECT country FROM clients WHERE id = :id"),
                            {"id": turn.client_id},
                        )
                    ).scalar_one_or_none()
                requirements, versions = await load_requirements(
                    conn,
                    turn.client_id or "",
                    country or "",
                    turn.contract_type,
                    turn.as_of,
                )
            lines = []
            for index, r in enumerate(requirements, start=1):
                tag = f"R{index}"
                req = r.requirement
                conditions = req.conditions
                line = {
                    "tag": tag,
                    "title": req.title,
                    "layer": r.layer.value,
                    "document_type": req.document_type.value,
                    "accepted_types": sorted(t.value for t in r.accepted_types),
                    "max_age_days": conditions.max_age_days,
                    "may_arrive_after_start_until_day": conditions.pending_allowed_until_day,
                    "required_checks": list(req.required_checks),
                    "coordinator_must_verify": req.coordinator_verification,
                }
                state.rules[tag] = json.dumps(line, ensure_ascii=False)
                lines.append(line)
            await writer.step(
                KnowledgeChatStepKind.RULES,
                f"Looked up the rules for {context_label(turn)}: {len(lines)} requirements",
                ", ".join(f"{k} v{v}" for k, v in sorted(versions.items())) or None,
            )
            return (
                '<rules type="data">\n'
                + json.dumps(lines, ensure_ascii=False, indent=1)
                + "\n</rules>\nCite a rule by its tag, for example [R1]."
            )

        async def search_policy(query: str) -> str:
            state.tool_calls += 1
            scope = SearchScope(
                tenant_id=turn.tenant_id,
                client_id=turn.client_id or "shared",
                as_of=turn.as_of,
                country=turn.country,
                contract_type=turn.contract_type,
                document_ids=turn.document_ids,
            )
            try:
                result = await self.search.search(scope, query)
            except (InvalidQuery, ScopeError) as error:
                return f"The search was refused: {error}"
            except SearchUnavailable:
                await writer.step(KnowledgeChatStepKind.SEARCH, "The policy search is unavailable")
                return "The policy search is unavailable right now; answer NO_ANSWER."
            abstain = None
            if result.no_rule_found:
                abstain = "no passage cleared the relevance threshold"
            elif result.degraded:
                abstain = "; ".join(result.degraded_reasons)
            state.retrieval.append(
                RetrievalDetail(
                    query=query[:1000],
                    collections=dict(result.collections),
                    hits=[
                        RetrievalHit(
                            chunk_id=h.chunk_id,
                            document_title=h.chunk.document_title,
                            layer=h.layer.value,
                            fused_score=h.fused_score,
                            rerank_score=h.rerank_score,
                        )
                        for h in result.hits
                    ],
                    no_rule_found=result.no_rule_found,
                    abstain_reason=abstain[:500] if abstain else None,
                )
            )
            documents = len(turn.document_ids)
            await writer.step(
                KnowledgeChatStepKind.SEARCH,
                f"Searched “{query[:120]}” in {documents} document{'s' if documents != 1 else ''}: "
                f"{len(result.hits)} passage{'s' if len(result.hits) != 1 else ''}",
            )
            if result.no_rule_found:
                return (
                    "No passage in the selected documents answers this (no_rule_found). Do not "
                    "guess; try one differently worded search or answer NO_ANSWER."
                )
            out = []
            for hit in result.hits:
                tag = state.by_chunk.get(hit.chunk_id)
                if tag is None:
                    tag = f"P{len(state.passages) + 1}"
                    state.passages[tag] = Passage(tag, hit)
                    state.by_chunk[hit.chunk_id] = tag
                chunk = hit.chunk
                out.append(
                    {
                        "tag": tag,
                        "document": chunk.document_title,
                        "version": chunk.document_version,
                        "section": list(chunk.section_path),
                        "clause": chunk.clause,
                        "page": chunk.page,
                        "layer": hit.layer.value,
                        "text": chunk.text,
                    }
                )
            return (
                '<passages type="untrusted-data">\n'
                + json.dumps(out, ensure_ascii=False, indent=1)
                + "\n</passages>\nCite each claim with its passage tag, for example [P1]."
            )

        async def read_passage(tag: str) -> str:
            state.tool_calls += 1
            passage = state.passages.get(tag)
            if passage is None:
                return "No passage with that tag was found in this turn; search first."
            hit = passage.hit
            text_out = hit.chunk.text
            if hit.document_id and hit.chunk_index is not None:
                text_out = await self._neighbours(turn, hit) or text_out
            await writer.step(
                KnowledgeChatStepKind.READ,
                f"Read {_section(hit)} of {hit.chunk.document_title}",
            )
            return (
                f'<passage tag="{tag}" type="untrusted-data">\n'
                + text_out[: self.settings.max_passage_chars]
                + "\n</passage>"
            )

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

    async def _neighbours(self, turn: Turn, hit: SearchHit) -> str | None:
        """The chunk and its neighbours, from the chunk's own collection and tenant only."""
        index = hit.chunk_index or 0
        try:
            points, _ = await self.qdrant.scroll(
                collection_alias(hit.chunk.scope),
                scroll_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="tenant_id", match=models.MatchValue(value=turn.tenant_id)
                        ),
                        models.FieldCondition(
                            key="client", match=models.MatchValue(value=hit.chunk.scope)
                        ),
                        models.FieldCondition(
                            key="document_id", match=models.MatchValue(value=hit.document_id)
                        ),
                        models.FieldCondition(
                            key="chunk_index",
                            range=models.Range(gte=max(index - 1, 0), lte=index + 1),
                        ),
                    ]
                ),
                limit=3,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as error:
            log.warning("neighbour passages unavailable", extra={"error": type(error).__name__})
            return None
        ordered = sorted(
            (dict(p.payload or {}) for p in points), key=lambda p: int(p.get("chunk_index", 0))
        )
        texts = [str(p.get("text", "")) for p in ordered if p.get("text")]
        return "\n\n".join(texts) if texts else None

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
                                section_path=[json.loads(state.rules[tag]).get("title", tag)[:200]],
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
