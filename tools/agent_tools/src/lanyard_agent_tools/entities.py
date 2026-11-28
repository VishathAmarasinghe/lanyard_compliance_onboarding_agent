"""`find_past_placement`, `resolve_client`, `resolve_institution` and `check_university`.

Past placements use exact keys in Postgres (the candidate record and keyed hashes of identity
numbers), never vectors (architecture section 12), and only within this client. Names go to
the SPEC-13 resolvers. `check_university` is the exact recognised-list check (scope A5); for
Northbank, degree verification stays a coordinator item whatever it says (REVIEW C08).
"""

from __future__ import annotations

from datetime import date

from lanyard_checks.results import failed, inconclusive, passed
from lanyard_contracts.api import ToolRisk
from lanyard_contracts.common import DocumentType
from lanyard_contracts.knowledge import EntityKind
from lanyard_contracts.settings import ApprovalMode
from lanyard_resolvers import Resolution, ResolutionStatus, match_university
from lanyard_tool_registry import RetryPolicy, ToolContext, ToolError, ToolUnavailable
from pydantic import BaseModel, Field

from lanyard_agent_tools.attachments import NoArguments
from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.checking import ChecksOutput, DocumentInput, extraction_for
from lanyard_agent_tools.services import recorder_of, services_of
from lanyard_agent_tools.summaries import found_value, summarise_check


class PastPlacementInfo(BaseModel):
    placement_ref: str
    role: str
    start_date: date
    status: str
    last_route: str | None
    matched_by: str = Field(description="'candidate_record' or 'identity_number'.")


class PastPlacementOutput(BaseModel):
    placements: list[PastPlacementInfo]
    note: str


@REGISTRY.register(
    name="find_past_placement",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=10,
    version="1.0.0",
    retry=RetryPolicy(max_retries=1),
)
async def find_past_placement(args: NoArguments, ctx: ToolContext) -> PastPlacementOutput:
    """Find this candidate's earlier placements with this client, by exact keys only (the
    candidate record, and identity numbers matched by keyed hash). Use it when a document
    suggests a returning candidate or the identity seems to belong to another record. Another
    client's placements are never shown. It does not approve anything: a past Ready is no
    evidence for this placement.
    """
    services = services_of(ctx)
    try:
        found = await services.past_placements.lookup(services.facts)
    except Exception as error:
        raise ToolUnavailable(f"past placements unavailable ({type(error).__name__})") from error
    return PastPlacementOutput(
        placements=[
            PastPlacementInfo(
                placement_ref=p.placement_ref,
                role=p.role,
                start_date=p.start_date,
                status=p.status,
                last_route=p.last_route,
                matched_by="candidate_record" if p.same_candidate_record else "identity_number",
            )
            for p in found
        ],
        note="Earlier placements are context only; check this placement's documents as usual.",
    )


class NameInput(BaseModel):
    name: str = Field(
        min_length=2,
        max_length=200,
        description="The name as written in the email or on the document.",
        examples=["Northbank Finance", "UoM"],
    )


class CandidateInfo(BaseModel):
    entity_id: str
    name: str
    score: float


class ResolveOutput(BaseModel):
    status: str = Field(description="matched, ambiguous or not_found; never a guess.")
    entity_id: str | None = None
    canonical_name: str | None = None
    method: str | None = None
    recognised: bool | None = None
    candidates: list[CandidateInfo] = Field(default_factory=list)


def _resolution(found: Resolution) -> ResolveOutput:
    return ResolveOutput(
        status=found.status.value,
        entity_id=found.entity_id,
        canonical_name=found.entity.canonical_name if found.entity else None,
        method=found.method.value if found.method else None,
        recognised=found.entity.recognised if found.entity else None,
        candidates=[
            CandidateInfo(entity_id=c.entity_id, name=c.canonical_name, score=c.score)
            for c in found.candidates
        ],
    )


async def _resolve(ctx: ToolContext, kind: EntityKind, name: str) -> Resolution:
    services, recorder = services_of(ctx), recorder_of(ctx)
    try:
        found = await services.resolver.resolve(ctx.tenant_id, kind, name)
    except Exception as error:
        raise ToolUnavailable(f"entity search unavailable ({type(error).__name__})") from error
    if found.degraded:
        recorder.mark_degraded(f"resolve_{kind.value}: embeddings unavailable")
    return found


@REGISTRY.register(
    name="resolve_client",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=15,
    version="1.0.0",
    retry=RetryPolicy(max_retries=1),
)
async def resolve_client(args: NameInput, ctx: ToolContext) -> ResolveOutput:
    """Match a company name from an email or a document (an NDA, a consent form, an offer) to
    a known client, for example "Northbank Finance" to northbank. Use it to check that a
    signed document names this placement's client. It returns matched, ambiguous (with the
    candidates) or not_found, and never guesses. It cannot change which client the case
    belongs to.
    """
    return _resolution(await _resolve(ctx, EntityKind.CLIENT, args.name))


@REGISTRY.register(
    name="resolve_institution",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=15,
    version="1.0.0",
    retry=RetryPolicy(max_retries=1),
)
async def resolve_institution(args: NameInput, ctx: ToolContext) -> ResolveOutput:
    """Match a university name as written on a degree (abbreviations, other names) to a known
    institution, for example "UoM" to the University of Moratuwa. Use check_university for the
    recognised-list check itself; use this when check_university finds no exact name.
    """
    return _resolution(await _resolve(ctx, EntityKind.INSTITUTION, args.name))


@REGISTRY.register(
    name="check_university",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=15,
    version="1.0.0",
    always_on=False,
)
async def check_university(args: DocumentInput, ctx: ToolContext) -> ChecksOutput:
    """Check the university on a degree certificate against the agency's recognised list, by
    its exact name or a known alternative name. Use it for every degree certificate. A pass
    means the institution is recognised, not that the degree was verified with it: where the
    client requires verification with the university, that stays a coordinator item.
    """
    recorder = recorder_of(ctx)
    document_id, extraction = extraction_for(ctx, args.document_id)
    if extraction.data.document_type is not DocumentType.DEGREE_CERTIFICATE:
        raise ToolError("check_university needs a degree certificate")
    subject = f"{document_id}/university"
    name = found_value(extraction, "university")
    note = None
    if not isinstance(name, str):
        check = inconclusive("check_university", subject, "No university name was read.")
    else:
        university = match_university(name)
        if university is None:
            found = await _resolve(ctx, EntityKind.INSTITUTION, name)
            hint = ""
            if found.status is ResolutionStatus.MATCHED and found.entity is not None:
                hint = f" The closest known institution is {found.entity.canonical_name}."
                note = "Not an exact name: a person must confirm the institution."
            check = inconclusive(
                "check_university", subject, f"'{name}' is not on the recognised list.{hint}"
            )
        elif university.recognised:
            check = passed("check_university", subject, f"{university.name} is recognised.")
        else:
            check = failed(
                "check_university", subject, f"{university.name} is not a recognised institution."
            )
    recorder.add_checks([check])
    return ChecksOutput(checks=[summarise_check(check)], note=note)
