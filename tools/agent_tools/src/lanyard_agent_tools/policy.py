"""`search_policy` and `get_client_rules` (architecture sections 9 and 12).

Neither takes a client: the collection, the country, the contract type and the date come from
the server-side context (SPEC-13 agent notes). Every chunk returned is recorded so a reason can
cite it, and a "no rule found" is recorded so the gate escalates it.
"""

from __future__ import annotations

import os
from datetime import date

from lanyard_contracts.api import ToolRisk
from lanyard_contracts.settings import ApprovalMode
from lanyard_search_policy import InvalidQuery, ScopeError, SearchScope, SearchUnavailable
from lanyard_search_policy.telemetry import record_result, retrieval
from lanyard_tool_registry import RetryPolicy, ToolContext, ToolError, ToolUnavailable
from pydantic import BaseModel, Field

from lanyard_agent_tools.attachments import NoArguments
from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.recorder import NoRuleFound
from lanyard_agent_tools.services import recorder_of, services_of


class SearchInput(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=500,
        description=(
            "One short question about one required item, by its title: what it requires or "
            "accepts, abbreviations written out."
        ),
        examples=["Is a biometric residence permit accepted as right-to-work evidence?"],
    )
    requirement_id: str | None = Field(
        default=None,
        description="The requirement the question is about, from get_client_rules.",
        examples=["gb.right_to_work"],
    )


class ChunkInfo(BaseModel):
    chunk_id: str = Field(description="Cite this in a reason.")
    document: str
    version: str
    clause: str | None
    section: list[str]
    page: int | None
    effective_date: date
    layer: str = Field(description="'client' rules rank above 'shared' ones.")
    relevance: float | None
    text: str


class SearchOutput(BaseModel):
    no_rule_found: bool
    reason_code: str | None = None
    chunks: list[ChunkInfo] = Field(default_factory=list)
    degraded: bool = False
    guidance: str


_TIMEOUT = float(os.environ.get("SEARCH_POLICY_TOOL_TIMEOUT_S", "30"))
SEARCH_TOOL_TIMEOUT_S: float = int(_TIMEOUT) if _TIMEOUT.is_integer() else _TIMEOUT
"""The whole search, rerank included. Keep it above `SEARCH_RERANK_TIMEOUT_S`, so a slow
reranker falls back to the fused order instead of failing the search. 30 s in production; a
busy laptop needs more (SPEC-23 evaluation, NOTE-reranker-latency)."""


