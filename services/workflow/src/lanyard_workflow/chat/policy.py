"""The policy tools both chat agents use (SPEC-31 build 5, moved here for SPEC-35).

- `rules`: the country, agency and client rule layers in force (the case agent's
  `get_client_rules` data), each line tagged `R#`;
- `search`: the case agent's retrieval (`lanyard_search_policy`), each passage tagged `P#`;
- `read`: a passage this turn found, with its neighbours from its own collection and tenant.

Every scope value (tenant, client, country, contract type, date, document versions) comes from
the server: a `PolicyScope` built from the stored turn, never from the model. Passage text goes
back to the model inside `type="untrusted-data"` tags (rule 14). Each tool reports what it did as
a step for the person watching, through the caller's `StepWriter`.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from lanyard_contracts.api import KnowledgeCitation, RetrievalDetail, RetrievalHit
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
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text

from lanyard_workflow.agent.facts import load_requirements

log = logging.getLogger(__name__)

CONTRACT_LABEL = {"contractor": "contractor", "fixed_term": "fixed term", "permanent": "permanent"}

StepWriter = Callable[[str, str, str | None], Awaitable[None]]
"""`(kind, label, detail)`: the kinds are `rules`, `search` and `read`."""


@dataclass(frozen=True)
class PolicyScope:
    """What a policy question is about, built by the server from the stored turn."""

    tenant_id: str
    client_id: str | None
    client_name: str | None
    country: str | None
    contract_type: str | None
    as_of: date
    document_ids: tuple[str, ...] | None = None
    """Only these policy versions; None searches every active one in effect."""
    client_version: int | None = None
    """A case's pinned client rule set version (its rules never change mid-case)."""
    opened_at: datetime | None = None
    """A case's opening time: the shared layers it uses are the ones saved by then."""

    def label(self) -> str:
        parts = [self.client_name or "the shared rules"]
        if self.contract_type:
            parts.append(CONTRACT_LABEL.get(self.contract_type, self.contract_type))
        if self.country:
            parts.append(self.country)
        return ", ".join(parts)


@dataclass
class Passage:
    tag: str
    hit: SearchHit


@dataclass
class PolicyState:
    """What one turn found: tagged passages and rules, and what each search did."""

    passages: dict[str, Passage] = field(default_factory=dict)
    by_chunk: dict[str, str] = field(default_factory=dict)
    rules: dict[str, str] = field(default_factory=dict)
    rule_titles: dict[str, str] = field(default_factory=dict)
    retrieval: list[RetrievalDetail] = field(default_factory=list)

    def sources(self) -> dict[str, str]:
        return {
            **self.rules,
            **{tag: p.hit.chunk.text for tag, p in self.passages.items()},
        }


def section_of(hit: SearchHit) -> str:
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


class PolicyToolkit:
    """The three policy tools, over the process's search, Qdrant read client and database.

    `rerank=False` keeps the fused (dense + BM25) order and skips the cross-encoder, which takes
    over 20 seconds a search on the production CPU. Only the knowledge test drawer turns it off;
    without it there is no relevance threshold, so a search never returns no_rule_found and the
    citation check is what keeps an answer grounded.
    """

    def __init__(
        self,
        *,
        search: PolicySearch,
        qdrant: AsyncQdrantClient,
        db: Database,
        max_passage_chars: int = 4000,
        rerank: bool = True,
    ) -> None:
        self.search_engine = search
        self.qdrant = qdrant
        self.db = db
        self.max_passage_chars = max_passage_chars
        self.rerank = rerank

    async def rules(self, scope: PolicyScope, state: PolicyState, step: StepWriter) -> str:
        async with self.db.transaction(scope.tenant_id) as conn:
            country = scope.country
            if country is None and scope.client_id:
                country = (
                    await conn.execute(
                        text("SELECT country FROM clients WHERE id = :id"),
                        {"id": scope.client_id},
                    )
                ).scalar_one_or_none()
            requirements, versions = await load_requirements(
                conn,
                scope.client_id or "",
                country or "",
                scope.contract_type,
                scope.as_of,
                client_version=scope.client_version,
                opened_at=scope.opened_at,
            )
        lines = []
        for r in requirements:
            tag = f"R{len(state.rules) + 1}"
            req = r.requirement
            conditions = req.conditions
            line = {
                "tag": tag,
                "requirement_id": req.requirement_id,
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
            state.rule_titles[tag] = req.title
            lines.append(line)
        await step(
            "rules",
            f"Looked up the rules for {scope.label()}: {len(lines)} requirements",
            ", ".join(f"{k} v{v}" for k, v in sorted(versions.items())) or None,
        )
        return (
            '<rules type="data">\n'
            + json.dumps(lines, ensure_ascii=False, indent=1)
            + "\n</rules>\nCite a rule by its tag, for example [R1]."
        )

    async def search(
        self, scope: PolicyScope, state: PolicyState, step: StepWriter, query: str
    ) -> str:
        search_scope = SearchScope(
            tenant_id=scope.tenant_id,
            client_id=scope.client_id or "shared",
            as_of=scope.as_of,
            country=scope.country,
            contract_type=scope.contract_type,
            document_ids=scope.document_ids,
        )
        try:
            result = await self.search_engine.search(search_scope, query, rerank=self.rerank)
        except (InvalidQuery, ScopeError) as error:
            return f"The search was refused: {error}"
        except SearchUnavailable:
            await step("search", "The policy search is unavailable", None)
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
        where = (
            f"{len(scope.document_ids)} document{'s' if len(scope.document_ids) != 1 else ''}"
            if scope.document_ids is not None
            else f"the policies for {scope.label()}"
        )
        await step(
            "search",
            f"Searched “{query[:120]}” in {where}: "
            f"{len(result.hits)} passage{'s' if len(result.hits) != 1 else ''}",
            None,
        )
        if result.no_rule_found:
            return (
                "No passage answers this (no_rule_found). Do not guess; try one differently "
                "worded search or say you could not find it."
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

    async def read(self, scope: PolicyScope, state: PolicyState, step: StepWriter, tag: str) -> str:
        passage = state.passages.get(tag)
        if passage is None:
            return "No passage with that tag was found in this turn; search first."
        hit = passage.hit
        text_out = hit.chunk.text
        if hit.document_id and hit.chunk_index is not None:
            text_out = await self.neighbours(scope.tenant_id, hit) or text_out
        await step("read", f"Read {section_of(hit)} of {hit.chunk.document_title}", None)
        return (
            f'<passage tag="{tag}" type="untrusted-data">\n'
            + text_out[: self.max_passage_chars]
            + "\n</passage>"
        )

    async def neighbours(self, tenant_id: str, hit: SearchHit) -> str | None:
        """The chunk and its neighbours, from the chunk's own collection and tenant only."""
        index = hit.chunk_index or 0
        try:
            points, _ = await self.qdrant.scroll(
                collection_alias(hit.chunk.scope),
                scroll_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="tenant_id", match=models.MatchValue(value=tenant_id)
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
