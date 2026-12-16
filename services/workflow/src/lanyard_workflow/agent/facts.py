"""Load `CaseFacts` for one Checking pass from Postgres (the harness's starting context).

Everything the agent's tools may know about the case is read here, by the workflow, from the
case's own rows: never from the model and never from another client. Rule sets are pinned to
the date the case was opened, so a running case is never judged by rules that did not exist
when it began (architecture section 19). Refused files, links and the email body come from the
uploads this pass covers; documents and earlier readings come from the whole case.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from lanyard_agent_tools import (
    CandidateFacts,
    CaseDocument,
    CaseFacts,
    EffectiveRequirement,
    EmailBodyFacts,
    EmailTemplate,
    IgnoredPart,
    LinkFacts,
    PlacementFacts,
    RefusedFile,
)
from lanyard_contracts.common import DocumentType, EmailPurpose
from lanyard_contracts.documents import Extraction, Pay
from lanyard_contracts.events import FailureReason, ImageQuality
from lanyard_contracts.intake import LinkKind
from lanyard_contracts.settings import (
    Requirement,
    RequirementConditions,
    RuleLayer,
    load_client_settings,
)
from lanyard_workflow import cases
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

COORDINATOR_FALLBACK = "The TalentBridge compliance team"


class CaseFactsError(RuntimeError):
    """The case cannot be checked as stored (no client settings, an invalid rule)."""


def placeholder_document_id(file_id: uuid.UUID) -> uuid.UUID:
    """The document row intake writes for a passed file (`lanyard_workflow.intake`)."""
    from lanyard_workflow.intake import document_id

    return document_id(file_id)


async def pinned_rule_set_version(conn: AsyncConnection, case_id: str) -> int | None:
    """The client rule set version the case started under (`cases.rule_set_version`)."""
    found = (
        await conn.execute(
            text("SELECT rule_set_version FROM cases WHERE id = :id"), {"id": case_id}
        )
    ).scalar_one_or_none()
    return int(found) if found is not None else None


async def case_opened_at(conn: AsyncConnection, case_id: str) -> datetime | None:
    """When the case opened: the shared rule layers it uses are the ones saved by then."""
    found = (
        await conn.execute(text("SELECT created_at FROM cases WHERE id = :id"), {"id": case_id})
    ).scalar_one_or_none()
    return found if isinstance(found, datetime) else None


async def load_requirements(
    conn: AsyncConnection,
    client_id: str,
    country: str,
    contract_type: str | None,
    as_of: date,
    *,
    client_version: int | None = None,
    opened_at: datetime | None = None,
) -> tuple[tuple[EffectiveRequirement, ...], dict[str, int]]:
    """The effective requirements in force when the case opened. `client_version` pins the
    client's own rule set to the version the case started under, so a version saved later
    (even one effective the same day) never changes a running case (SPEC-20 R20-1). The country
    and agency layers are editable too (SPEC-31): `opened_at` keeps a running case on the shared
    versions saved before it opened, so a new shared version reaches new cases only."""
    result = await conn.execute(
        text(
            """
            SELECT DISTINCT ON (rs.scope, rs.layer, rs.country)
                   rs.id, rs.scope, rs.layer, rs.country, rs.version
              FROM rule_sets rs
             WHERE rs.effective_date <= :as_of
               AND (rs.layer <> 'client' OR CAST(:pinned AS integer) IS NULL
                    OR rs.version <= CAST(:pinned AS integer))
               AND (rs.layer = 'client' OR CAST(:opened_at AS timestamptz) IS NULL
                    OR rs.created_at <= CAST(:opened_at AS timestamptz))
               AND ((rs.layer = 'country' AND rs.scope = 'shared' AND rs.country = :country)
                    OR (rs.layer = 'agency' AND rs.scope = 'shared')
                    OR (rs.layer = 'client' AND rs.scope = :client))
             ORDER BY rs.scope, rs.layer, rs.country, rs.version DESC
            """
        ),
        {
            "as_of": as_of,
            "country": country,
            "client": client_id,
            "pinned": client_version,
            "opened_at": opened_at,
        },
    )
    sets = result.all()
    order = {RuleLayer.COUNTRY: 0, RuleLayer.AGENCY: 1, RuleLayer.CLIENT: 2}
    sets = sorted(sets, key=lambda r: order[RuleLayer(r.layer)])
    versions = {f"{row.layer}:{row.country or row.scope}": int(row.version) for row in sets}
    found: dict[str, EffectiveRequirement] = {}
    for row in sets:
        reqs = await conn.execute(
            text(
                """
                SELECT requirement_id, title, document_type, contract_types, conditions,
                       required_checks, coordinator_verification
                  FROM requirements WHERE rule_set_id = :id ORDER BY requirement_id
                """
            ),
            {"id": row.id},
        )
        for req in reqs.all():
            try:
                requirement = Requirement(
                    requirement_id=req.requirement_id,
                    title=req.title,
                    document_type=DocumentType(req.document_type),
                    contract_types=list(req.contract_types or []),
                    conditions=RequirementConditions.model_validate(
                        {k: v for k, v in dict(req.conditions or {}).items() if v is not None}
                    ),
                    required_checks=list(req.required_checks or []),
                    coordinator_verification=bool(req.coordinator_verification),
                )
            except (ValidationError, ValueError) as error:
                raise CaseFactsError(f"invalid requirement {req.requirement_id}: {error}") from None
            applies = not requirement.contract_types or (
                contract_type is not None
                and contract_type in {c.value for c in requirement.contract_types}
            )
            if applies:
                # A higher layer adds requirements; the same ID in a higher layer replaces the
                # lower one (it can only be stricter: layers never remove a requirement).
                found[requirement.requirement_id] = EffectiveRequirement(
                    requirement, RuleLayer(row.layer), str(row.scope), int(row.version)
                )
    return tuple(found.values()), versions


def _image_quality(raw: Any) -> ImageQuality | None:
    if not raw:
        return None
    try:
        return ImageQuality.model_validate(raw)
    except ValidationError:
        return None


async def load_case_facts(
    conn: AsyncConnection, case_id: str, covered_uploads: Sequence[str]
) -> CaseFacts:
    case = await cases.get_case(conn, case_id)
    if case is None:
        raise LookupError(f"no case {case_id}")
    if case.client_id is None:
        raise CaseFactsError("a triage case has no client to check against")
    client = (
        await conn.execute(
            text("SELECT name, settings, settings_version FROM clients WHERE id = :id"),
            {"id": case.client_id},
        )
    ).first()
    if client is None:
        raise CaseFactsError(f"no client {case.client_id}")
    settings = load_client_settings(dict(client.settings), source=f"clients.{case.client_id}")
    opened = (
        await conn.execute(
            text("SELECT created_at::date FROM cases WHERE id = :id"), {"id": case_id}
        )
    ).scalar_one()

    placement = None
    if case.placement_id is not None:
        row = (
            await conn.execute(
                text(
                    "SELECT id, role, country, contract_type, start_date, location, end_date, "
                    "pay_amount, pay_currency, pay_period FROM placements WHERE id = :id"
                ),
                {"id": case.placement_id},
            )
        ).first()
        if row is not None:
            placement = PlacementFacts(
                placement_id=row.id,
                role=row.role,
                country=row.country,
                contract_type=row.contract_type,
                start_date=row.start_date,
                location=row.location,
                end_date=row.end_date,
                pay=(
                    Pay(amount=row.pay_amount, currency=row.pay_currency, period=row.pay_period)
                    if row.pay_amount is not None
                    else None
                ),
            )
    candidate = None
    if case.candidate_id is not None:
        row = (
            await conn.execute(
                text("SELECT id, full_name, email FROM candidates WHERE id = :id"),
                {"id": case.candidate_id},
            )
        ).first()
        if row is not None:
            candidate = CandidateFacts(
                candidate_id=row.id, full_name=row.full_name, email=row.email
            )

    country = placement.country if placement else settings.country.value
    requirements, rule_versions = await load_requirements(
        conn,
        case.client_id,
        country,
        placement.contract_type if placement else None,
        opened,
        client_version=await pinned_rule_set_version(conn, case_id),
        opened_at=await case_opened_at(conn, case_id),
    )

    documents = await load_documents(conn, case_id)
    stored = await load_stored_extractions(conn, case_id)
    covered = [uuid.UUID(u) for u in covered_uploads]
    refused = await load_refused(conn, covered)
    ignored, links, body = await load_email_facts(conn, covered)
    templates = {
        EmailPurpose(r.purpose): EmailTemplate(subject=r.subject, body=r.body)
        for r in (
            await conn.execute(
                text("SELECT purpose, subject, body FROM email_templates WHERE client_id = :c"),
                {"c": case.client_id},
            )
        ).all()
    }
    hr_contact = settings.handoff_email or settings.signoff.hr_contact
    if hr_contact is None:
        hr_contact = (
            await conn.execute(
                text(
                    "SELECT email FROM client_contacts WHERE client_id = :c AND kind = 'hr' "
                    "ORDER BY created_at LIMIT 1"
                ),
                {"c": case.client_id},
            )
        ).scalar_one_or_none()
    coordinator = (
        await conn.execute(
            text(
                """
                SELECT u.display_name FROM user_client_assignments a
                  JOIN users u ON u.id = a.user_id
                 WHERE a.client_id = :c AND u.role = 'coordinator' AND u.active
                 ORDER BY a.created_at LIMIT 1
                """
            ),
            {"c": case.client_id},
        )
    ).scalar_one_or_none()
    rtw_recorded, verified = await load_coordinator_records(conn, case_id, requirements)
    return CaseFacts(
        tenant_id=case.tenant_id,
        case_id=case_id,
        case_version=case.version,
        client_id=case.client_id,
        client_name=str(client.name),
        settings=settings,
        settings_version=int(client.settings_version),
        requirements=requirements,
        rule_set_versions=rule_versions,
        placement=placement,
        candidate=candidate,
        documents=documents,
        refused_files=refused,
        ignored_parts=ignored,
        links=links,
        email_body=body,
        templates=templates,
        hr_contact=hr_contact,
        coordinator_name=str(coordinator or COORDINATOR_FALLBACK),
        rtw_recorded=rtw_recorded,
        coordinator_verified=verified,
        stored_extractions=stored,
        triage=case.triage,
    )


async def load_documents(conn: AsyncConnection, case_id: str) -> tuple[CaseDocument, ...]:
    rows = (
        await conn.execute(
            text(
                """
                SELECT f.id AS file_id,
                       CASE WHEN x.part IS NULL THEN d.sha256 ELSE f.sha256 END AS sha256,
                       CASE WHEN x.part IS NULL THEN d.clean_key ELSE f.clean_key END
                           AS clean_key,
                       CASE WHEN x.part IS NULL THEN d.pages
                            ELSE ARRAY(SELECT jsonb_array_elements_text(x.part->'pages')::int)
                       END AS pages,
                       d.document_type,
                       f.filename, f.true_type, f.source, f.image_quality, f.name_mismatch,
                       f.upload_id
                  FROM documents d
                  -- A document across photos (SPEC-37) belongs to each of its photos.
                 CROSS JOIN LATERAL (
                       SELECT d.file_id AS file_id, NULL::jsonb AS part WHERE d.parts IS NULL
                       UNION ALL
                       SELECT (p->>'file_id')::uuid, p FROM jsonb_array_elements(d.parts) p
                 ) x
                  JOIN upload_files f ON f.id = x.file_id
                 WHERE d.case_id = :case AND d.deleted_at IS NULL
                 ORDER BY f.created_at, f.filename, 4
                """
            ),
            {"case": case_id},
        )
    ).all()
    by_file: dict[uuid.UUID, list[Any]] = {}
    for row in rows:
        by_file.setdefault(row.file_id, []).append(row)
    # Types a coordinator named for unknown documents (SPEC-16 R16-3); the latest wins.
    overrides: dict[uuid.UUID, DocumentType] = {}
    named = await conn.execute(
        text(
            "SELECT payload FROM case_events WHERE case_id = :case "
            "AND type = 'document_type_set' ORDER BY seq"
        ),
        {"case": case_id},
    )
    for (payload,) in named.all():
        try:
            overrides[uuid.UUID(str(payload["file_id"]))] = DocumentType(payload["document_type"])
        except (KeyError, ValueError):
            continue
    out = []
    for file_id, group in by_file.items():
        first = group[0]
        pages = sorted({p for r in group for p in (r.pages or [1])})
        types = {DocumentType(r.document_type) for r in group} - {DocumentType.UNKNOWN}
        out.append(
            CaseDocument(
                document_id=placeholder_document_id(file_id),
                file_id=file_id,
                filename=first.filename,
                true_type=first.true_type or "application/octet-stream",
                pages=tuple(pages),
                clean_key=first.clean_key,
                sha256=first.sha256,
                source=first.source,
                upload_id=first.upload_id,
                image_quality=_image_quality(first.image_quality),
                name_mismatch=bool(first.name_mismatch),
                document_type=next(iter(types)) if len(types) == 1 else DocumentType.UNKNOWN,
                type_override=overrides.get(file_id),
            )
        )
    return tuple(out)


async def load_stored_extractions(
    conn: AsyncConnection, case_id: str
) -> dict[uuid.UUID, tuple[Extraction, ...]]:
    rows = (
        await conn.execute(
            text(
                """
                SELECT d.file_id, x.data FROM extractions x
                  JOIN documents d ON d.id = x.document_id
                 WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL
                 ORDER BY x.created_at
                """
            ),
            {"case": case_id},
        )
    ).all()
    found: dict[uuid.UUID, list[Extraction]] = {}
    for row in rows:
        try:
            extraction = Extraction.model_validate(row.data)
        except ValidationError:
            continue  # an extraction from an older schema is read again
        # A document across photos (SPEC-37) is listed under each of its photos; use
        # CaseFacts.stored_documents to see each document once.
        for file_id in dict.fromkeys((row.file_id, *extraction.file_ids)):
            found.setdefault(file_id, []).append(extraction)
    return {k: tuple(v) for k, v in found.items()}


async def load_refused(conn: AsyncConnection, uploads: list[uuid.UUID]) -> tuple[RefusedFile, ...]:
    if not uploads:
        return ()
    rows = (
        await conn.execute(
            text(
                """
                SELECT id, filename, source, scan_failure_reason, intake_rejection_reason
                  FROM upload_files
                 WHERE upload_id = ANY(:uploads)
                   AND (scan_status = 'failed' OR intake_rejection_reason IS NOT NULL)
                 ORDER BY created_at, filename
                """
            ),
            {"uploads": uploads},
        )
    ).all()
    return tuple(
        RefusedFile(
            file_id=row.id,
            filename=row.filename,
            reason=FailureReason(row.scan_failure_reason or row.intake_rejection_reason),
            source=row.source,
        )
        for row in rows
    )


async def load_email_facts(
    conn: AsyncConnection, uploads: list[uuid.UUID]
) -> tuple[tuple[IgnoredPart, ...], tuple[LinkFacts, ...], EmailBodyFacts | None]:
    if not uploads:
        return (), (), None
    rows = (
        await conn.execute(
            text(
                """
                SELECT e.id, e.message_id, e.subject, e.body_text, e.received_at, e.links_found,
                       e.ignored_parts, e."references", e.in_reply_to, e.provider_thread_id
                  FROM uploads u JOIN inbound_emails e ON e.id = u.inbound_email_id
                 WHERE u.id = ANY(:uploads)
                 ORDER BY e.received_at
                """
            ),
            {"uploads": uploads},
        )
    ).all()
    ignored: list[IgnoredPart] = []
    links: dict[str, LinkFacts] = {}
    for row in rows:
        for part in row.ignored_parts or []:
            ignored.append(
                IgnoredPart(
                    filename=str(part.get("filename") or "inline image"),
                    reason=str(part.get("reason") or "below the size floor"),
                )
            )
        for link in row.links_found or []:
            host = str(link.get("host", ""))
            if host:
                try:
                    kind = LinkKind(link.get("kind", "other"))
                except ValueError:
                    kind = LinkKind.OTHER
                links[host] = LinkFacts(host=host, kind=kind)
    body = None
    if rows:
        last = rows[-1]
        refs = [r for r in [last.in_reply_to, *(last.references or [])] if r]
        body = EmailBodyFacts(
            email_id=last.id,
            text=last.body_text or "",
            subject=last.subject or "",
            received_at=last.received_at,
            message_id=last.message_id,
            references=tuple(refs),
            provider_thread_id=last.provider_thread_id,
        )
    return tuple(ignored), tuple(links.values()), body


async def load_coordinator_records(
    conn: AsyncConnection, case_id: str, requirements: Sequence[EffectiveRequirement]
) -> tuple[bool, frozenset[str]]:
    rtw = (
        await conn.execute(
            text(
                "SELECT count(*) FROM rtw_checks WHERE case_id = :case "
                "AND result IN ('permitted', 'permitted_time_limited')"
            ),
            {"case": case_id},
        )
    ).scalar_one()
    verified: set[str] = set()
    if rtw:
        verified |= {
            r.requirement_id
            for r in requirements
            if r.requirement.coordinator_verification
            and r.requirement.document_type is DocumentType.SHARE_CODE_RESULT
        }
    rows = (
        await conn.execute(
            text(
                "SELECT decision FROM reviews WHERE case_id = :case "
                "AND decision_kind = 'decide_reasons' ORDER BY created_at"
            ),
            {"case": case_id},
        )
    ).all()
    for row in rows:
        for item in (row.decision or {}).get("decisions", []):
            if item.get("decision") in ("approve", "edit") and item.get("requirement_id"):
                verified.add(str(item["requirement_id"]))
    return bool(rtw), frozenset(verified)