@REGISTRY.register(
    name="search_policy",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=SEARCH_TOOL_TIMEOUT_S,
    version="1.0.0",
    retry=RetryPolicy(max_retries=2, initial_delay_s=1.0),
)
async def search_policy(args: SearchInput, ctx: ToolContext) -> SearchOutput:
    """Search this client's policies and the shared agency and country rules for what applies
    to one required item, and get the clauses with their chunk_id to cite. Ask one short
    question per required item: name the item by its title from get_client_rules, ask what it
    requires or accepts, ask about one thing at a time, and write abbreviations out (for
    example "What does the photo ID requirement accept?", "Is a biometric residence permit
    accepted as right-to-work evidence?" or "How recent must a police clearance be?"). Answers
    to "what makes it acceptable" or two questions at once often score too low to be found.
    The client, country, contract
    type and date are applied for you. If it answers no_rule_found, do not guess a rule:
    request_human_review with code NO_RULE_FOUND. Client clauses come first; where a client
    clause and a shared clause disagree, the stricter one applies.
    """
    services, recorder = services_of(ctx), recorder_of(ctx)
    query = args.query
    requirement = services.facts.requirement(args.requirement_id) if args.requirement_id else None
    if args.requirement_id and requirement is None:
        raise ToolError("requirement_id is not in this case's rule set; see get_client_rules")
    if requirement is not None and requirement.requirement.title.lower() not in query.lower():
        query = f"{requirement.requirement.title}: {query}"
    try:
        scope = SearchScope(
            tenant_id=ctx.tenant_id,
            client_id=ctx.client_id,
            as_of=ctx.as_of,
            country=ctx.country,
            contract_type=ctx.contract_type,
        )
        top_k = getattr(getattr(services.search, "settings", None), "top_k", None)
        with retrieval(scope, top_k=top_k) as span:
            result = await services.search.search(scope, query)
            record_result(span, result, client_id=ctx.client_id)
    except (InvalidQuery, ScopeError) as error:
        raise ToolError(str(error)) from None
    except SearchUnavailable as error:
        raise ToolUnavailable(str(error)) from error
    if args.requirement_id:
        recorder.searched_requirements.add(args.requirement_id)
    recorder.index_versions.update(result.collections)
    for reason in result.degraded_reasons:
        recorder.mark_degraded(f"search_policy: {reason}")
    for hit in result.hits:
        recorder.chunks[hit.chunk_id] = hit.chunk
    if result.no_rule_found:
        recorder.no_rule_found.append(NoRuleFound(query=query, requirement_id=args.requirement_id))
        return SearchOutput(
            no_rule_found=True,
            reason_code=result.reason_code,
            degraded=result.degraded,
            guidance=(
                "No rule clears the relevance threshold. Do not guess: request_human_review "
                "with code NO_RULE_FOUND and this query."
            ),
        )
    return SearchOutput(
        no_rule_found=False,
        chunks=[
            ChunkInfo(
                chunk_id=hit.chunk_id,
                document=hit.chunk.document_title,
                version=hit.chunk.document_version,
                clause=hit.chunk.clause,
                section=list(hit.chunk.section_path),
                page=hit.chunk.page,
                effective_date=hit.chunk.effective_date,
                layer=hit.layer.value,
                relevance=round(hit.rerank_score, 4) if hit.rerank_score is not None else None,
                text=hit.chunk.text,
            )
            for hit in result.hits
        ],
        degraded=result.degraded,
        guidance="Cite the chunk_id of the clause your reason relies on.",
    )


class RequirementInfo(BaseModel):
    requirement_id: str
    title: str
    layer: str
    document_type: str
    accepted_types: list[str]
    max_age_days: int | None = None
    pending_allowed_until_day: int | None = None
    required_checks: list[str]
    coordinator_verification: bool = Field(
        description="Only a coordinator can satisfy it; mark it uncertain, never satisfied."
    )
    already_verified_by_coordinator: bool = False
    citation: str


class ClientRulesOutput(BaseModel):
    client_name: str
    country: str | None
    contract_type: str | None
    start_date: date | None
    requirements: list[RequirementInfo]
    signoff_required: bool
    automatic_approval_allowed: bool
    enabled_check_tools: list[str]


@REGISTRY.register(
    name="get_client_rules",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.0.0",
)
async def get_client_rules(args: NoArguments, ctx: ToolContext) -> ClientRulesOutput:
    """Get the structured rule set for this case: every required item (country, agency and
    client layers, for this contract type, in the version the case started under) with its
    accepted document types, age limits, the code checks it needs and whether only a
    coordinator can verify it. Call it once near the start. Your proposal must give a status
    for every requirement_id listed here. Use search_policy for the wording and exceptions.
    """
    facts = services_of(ctx).facts
    return ClientRulesOutput(
        client_name=facts.client_name,
        country=ctx.country,
        contract_type=ctx.contract_type,
        start_date=ctx.start_date,
        requirements=[
            RequirementInfo(
                requirement_id=r.requirement_id,
                title=r.requirement.title,
                layer=r.layer.value,
                document_type=r.requirement.document_type.value,
                accepted_types=sorted(t.value for t in r.accepted_types),
                max_age_days=r.requirement.conditions.max_age_days,
                pending_allowed_until_day=r.requirement.conditions.pending_allowed_until_day,
                required_checks=list(r.requirement.required_checks),
                coordinator_verification=r.requirement.coordinator_verification,
                already_verified_by_coordinator=r.requirement_id in facts.coordinator_verified,
                citation=r.citation,
            )
            for r in facts.requirements
        ],
        signoff_required=facts.settings.signoff.required,
        automatic_approval_allowed=facts.settings.auto_approval_allowed,
        enabled_check_tools=sorted(facts.settings.enabled_tools),
    )
