"""`case.chat.requested` (`WORKFLOW_ROLE=knowledge`, SPEC-35, ADR-0054).

- `kind: answer` runs one turn: it marks the turn running, streams its steps and cards, and
  stores the checked answer, its citations, the model calls and the cost. A turn already
  answered is skipped, so a redelivered message never answers twice.
- `kind: feedback` sends the person's Helpful or Not helpful to Langfuse as the score
  `copilot.feedback` on the turn's trace.
- `kind: action` records what a person did with a card (confirmed, applied or cancelled) as the
  score `copilot.action` on the turn's trace, so Langfuse shows how often cards are followed.

Nothing here retries a failed answer: the person sees the plain reason and can ask again.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from lanyard_contracts.api import KnowledgeChatStatus
from lanyard_contracts.events import CaseChatRequestedEnvelope
from py_common.db import Database
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.prompts import Prompt, PromptError, PromptLoader
from py_common.telemetry.langfuse import send_score
from sqlalchemy import text

from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.case_chat.agent import PROMPT, CaseChatSettings, CopilotAgent
from lanyard_workflow.case_chat.store import CaseTurnWriter, load_turn
from lanyard_workflow.chat.policy import PolicyToolkit
from lanyard_workflow.chat.services import ChatServices, open_chat_services
from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.settings import McpSettings

log = logging.getLogger(__name__)

SCORE_NAMESPACE = uuid.UUID("3e5b7d9f-2a4c-4e6a-9c1e-4f6a8b0c2d3e")


class Prompts:
    """The current `lanyard/copilot/system` by label. A prompt not yet published to Langfuse
    (a fresh deploy) comes from the git sources in the image instead of failing."""

    def __init__(self, loader: PromptLoader) -> None:
        self.loader = loader

    def __call__(self) -> Prompt:
        try:
            return self.loader.get(PROMPT)
        except PromptError:
            log.warning("copilot prompt not published; using the git source")
            return self.loader.from_sources(PROMPT)


@dataclass
class CaseChat:
    db: Database
    agent: CopilotAgent

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, CaseChatRequestedEnvelope):
            raise PermanentError(f"case chat consumer got {envelope.type.value}")
        tenant = envelope.tenant_id
        payload = envelope.payload
        async with self.db.transaction(tenant) as conn:
            turn = await load_turn(conn, tenant, payload.turn_id)
        if turn is None:
            log.info("copilot turn is gone (purged, or its case was deleted)")
            return
        if payload.kind == "feedback":
            self._feedback(turn.turn_id, turn.trace_id, turn.feedback, turn.feedback_note)
            return
        if payload.kind == "action":
            await self._action(tenant, turn.trace_id, payload.action_id)
            return
        writer = CaseTurnWriter(self.db, turn)
        if not await writer.start():
            log.info("copilot turn already answered", extra={"turn_id": str(turn.turn_id)})
            return
        try:
            result = await self.agent.answer(turn, writer)
        except Exception as error:
            log.exception("copilot turn failed", extra={"turn_id": str(turn.turn_id)})
            await writer.finish(
                KnowledgeChatStatus.FAILED,
                answer=None,
                citations=[],
                card_citations={},
                model_calls=0,
                cost_usd=None,
                error=f"Something went wrong ({type(error).__name__}); try again.",
            )
            return
        await writer.finish(
            result.status,
            answer=result.answer,
            citations=result.citations,
            card_citations=result.card_citations,
            model_calls=result.model_calls,
            cost_usd=result.cost_usd,
            error=result.error,
            trace_id=result.trace_id,
        )

    @staticmethod
    def _feedback(
        turn_id: uuid.UUID, trace_id: str | None, feedback: str | None, note: str | None
    ) -> None:
        if feedback is None:
            return
        sent = send_score(
            name="copilot.feedback",
            value=feedback,
            trace_id=trace_id,
            data_type="CATEGORICAL",
            comment=note,
            metadata={"turn_id": str(turn_id)},
            score_id=str(uuid.uuid5(SCORE_NAMESPACE, f"{turn_id}:{feedback}")),
        )
        log.info("copilot feedback scored", extra={"turn_id": str(turn_id), "sent": sent})

    async def _action(self, tenant: str, trace_id: str | None, action_id: uuid.UUID | None) -> None:
        if action_id is None:
            return
        async with self.db.transaction(tenant) as conn:
            row = (
                await conn.execute(
                    text("SELECT kind, status FROM knowledge_chat_actions WHERE id = :id"),
                    {"id": action_id},
                )
            ).first()
        if row is None:
            return
        sent = send_score(
            name="copilot.action",
            value=str(row.status),
            trace_id=trace_id,
            data_type="CATEGORICAL",
            comment=f"{row.kind} {row.status}",
            metadata={"action_id": str(action_id), "kind": row.kind},
            score_id=str(uuid.uuid5(SCORE_NAMESPACE, f"{action_id}:{row.status}")),
        )
        log.info(
            "copilot action scored",
            extra={"action_id": str(action_id), "status": row.status, "sent": sent},
        )


def build_case_chat(db: Database, services: ChatServices) -> CaseChat:
    """The case copilot over the process's shared model layer and retrieval."""
    prompts = Prompts(PromptLoader.for_dir(AgentSettings().prompts_dir))
    prompts()  # a missing or broken prompt fails at start-up
    settings = CaseChatSettings()
    policy = PolicyToolkit(
        search=services.search,
        qdrant=services.qdrant,
        db=db,
        max_passage_chars=settings.max_passage_chars,
    )
    return CaseChat(
        db,
        CopilotAgent(
            layer=services.layer,
            policy=policy,
            db=db,
            prompt=prompts,
            settings=settings,
            gateway=McpGateway(db, McpSettings()),
        ),
    )


@asynccontextmanager
async def open_case_chat(db: Database) -> AsyncIterator[CaseChat]:
    """The copilot with services of its own (tests and one-off scripts)."""
    async with open_chat_services() as services:
        yield build_case_chat(db, services)
