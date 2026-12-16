"""`rules.draft.requested` (`WORKFLOW_ROLE=knowledge`, SPEC-36, ADR-0055).

- `kind: draft` runs one draft: it streams its steps and stores the draft, its diff and both
  backtests, the model calls, the cost and the trace. A draft no longer `drafting` (finished, or
  discarded meanwhile) is skipped, so a redelivered message never drafts twice.
- `kind: score` runs after a person saved a version from the draft: it sends
  `rule_draft.accepted_requirements` (the share of drafted requirements saved unchanged) to
  Langfuse as a score on the draft's trace.

Nothing here retries a failed draft: the person sees the plain reason and can ask again.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from lanyard_contracts.events import RuleDraftRequestedEnvelope
from lanyard_contracts.rule_drafts import RuleDraftStatus
from lanyard_contracts.settings import Requirement
from py_common.db import Database
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.prompts import Prompt, PromptError, PromptLoader
from py_common.telemetry.langfuse import send_score
from pydantic import ValidationError

from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.chat.services import ChatServices, open_chat_services
from lanyard_workflow.rule_drafts.agent import PROMPT, DraftingAgent, RuleDraftSettings
from lanyard_workflow.rule_drafts.layers import requirement_of
from lanyard_workflow.rule_drafts.store import DraftWriter, load_job, saved_requirements
from lanyard_workflow.rule_drafts.validation import same_rule

log = logging.getLogger(__name__)

SCORE_NAMESPACE = uuid.UUID("7d2b4f6a-8c0e-4a1c-9e3f-5b7d9f1a3c5e")
SCORE = "rule_draft.accepted_requirements"


class Prompts:
    """The current `lanyard/rules/draft` by label. A prompt not yet published to Langfuse
    (a fresh deploy) comes from the git sources in the image instead of failing."""

    def __init__(self, loader: PromptLoader) -> None:
        self.loader = loader

    def __call__(self) -> Prompt:
        try:
            return self.loader.get(PROMPT)
        except PromptError:
            log.warning("rule draft prompt not published; using the git source")
            return self.loader.from_sources(PROMPT)


def accepted_share(drafted: list[Requirement], saved: list[Requirement]) -> float | None:
    """The share of drafted requirements saved unchanged (same ID, title and rule); None when
    the draft had no requirement."""
    if not drafted:
        return None
    by_id = {r.requirement_id: r for r in saved}
    kept = sum(
        1
        for r in drafted
        if (s := by_id.get(r.requirement_id)) is not None and s.title == r.title and same_rule(r, s)
    )
    return round(kept / len(drafted), 4)


@dataclass
class RuleDrafts:
    db: Database
    agent: DraftingAgent

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, RuleDraftRequestedEnvelope):
            raise PermanentError(f"rule draft consumer got {envelope.type.value}")
        tenant = envelope.tenant_id
        payload = envelope.payload
        async with self.db.transaction(tenant) as conn:
            job = await load_job(conn, tenant, payload.draft_id)
        if job is None:
            log.info("rule draft is gone (deleted with its client)")
            return
        if payload.kind == "score":
            await self._score(job.tenant_id, job.draft_id)
            return
        writer = DraftWriter(self.db, job)
        if not await writer.start():
            log.info("rule draft no longer drafting", extra={"draft_id": str(job.draft_id)})
            return
        try:
            result = await self.agent.run(job, writer)
        except Exception as error:
            log.exception("rule draft failed", extra={"draft_id": str(job.draft_id)})
            await writer.finish(
                RuleDraftStatus.FAILED,
                draft=None,
                diff=[],
                backtest=None,
                documents=[],
                model_calls=0,
                cost_usd=None,
                error=f"Something went wrong ({type(error).__name__}); try again.",
            )
            return
        stored = await writer.finish(
            result.status,
            draft=result.draft,
            diff=result.diff,
            backtest=result.backtest,
            documents=result.documents,
            model_calls=result.model_calls,
            cost_usd=result.cost_usd,
            error=result.error,
            trace_id=result.trace_id,
        )
        if not stored:
            log.info("rule draft discarded while drafting", extra={"draft_id": str(job.draft_id)})

    async def _score(self, tenant: str, draft_id: uuid.UUID) -> None:
        async with self.db.transaction(tenant) as conn:
            job = await load_job(conn, tenant, draft_id)
            if job is None or job.draft is None or job.saved_version is None:
                return
            rows = await saved_requirements(conn, job.client_id, job.saved_version)
        try:
            saved = [requirement_of(_Row(r)) for r in rows]
        except (ValueError, ValidationError):
            log.warning("saved rule set does not validate", extra={"draft_id": str(draft_id)})
            return
        share = accepted_share([d.requirement for d in job.draft.requirements], saved)
        if share is None:
            return
        sent = send_score(
            name=SCORE,
            value=share,
            trace_id=job.trace_id,
            data_type="NUMERIC",
            comment=f"Saved as version {job.saved_version}",
            metadata={"draft_id": str(draft_id), "client_id": job.client_id},
            score_id=str(uuid.uuid5(SCORE_NAMESPACE, f"{draft_id}:{job.saved_version}")),
        )
        log.info(
            "rule draft scored", extra={"draft_id": str(draft_id), "share": share, "sent": sent}
        )


class _Row:
    """A stored requirement row as attributes (what `requirement_of` reads)."""

    def __init__(self, values: dict[str, object]) -> None:
        self.__dict__.update(values)


def build_rule_drafts(db: Database, services: ChatServices) -> RuleDrafts:
    """The drafting agent over the process's shared model layer, retrieval and Qdrant client."""
    prompts = Prompts(PromptLoader.for_dir(AgentSettings().prompts_dir))
    prompts()  # a missing or broken prompt fails at start-up
    return RuleDrafts(
        db,
        DraftingAgent(
            layer=services.layer,
            search=services.search,
            qdrant=services.qdrant,
            db=db,
            prompt=prompts,
            settings=RuleDraftSettings(),
        ),
    )


@asynccontextmanager
async def open_rule_drafts(db: Database) -> AsyncIterator[RuleDrafts]:
    """The drafting agent with services of its own (tests and one-off scripts)."""
    async with open_chat_services() as services:
        yield build_rule_drafts(db, services)
