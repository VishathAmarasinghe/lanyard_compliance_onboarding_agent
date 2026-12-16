"""Load the gate's inputs from Postgres for one pass (SPEC-15).

The gate reads the case's own records, never the model's word for them: the client's settings
and rule set (pinned to the date the case was opened), every current extraction on the case
(the email body's too), the files refused in this pass, the links found, what a coordinator has
recorded, and the pass summary the Checking node wrote. Settings that do not validate leave the
gate without settings: it can still ask the candidate for a refused file, but nothing can be
Ready (it fails safe).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from lanyard_contracts.case import Reason
from lanyard_contracts.documents import Extraction
from lanyard_contracts.settings import ClientSettings, SettingsError, load_client_settings
from py_common.calendar import working_days_until
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.agent import facts as facts_db
from lanyard_workflow.agent.persist import PassSummary
from lanyard_workflow.gate.rules import GateInputs


async def covered_uploads(conn: AsyncConnection, case_id: str, pass_number: int) -> list[str]:
    raw: Any = (
        await conn.execute(
            text(
                """
                SELECT payload -> 'upload_ids' FROM case_events
                 WHERE case_id = :case AND type = 'checking_started'
                   AND payload ->> 'pass' = :pass
                 ORDER BY seq DESC LIMIT 1
                """
            ),
            {"case": case_id, "pass": str(pass_number)},
        )
    ).scalar_one_or_none()
    return [str(u) for u in (raw or [])]


async def case_extractions(conn: AsyncConnection, case_id: str) -> dict[str, Extraction]:
    found: dict[str, Extraction] = {}
    rows = (
        await conn.execute(
            text(
                """
                SELECT x.document_id, x.data FROM extractions x
                  JOIN documents d ON d.id = x.document_id
                 WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL
                 ORDER BY x.created_at
                """
            ),
            {"case": case_id},
        )
    ).all()
    for row in rows:
        try:
            found[str(row.document_id)] = Extraction.model_validate(row.data)
        except ValidationError:
            continue
    events = (
        await conn.execute(
            text(
                "SELECT payload -> 'extractions' AS items FROM case_events "
                "WHERE case_id = :case AND type = 'email_body_read' ORDER BY seq"
            ),
            {"case": case_id},
        )
    ).all()
    for event in events:
        for item in event.items or []:
            try:
                extraction = Extraction.model_validate(item)
            except ValidationError:
                continue
            found[str(extraction.document_id)] = extraction
    return found


async def cleared_checks(conn: AsyncConnection, case_id: str, pass_number: int) -> frozenset[str]:
    """Check IDs that reviewers' corrections cleared after this pass finished (R16-2)."""
    rows = (
        await conn.execute(
            text(
                """
                SELECT payload -> 'cleared_checks' FROM case_events
                 WHERE case_id = :case AND type = 'field_corrected'
                   AND seq > COALESCE((SELECT max(seq) FROM case_events
                                        WHERE case_id = :case AND type = 'checking_finished'
                                          AND payload ->> 'pass' = :pass), 0)
                """
            ),
            {"case": case_id, "pass": str(pass_number)},
        )
    ).scalars()
    return frozenset(str(c) for found in rows for c in (found or []))


async def files_with_readings(conn: AsyncConnection, case_id: str) -> set[str]:
    """The files a current reading covers: a document's own file, and every photo of a
    document across photos (SPEC-37), so the second photo of a set is not "not read"."""
    read = await conn.execute(
        text(
            """
            SELECT DISTINCT COALESCE((p.part ->> 'file_id')::uuid, d.file_id) FROM documents d
              JOIN extractions x ON x.document_id = d.id AND x.superseded_at IS NULL
              LEFT JOIN LATERAL jsonb_array_elements(d.parts) AS p(part) ON true
             WHERE d.case_id = :case AND d.deleted_at IS NULL
            """
        ),
        {"case": case_id},
    )
    return {str(f) for f in read.scalars()}


async def roster_reasons(conn: AsyncConnection, case_id: str) -> list[Reason]:
    """A flagged roster row's problems, as reasons for the case's first pass (SPEC-19 R19-2)."""
    from lanyard_workflow.roster.rows import FLAG_TEXT

    rows = (
        await conn.execute(
            text(
                """
                SELECT r.batch_id, r.row_number, r.flags, b.filename FROM batch_rows r
                  JOIN batches b ON b.id = r.batch_id
                 WHERE r.case_id = :case AND cardinality(r.flags) > 0
                """
            ),
            {"case": case_id},
        )
    ).all()
    return [
        Reason(
            code=flag,
            text=f"Roster row {row.row_number} of {row.filename or 'the roster'}: "
            + FLAG_TEXT.get(flag, "the row needs a person to check it."),
            citations=[f"roster:{row.batch_id}:row:{row.row_number}"],
        )
        for row in rows
        for flag in row.flags
    ]


