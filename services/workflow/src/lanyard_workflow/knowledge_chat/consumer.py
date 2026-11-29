"""`knowledge.chat.requested` (`WORKFLOW_ROLE=knowledge`, SPEC-31, ADR-0048).

`kind: answer` runs one turn: it marks the turn running, streams its steps, and stores the
checked answer, its citations, the retrieval details, the model calls and the cost. A turn
already answered is skipped, so a redelivered message never answers twice. `kind: feedback`
sends the person's Helpful or Not helpful to Langfuse as a score on the turn's trace.

Nothing here retries a failed answer: the person sees the plain reason and can ask again.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from lanyard_contracts.api import KnowledgeChatStatus
from lanyard_contracts.events import KnowledgeChatRequestedEnvelope
from lanyard_search_policy import open_policy_search
from lanyard_search_policy.settings import SearchSettings
from py_common.db import Database
from py_common.llm import open_model_layer
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.prompts import Prompt, PromptError, PromptLoader
from py_common.telemetry.langfuse import send_score
from py_common.vectors import qdrant_client

from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.knowledge_chat.agent import PROMPT, KnowledgeAgent, KnowledgeChatSettings
from lanyard_workflow.knowledge_chat.store import TurnWriter, load_turn

log = logging.getLogger(__name__)

SCORE_NAMESPACE = uuid.UUID("9a3c5e7f-1b2d-4f6a-8c0e-2d4f6b8a0c1e")


class Prompts:
    """The current `lanyard/knowledge/test` by label. A prompt not yet published to Langfuse
    (a fresh deploy) comes from the git sources in the image instead of failing."""

    def __init__(self, loader: PromptLoader) -> None:
        self.loader = loader

    def __call__(self) -> Prompt:
        try:
            return self.loader.get(PROMPT)
        except PromptError:
            log.warning("knowledge test prompt not published; using the git source")
            return self.loader.from_sources(PROMPT)


@dataclass
class KnowledgeChat:
    db: Database
    agent: KnowledgeAgent

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, KnowledgeChatRequestedEnvelope):
            raise PermanentError(f"knowledge chat consumer got {envelope.type.value}")
        tenant = envelope.tenant_id
        payload = envelope.payload
        async with self.db.transaction(tenant) as conn:
            turn = await load_turn(conn, tenant, payload.turn_id)
        if turn is None:
            log.info("knowledge turn is gone (purged or deleted)")
            return
        if payload.kind == "feedback":
            self._score(turn.turn_id, turn.trace_id, turn.feedback, turn.feedback_note)
            return
        writer = TurnWriter(self.db, turn)
        if not await writer.start():
            log.info("knowledge turn already answered", extra={"turn_id": str(turn.turn_id)})
            return
        try:
            result = await self.agent.answer(turn, writer)
        except Exception as error:
            log.exception("knowledge turn failed", extra={"turn_id": str(turn.turn_id)})
            await writer.finish(
                KnowledgeChatStatus.FAILED,
                answer=None,
                citations=[],
                retrieval=[],
                model_calls=0,
                cost_usd=None,
                error=f"Something went wrong ({type(error).__name__}); try again.",
            )
            return
        await writer.finish(
            result.status,
            answer=result.answer,
            citations=result.citations,
            retrieval=result.retrieval,
            model_calls=result.model_calls,
            cost_usd=result.cost_usd,
            error=result.error,
            trace_id=result.trace_id,
        )

    @staticmethod
    def _score(
        turn_id: uuid.UUID, trace_id: str | None, feedback: str | None, note: str | None
    ) -> None:
        if feedback is None:
            return
        sent = send_score(
            name="knowledge.feedback",
            value=feedback,
            trace_id=trace_id,
            data_type="CATEGORICAL",
            comment=note,
            metadata={"turn_id": str(turn_id)},
            score_id=str(uuid.uuid5(SCORE_NAMESPACE, f"{turn_id}:{feedback}")),
        )
        log.info("knowledge feedback scored", extra={"turn_id": str(turn_id), "sent": sent})


@asynccontextmanager
async def open_knowledge_chat(db: Database) -> AsyncIterator[KnowledgeChat]:
    """The model layer, the case agent's retrieval and Qdrant's read key, opened once."""
    # `for_dir` follows PROMPTS_SOURCE (git sources locally, Langfuse on the stack).
    prompts = Prompts(PromptLoader.for_dir(AgentSettings().prompts_dir))
    prompts()  # a missing or broken prompt fails at start-up
    async with open_model_layer("WORKFLOW") as layer:
        qdrant = qdrant_client("read")
        try:
            async with open_policy_search(layer.embeddings(), settings=SearchSettings()) as search:
                yield KnowledgeChat(
                    db,
                    KnowledgeAgent(
                        layer=layer,
                        search=search,
                        qdrant=qdrant,
                        db=db,
                        prompt=prompts,
                        settings=KnowledgeChatSettings(),
                    ),
                )
        finally:
            await qdrant.close()
