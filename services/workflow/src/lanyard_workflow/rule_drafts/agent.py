"""One drafting run (SPEC-36 §2 to §4, ADR-0055).

A base LangChain agent (`langchain.agents.create_agent`) on the same model layer as the case
agent, the knowledge agent and the copilot (`py_common.llm`: the `agent` role with its fallback,
retry and rate limit), with the prompt `lanyard/rules/draft` (primary and fallback variants).

Why not Deep Agents: its harness adds planning, a filesystem with write tools and sub-agents by
default (checked for ADR-0048 and ADR-0054). This agent must have exactly its read and drafting
tools and nothing that writes outside the run (rule 8), like the other agents of this process.

LangChain practice followed here:
- the client, its rules in force and the selected policy text reach the tools through the
  runtime context (`context_schema=DraftContext`, `ToolRuntime`), never a model argument;
- budgets are middleware: `ModelCallLimitMiddleware` (ends the run), `ToolCallLimitMiddleware`
  (refuses further calls) and `ToolErrorMiddleware`; `propose_rule_set` returns directly;
- the human review is the rules form (ADR-0055), not a graph interrupt: the run only stores a
  draft, so replaying it repeats no side effect.

After the model: code builds the `RuleSetDraft`, diffs it against the rules in force and runs
both backtests (`backtest`), with no model call. A run that ends without `propose_rule_set`
(a budget hit) still yields the requirements already accepted, flagged in the summary.

Budgets: `RULE_DRAFT_MAX_MODEL_CALLS`, `RULE_DRAFT_MAX_TOOL_CALLS`, `RULE_DRAFT_TIMEOUT_S`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    ToolErrorMiddleware,
)
from langchain_core.messages import HumanMessage
from lanyard_contracts.common import Country
from lanyard_contracts.rule_drafts import (
    BacktestResult,
    DiffEntry,
    RuleDraftStatus,
    RuleDraftStepKind,
    RuleSetDraft,
)
from lanyard_search_policy import PolicySearch
from py_common.db import Database
from py_common.llm import LlmError, ModelLayer, model_run
from py_common.prompts import Prompt
from py_common.telemetry import current_trace_ids, set_io, start_span
from py_common.telemetry import genai as g
from py_common.telemetry.langfuse import langfuse_callback
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from qdrant_client import AsyncQdrantClient

from lanyard_workflow.agent.middleware import tool_error_message, with_prompt_variant
from lanyard_workflow.rule_drafts.backtest import boundary, replay, touched_ids
from lanyard_workflow.rule_drafts.diff import diff, proposed_client_layer
from lanyard_workflow.rule_drafts.layers import LayersError, RulesInForce, load_rules_in_force
from lanyard_workflow.rule_drafts.sources import (
    PolicySources,
    SourcesError,
    load_sources,
    selected_documents,
)
from lanyard_workflow.rule_drafts.store import DraftJob, DraftWriter
from lanyard_workflow.rule_drafts.tools import DraftContext, DraftState, drafting_tools

log = logging.getLogger(__name__)

PROMPT = "lanyard/rules/draft"
TRACE_NAME = "rule-draft"
UNFINISHED = (
    "The agent stopped before it finished (a budget was reached): the requirements below were "
    "checked, but the policy may hold more. Read it before saving."
)


class RuleDraftSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RULE_DRAFT_", extra="ignore")

    max_model_calls: int = Field(default=12, ge=2, le=40)
    max_tool_calls: int = Field(default=20, ge=4, le=80)
    timeout_s: float = Field(default=180.0, gt=0, le=900)
    max_requirements: int = Field(default=40, ge=1, le=60)
    replay_max_cases: int = Field(default=200, ge=0, le=2000)


@dataclass
class DraftResult:
    status: RuleDraftStatus
    draft: RuleSetDraft | None = None
    diff: list[DiffEntry] = field(default_factory=list)
    backtest: BacktestResult | None = None
    documents: list[dict[str, str]] = field(default_factory=list)
    model_calls: int = 0
    cost_usd: Decimal | None = None
    error: str | None = None
    trace_id: str | None = None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


class DraftingAgent:
    def __init__(
        self,
        *,
        layer: ModelLayer,
        search: PolicySearch | None,
        qdrant: AsyncQdrantClient,
        db: Database,
        prompt: Callable[[], Prompt],
        settings: RuleDraftSettings | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.layer = layer
        self.search = search
        self.qdrant = qdrant
        self.db = db
        self.prompt = prompt
        self.settings = settings or RuleDraftSettings()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.tools = drafting_tools()

    # ----------------------------------------------------------------------------- build

    def build(self, prompt: Prompt) -> Any:
        budgets: list[AgentMiddleware[Any, Any, Any]] = [
            ModelCallLimitMiddleware(run_limit=self.settings.max_model_calls, exit_behavior="end"),
            # "continue": a call past the limit is refused with a message, so the model ends
            # with what it has; a run that never proposes still keeps its checked requirements.
            ToolCallLimitMiddleware(run_limit=self.settings.max_tool_calls),
            ToolErrorMiddleware(tool_error_message),
        ]
        layer_stack = with_prompt_variant(
            self.layer.middleware("agent"), prompt.variant("fallback").text
        )
        return create_agent(
            model=self.layer.chat_model("agent"),
            tools=self.tools,
            system_prompt=prompt.text,
            middleware=[*budgets, *layer_stack],
            context_schema=DraftContext,
            name="lanyard_rule_draft",
        )

    @staticmethod
    def message(job: DraftJob, sources: PolicySources, today: date) -> HumanMessage:
        context = {
            "client": job.client_name,
            "client_id": job.client_id,
            "country": job.country,
            "today": today.isoformat(),
            "policy_versions": [
                {"title": d.title, "version": d.version, "effective": d.effective_date.isoformat()}
                for d in sources.documents
            ],
        }
        return HumanMessage(
            '<context type="data">\n'
            + json.dumps(context, ensure_ascii=False)
            + "\n</context>\nDraft this client's rule set from the selected policy versions."
        )

    # ----------------------------------------------------------------------------- run

    async def _prepare(
        self, job: DraftJob, today: date
    ) -> tuple[RulesInForce, PolicySources] | str:
        try:
            async with self.db.transaction(job.tenant_id) as conn:
                documents = await selected_documents(conn, job.client_id, list(job.document_ids))
                rules = await load_rules_in_force(conn, job.client_id, job.country, today)
        except (SourcesError, LayersError) as error:
            return str(error)
        sources = await load_sources(self.qdrant, job.tenant_id, documents)
        if not sources.chunks:
            return "The selected policy versions have no indexed text to draft from."
        return rules, sources

    async def run(self, job: DraftJob, writer: DraftWriter) -> DraftResult:
        today = self.clock().date()
        prepared = await self._prepare(job, today)
        if isinstance(prepared, str):
            await writer.step(RuleDraftStepKind.CHECK, "Could not start the draft", prepared)
            return DraftResult(status=RuleDraftStatus.FAILED, error=prepared)
        rules, sources = prepared
        documents = [d.model_dump(mode="json") for d in sources.as_documents()]
        state = DraftState()
        context = DraftContext(
            job=job,
            rules=rules,
            sources=sources,
            search=self.search,
            state=state,
            writer=writer,
            max_requirements=self.settings.max_requirements,
        )
        prompt = self.prompt()
        config: dict[str, Any] = {
            "recursion_limit": self.settings.max_model_calls * 3 + 10,
            "metadata": {
                "langfuse_session_id": str(job.draft_id),
                "langfuse_tags": [f"client:{job.client_id}", "rule-draft"],
                "lanyard_rule_draft": str(job.draft_id),
                "prompt_name": prompt.name,
                "prompt_version": prompt.version,
            },
            "run_name": TRACE_NAME,
        }
        handler = langfuse_callback()
        if handler is not None:
            config["callbacks"] = [handler]
        error: str | None = None
        with (
            start_span(
                "rule_draft",
                {
                    g.LF_TRACE_NAME: TRACE_NAME,
                    g.LF_SESSION_ID: str(job.draft_id),
                    g.LF_OBSERVATION_TYPE: "agent",
                    g.CLIENT_ID: job.client_id,
                    g.TENANT_ID: job.tenant_id,
                    "lanyard.rule_draft.id": str(job.draft_id),
                },
            ) as span,
            model_run() as ledger,
        ):
            set_io(
                span,
                input={
                    "client_id": job.client_id,
                    "documents": documents,
                    "rules_in_force": rules.versions(),
                },
            )
            trace_id, _ = current_trace_ids()
            ledger.client_id = job.client_id
            try:
                agent = self.build(prompt)
                await asyncio.wait_for(
                    agent.ainvoke(
                        {"messages": [self.message(job, sources, today)]},
                        config=config,
                        context=context,
                    ),
                    timeout=self.settings.timeout_s,
                )
            except TimeoutError:
                error = f"The draft took longer than {int(self.settings.timeout_s)} seconds."
            except LlmError as exc:
                error = "The model is unavailable right now; try again shortly."
                log.warning("rule draft model error", extra={"error": type(exc).__name__})
            model_calls = len(ledger.calls)
            cost = ledger.cost_usd
            result = (
                DraftResult(status=RuleDraftStatus.FAILED, error=error)
                if error is not None
                else await self._finish(job, rules, state, today, writer)
            )
            result.documents = documents
            result.model_calls = model_calls
            result.cost_usd = cost
            result.trace_id = trace_id
            set_io(
                span,
                output={
                    "status": result.status.value,
                    "requirements": [
                        d.requirement.requirement_id
                        for d in (result.draft.requirements if result.draft else [])
                    ],
                    "conflicts": len(result.draft.conflicts) if result.draft else 0,
                    "boundary_passed": result.backtest.boundary_passed if result.backtest else None,
                    "error": result.error,
                },
            )
        await writer.step(
            RuleDraftStepKind.MODEL,
            f"{_plural(model_calls, 'model call')} · ${cost:.4f}",
        )
        log.info(
            "rule draft finished",
            extra={
                "draft_id": str(job.draft_id),
                "client_id": job.client_id,
                "status": result.status.value,
                "tool_calls": state.tool_calls,
                "refused": state.refused,
                "model_calls": model_calls,
            },
        )
        return result

    async def _finish(
        self,
        job: DraftJob,
        rules: RulesInForce,
        state: DraftState,
        today: date,
        writer: DraftWriter,
    ) -> DraftResult:
        """The draft in code: validated, diffed and backtested, with no model call."""
        book = state.book
        summary = state.summary
        if not state.proposed:
            summary = f"{UNFINISHED} {summary or ''}".strip()
        try:
            draft = RuleSetDraft(
                client_id=job.client_id,
                country=Country(job.country) if job.country else None,
                base_version=rules.client.version if rules.client is not None else None,
                requirements=list(book.requirements.values()),
                policy_points=state.points,
                conflicts=book.conflicts,
                summary=summary[:2000] if summary else None,
            )
        except ValidationError as exc:
            log.warning("rule draft invalid", extra={"error": str(exc)[:300]})
            return DraftResult(
                status=RuleDraftStatus.FAILED,
                error="The draft did not pass the rule set's own checks; try again.",
            )
        changes = diff(book, rules)
        await writer.step(
            RuleDraftStepKind.CHECK,
            f"Checked every requirement in code: {_plural(len(draft.requirements), 'drafted')}"
            f", {state.refused} refused, {_plural(len(draft.conflicts), 'conflict')}",
        )
        rows = boundary(draft.requirements, changes, rules, today=today)
        failing = sorted({r.requirement_id for r in rows if not r.passed})
        await writer.step(
            RuleDraftStepKind.BACKTEST,
            (
                f"Boundary cases: {_plural(len(rows), 'case')}, every one as written"
                if not failing
                else f"Boundary cases: {len(failing)} rule"
                f"{'s do' if len(failing) != 1 else ' does'} not behave as written"
            ),
            ", ".join(failing) or None,
        )
        async with self.db.transaction(job.tenant_id) as conn:
            replayed = await replay(
                conn,
                rules=rules,
                proposed=proposed_client_layer(book, rules),
                touched=touched_ids(changes),
                today=today,
                max_cases=self.settings.replay_max_cases,
            )
        await writer.step(
            RuleDraftStepKind.BACKTEST,
            f"Replayed {_plural(replayed.cases_checked, 'past case')}: "
            f"{_plural(len({c.case_id for c in replayed.changes}), 'case')} would change",
        )
        return DraftResult(
            status=RuleDraftStatus.READY,
            draft=draft,
            diff=changes,
            backtest=BacktestResult(
                boundary=rows,
                boundary_passed=not failing,
                failing_requirements=failing,
                replay=replayed,
            ),
        )