async def client_settings(
    conn: AsyncConnection, client_id: str | None
) -> tuple[ClientSettings | None, int | None, str | None]:
    if client_id is None:
        return None, None, "no client"
    row = (
        await conn.execute(
            text("SELECT settings, settings_version FROM clients WHERE id = :id"), {"id": client_id}
        )
    ).first()
    if row is None:
        return None, None, "no such client"
    try:
        return (
            load_client_settings(dict(row.settings), source=f"clients.{client_id}"),
            int(row.settings_version),
            None,
        )
    except SettingsError as error:
        return (
            None,
            int(row.settings_version),
            f"invalid settings: {len(error.problems)} problem(s)",
        )


async def load_gate_inputs(
    conn: AsyncConnection, case: cases.CaseRow, summary: PassSummary, *, today: date
) -> GateInputs:
    covered = await covered_uploads(conn, case.id, summary.pass_number)
    covered_ids = [uuid.UUID(u) for u in covered]
    refused = await facts_db.load_refused(conn, covered_ids)
    _ignored, links, _body = await facts_db.load_email_facts(conn, covered_ids)
    documents = await facts_db.load_documents(conn, case.id)
    extractions = await case_extractions(conn, case.id)
    settings, _version, problem = await client_settings(conn, case.client_id)

    requirements: tuple[Any, ...] = ()
    country = start = contract_type = None
    if case.placement_id is not None:
        placement = (
            await conn.execute(
                text("SELECT country, contract_type, start_date FROM placements WHERE id = :id"),
                {"id": case.placement_id},
            )
        ).first()
        if placement is not None:
            country, contract_type, start = (
                placement.country,
                placement.contract_type,
                placement.start_date,
            )
    if case.client_id is not None and not case.triage:
        opened = (
            await conn.execute(
                text("SELECT created_at::date FROM cases WHERE id = :id"), {"id": case.id}
            )
        ).scalar_one()
        requirements, _ = await facts_db.load_requirements(
            conn,
            case.client_id,
            country or (settings.country.value if settings else "LK"),
            contract_type,
            opened,
            client_version=await facts_db.pinned_rule_set_version(conn, case.id),
            opened_at=await facts_db.case_opened_at(conn, case.id),
        )
    rtw, verified = await facts_db.load_coordinator_records(conn, case.id, requirements)

    read = await files_with_readings(conn, case.id)
    unread = (
        tuple(str(d.file_id) for d in documents if str(d.file_id) not in read)
        if summary.run_id is not None and summary.outcome == "proposed"
        else ()
    )
    candidate_drafts = tuple(summary.draft_ids)
    forced = list(summary.forced_reasons)
    if summary.pass_number == 1:
        # Only the first pass: once a person has decided them, the flags do not come back.
        forced.extend(await roster_reasons(conn, case.id))
    return GateInputs(
        cleared_checks=await cleared_checks(conn, case.id, summary.pass_number),
        working_days_to_start=working_days_until(country, start, today),
        current_state=case.state,
        proposal=summary.proposal,
        today=today,
        settings=settings,
        requirements=requirements,
        extractions=extractions,
        documents_on_case=len(documents),
        files_unread=unread,
        refused=refused,
        links=links,
        forced_reasons=tuple(forced),
        known_citations=frozenset(summary.citations),
        tools_called=frozenset(summary.tools_called),
        no_rule_found=tuple((n.query, n.requirement_id) for n in summary.no_rule_found),
        degraded_reasons=tuple(summary.degraded_reasons),
        budget_hit=summary.budget_hit,
        tool_errors=tuple(summary.tool_errors),
        run_outcome=summary.outcome,
        run_citation=f"agent_run:{summary.run_id}" if summary.run_id else "workflow.checking",
        country=country,
        start_date=start,
        rtw_recorded=rtw,
        coordinator_verified=verified,
        candidate_draft_ids=candidate_drafts,
        triage=case.triage or case.client_id is None,
        settings_problem=problem,
    )
