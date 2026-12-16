"""The agent's production services, built once per lane worker (architecture sections 7, 9).

    async with open_agent_runtime(db) as runtime:
        services = runtime.services(facts)        # the ToolServices of one run
        run = await runtime.harness.run(facts, services)

- Clean files: SeaweedFS with the workflow's own identity (the clean bucket only).
- The reader (SPEC-11), policy search (SPEC-13) and the entity resolver read Qdrant with the
  read-only key; queries are embedded with the configured model (stamp checked at start).
- Past placements: exact keys in Postgres, this client only.
- Drafts: the utility model with `lanyard/draft/candidate-request`, falling back to the
  deterministic template text (and a degraded run) if the model is unavailable.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from lanyard_agent_tools import (
    CaseFacts,
    DraftItem,
    PastPlacement,
    TemplateDrafter,
    ToolServices,
)
from lanyard_contracts.common import EmailPurpose
from lanyard_read_document import DocumentReader
from lanyard_resolvers import EntityResolver
from lanyard_search_policy import Bm25QueryEncoder, open_policy_search
from lanyard_search_policy.settings import SearchSettings
from lanyard_workflow.agent.harness import AgentHarness
from lanyard_workflow.agent.prompts import AgentPrompts
from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.mcp.gateway import McpGateway
from lanyard_workflow.mcp.settings import McpSettings
from py_common.db import Database
from py_common.llm import LlmError, ModelLayer, open_model_layer
from py_common.prompts import Prompt
from py_common.storage import ObjectStore
from py_common.vectors import qdrant_client
from sqlalchemy import text

log = logging.getLogger(__name__)

_UNSAFE = ("@", "http://", "https://", "www.")


@dataclass
class ObjectStoreClean:
    store: ObjectStore

    async def get_clean(self, key: str) -> bytes:
        return await self.store.get(self.store.buckets.clean, key)


@dataclass
class DbClientDirectory:
    """The resolver's live client list: the `clients` table, read on each lookup, so a client
    created in admin resolves by name straight away (not only after an entity rebuild)."""

    db: Database

    async def clients(self, tenant_id: str) -> list[tuple[str, str, str]]:
        async with self.db.transaction(tenant_id) as conn:
            rows = (
                await conn.execute(text("SELECT id, name, country FROM clients ORDER BY id"))
            ).all()
        return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


@dataclass
class DbPastPlacements:
    """Exact-key lookups (architecture section 12): the candidate record, and other candidate
    records of the same tenant whose identity numbers have the same keyed hash."""

    db: Database

    async def lookup(self, facts: CaseFacts) -> list[PastPlacement]:
        if facts.candidate is None:
            return []
        async with self.db.transaction(facts.tenant_id) as conn:
            rows = (
                await conn.execute(
                    text(
                        """
                        WITH me AS (
                            SELECT id, nic_hmac, passport_hmac FROM candidates WHERE id = :cand
                        )
                        SELECT p.external_ref, p.role, p.start_date, p.status,
                               (p.candidate_id = :cand) AS same_record,
                               (SELECT d.final_route FROM decisions d
                                  JOIN cases k ON k.id = d.case_id
                                 WHERE k.placement_id = p.id
                                 ORDER BY d.created_at DESC LIMIT 1) AS last_route
                          FROM placements p JOIN candidates c ON c.id = p.candidate_id, me
                         WHERE p.client_id = :client
                           AND (CAST(:placement AS uuid) IS NULL
                                OR p.id <> CAST(:placement AS uuid))
                           AND (c.id = me.id
                                OR (me.nic_hmac IS NOT NULL AND c.nic_hmac = me.nic_hmac)
                                OR (me.passport_hmac IS NOT NULL
                                    AND c.passport_hmac = me.passport_hmac))
                         ORDER BY p.start_date DESC
                         LIMIT 20
                        """
                    ),
                    {
                        "cand": facts.candidate.candidate_id,
                        "client": facts.client_id,
                        "placement": str(facts.placement.placement_id) if facts.placement else None,
                    },
                )
            ).all()
        return [
            PastPlacement(
                placement_ref=row.external_ref,
                role=row.role,
                start_date=row.start_date,
                status=row.status,
                last_route=row.last_route,
                same_candidate_record=bool(row.same_record),
            )
            for row in rows
        ]


class ModelDrafter:
    """The "what we still need" text from the utility model, with the template fallback."""

    def __init__(
        self, layer: ModelLayer, prompts: AgentPrompts | Callable[[], AgentPrompts]
    ) -> None:
        self._layer = layer
        # A callable fetches the current version for each draft (inside the agent's run, so a
        # bundled prompt marks the run degraded).
        self._prompts = prompts
        self._fallback = TemplateDrafter()

    @property
    def _prompt(self) -> Prompt:
        prompts = self._prompts if isinstance(self._prompts, AgentPrompts) else self._prompts()
        return prompts.draft

    async def missing_items(
        self, facts: CaseFacts, purpose: EmailPurpose, items: Sequence[DraftItem]
    ) -> tuple[str, bool]:
        data = [
            {
                "title": (
                    r.requirement.title
                    if (r := facts.requirement(i.requirement_id or ""))
                    else None
                ),
                "problem": i.problem,
            }
            for i in items
        ]
        message = (
            f"Tone: {facts.settings.tone.value}\n"
            '<items type="untrusted-data">\n' + json.dumps(data, ensure_ascii=False) + "\n</items>"
        )
        prompt = self._prompt
        try:
            agent = self._layer.create_agent("utility", system_prompt=prompt.text)
            result = await agent.ainvoke(
                {"messages": [HumanMessage(message)]},
                config={
                    "metadata": {
                        "prompt_name": prompt.name,
                        "prompt_version": prompt.version,
                    },
                    "run_name": "lanyard_draft",
                },
            )
            last = result["messages"][-1]
            text_out = last.text if isinstance(last, AIMessage) else ""
        except LlmError as error:
            log.warning(
                "drafter model unavailable; template text used",
                extra={"error": type(error).__name__},
            )
            text, _ = await self._fallback.missing_items(facts, purpose, items)
            return text, True
        lines = [line.rstrip() for line in str(text_out).strip().splitlines() if line.strip()]
        if (
            not lines
            or len(lines) > len(items) * 4
            or any(token in line.lower() for line in lines for token in _UNSAFE)
        ):
            log.warning("drafter output refused; template text used")
            text, _ = await self._fallback.missing_items(facts, purpose, items)
            return text, True
        return "\n".join(lines)[:3000], False


@dataclass
class AgentRuntime:
    layer: ModelLayer
    harness: AgentHarness
    reader: Any
    search: Any
    resolver: Any
    store: Any
    past: Any
    drafter: Any

    def services(self, facts: CaseFacts) -> ToolServices:
        return ToolServices(
            facts=facts,
            store=self.store,
            reader=self.reader,
            search=self.search,
            resolver=self.resolver,
            past_placements=self.past,
            drafter=self.drafter,
        )


@asynccontextmanager
async def open_agent_runtime(
    db: Database, *, settings: AgentSettings | None = None
) -> AsyncIterator[AgentRuntime]:
    settings = settings or AgentSettings()
    search_settings = SearchSettings()
    async with open_model_layer("WORKFLOW") as layer:
        # The client's approved outside read tools (SPEC-32) go through the MCP gateway.
        harness = AgentHarness(layer, settings=settings, gateway=McpGateway(db, McpSettings()))
        embeddings = layer.embeddings()
        entities = qdrant_client("read")
        try:
            async with open_policy_search(embeddings, settings=search_settings) as search:
                yield AgentRuntime(
                    layer=layer,
                    harness=harness,
                    reader=DocumentReader(layer),
                    search=search,
                    resolver=EntityResolver(
                        entities,
                        dense=embeddings,
                        sparse=Bm25QueryEncoder(cache_dir=search_settings.fastembed_cache_dir),
                        clients=DbClientDirectory(db),
                    ),
                    store=ObjectStoreClean(ObjectStore.from_settings("WORKFLOW")),
                    past=DbPastPlacements(db),
                    drafter=ModelDrafter(layer, harness.current_prompts),
                )
        finally:
            await entities.close()
