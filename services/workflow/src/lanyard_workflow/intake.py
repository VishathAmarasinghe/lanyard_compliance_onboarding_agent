"""The `case.files_ready` consumer: settle an upload onto a case (SPEC-09 commit 1).

In the consumer's transaction (so it happens exactly once, with the inbox row):

1. Record every file's verdict on `upload_files`, adding rows for archive members the scan
   worker unpacked (R09-2). Files refused at intake are already there with their reason.
2. Match the upload to a case, creating the case the first time a placement's documents arrive,
   or a triage case when no single placement fits (R09-1).
3. Add a `documents` row for each passed file, link the upload to the case, record the event.
4. Choose the lane (R09-4) and queue the case run on it through the outbox.

A roster is different (SPEC-19 R19-1): an email from a client contact with a CSV or XLSX file
that passed the scan becomes a batch of cases on the bulk lane (`roster.importer`), not one case.
A spreadsheet from anyone else takes the normal path and lands in triage.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any

from lanyard_contracts.activity import ActivityStage, ActivityStatus, ActivityStepStatus
from lanyard_contracts.events import (
    FailedVerdict,
    FilesReady,
    FilesReadyEnvelope,
    PassedVerdict,
    build_envelope,
)
from lanyard_contracts.intake import FileSource
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.outbox import write_outbox
from py_common.telemetry import current_trace_id, current_traceparent, set_attributes, workflow_span
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import activity, cases
from lanyard_workflow.lanes import choose_lane, lane_queue
from lanyard_workflow.matching import (
    SENDER_NOT_VERIFIED,
    Match,
    MatchedBy,
    UploadFacts,
    match_upload,
    sender_trusted,
)
from lanyard_workflow.roster.importer import RosterFile, RosterSource, import_roster, roster_sender
from lanyard_workflow.roster.parse import roster_kind

log = logging.getLogger(__name__)

NAMESPACE = uuid.UUID("0c1f1f6e-9a55-4c7a-93b5-7d0a3f2b6e10")


CleanReader = Callable[[str], Awaitable[bytes]]
_clean_reader: CleanReader | None = None


async def _read_clean(key: str) -> bytes:
    """A clean file's bytes, with the workflow's own S3 identity (read clean only)."""
    global _clean_reader
    if _clean_reader is None:
        from py_common.storage import ObjectStore

        store = ObjectStore.from_settings("WORKFLOW")

        async def read(found: str) -> bytes:
            return await store.get(store.buckets.clean, found)

        _clean_reader = read
    return await _clean_reader(key)


def set_clean_reader(reader: CleanReader | None) -> None:
    """Tests replace the S3 reader with an in-memory one."""
    global _clean_reader
    _clean_reader = reader


def document_id(file_id: uuid.UUID) -> uuid.UUID:
    """One document per passed file until extraction splits files (SPEC-11)."""
    return uuid.uuid5(NAMESPACE, f"document:{file_id}")


async def _facts(conn: AsyncConnection, upload: Any, named_case: str | None) -> UploadFacts:
    email = None
    if upload.inbound_email_id is not None:
        result = await conn.execute(
            text(
                """
                SELECT id, from_address, forwarded_from, is_forward, subject, in_reply_to,
                       "references", provider_thread_id, auth_domain
                  FROM inbound_emails WHERE id = :id
                """
            ),
            {"id": upload.inbound_email_id},
        )
        email = result.first()
    refs: list[str] = []
    if email is not None:
        refs = [ref for ref in [email.in_reply_to, *(email.references or [])] if ref]
    return UploadFacts(
        upload_id=upload.id,
        named_case_id=named_case or upload.case_id,
        named_placement_id=upload.placement_id,
        uploaded_by=upload.uploaded_by,
        sender=email.from_address if email else None,
        forwarded_from=email.forwarded_from if email else None,
        is_forward=bool(email.is_forward) if email else False,
        subject=email.subject if email else "",
        thread_refs=refs,
        provider_thread_id=email.provider_thread_id if email else None,
        inbound_email_id=email.id if email else None,
        sender_authenticated=sender_trusted(email.auth_domain) if email else True,
    )


async def _record_verdicts(
    conn: AsyncConnection, tenant: str, upload_id: uuid.UUID, ready: FilesReady
) -> None:
    for verdict in ready.verdicts:
        if verdict.source is FileSource.ARCHIVE_MEMBER:
            await conn.execute(
                text(
                    """
                    INSERT INTO upload_files (id, tenant_id, upload_id, sha256, filename,
                                              declared_type, size, source, parent_file_id)
                    VALUES (:id, :tenant, :upload, :sha, :name, :type, 0, 'archive_member', :parent)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": verdict.file_id,
                    "tenant": tenant,
                    "upload": upload_id,
                    "sha": verdict.sha256,
                    "name": verdict.filename,
                    "type": verdict.true_type or "application/octet-stream",
                    "parent": verdict.parent_file_id,
                },
            )
        passed = isinstance(verdict, PassedVerdict)
        result = await conn.execute(
            text(
                """
                UPDATE upload_files
                   SET scan_status = :status,
                       scan_failure_reason = :reason,
                       clean_key = :clean_key,
                       true_type = :true_type,
                       page_count = :pages,
                       image_quality = CAST(:quality AS jsonb),
                       name_mismatch = :mismatch,
                       scanned_at = now()
                 WHERE id = :id AND upload_id = :upload
                """
            ),
            {
                "status": "passed" if passed else "failed",
                "reason": None if passed else verdict.reason.value,  # type: ignore[union-attr]
                "clean_key": verdict.clean_key if isinstance(verdict, PassedVerdict) else None,
                "true_type": verdict.true_type,
                "pages": verdict.page_count if isinstance(verdict, PassedVerdict) else None,
                "quality": (
                    verdict.image_quality.model_dump_json()
                    if isinstance(verdict, PassedVerdict) and verdict.image_quality
                    else None
                ),
                "mismatch": verdict.name_mismatch,
                "id": verdict.file_id,
                "upload": upload_id,
            },
        )
        if result.rowcount != 1:
            raise PermanentError(f"verdict for a file that is not on upload {upload_id}")


async def _placement(conn: AsyncConnection, placement_id: uuid.UUID) -> Any:
    # Locks the placement, so two uploads matched to it at once never open two cases.
    result = await conn.execute(
        text(
            """
            SELECT p.id, p.client_id, p.candidate_id, p.start_date
              FROM placements p WHERE p.id = :id FOR UPDATE
            """
        ),
        {"id": placement_id},
    )
    return result.one()


async def _create_case(
    conn: AsyncConnection,
    tenant: str,
    *,
    client_id: str | None,
    placement_id: uuid.UUID | None,
    candidate_id: uuid.UUID | None,
    start_date: date | None,
    triage: bool,
) -> str:
    result = await conn.execute(
        text(
            """
            INSERT INTO cases (id, tenant_id, client_id, placement_id, candidate_id, start_date,
                               triage, rule_set_version, settings_version)
            SELECT next_case_id(:tenant), :tenant, :client, :placement, :candidate, :start, :triage,
                   (SELECT max(version) FROM rule_sets WHERE scope = :client AND layer = 'client'),
                   (SELECT settings_version FROM clients WHERE id = :client)
            RETURNING id
            """
        ),
        {
            "tenant": tenant,
            "client": client_id,
            "placement": placement_id,
            "candidate": candidate_id,
            "start": start_date,
            "triage": triage,
        },
    )
    return str(result.scalar_one())


async def resolve_case(conn: AsyncConnection, tenant: str, match: Match) -> tuple[str, bool]:
    """The case ID for a match, and whether it was created now."""
    if match.case_id:
        return match.case_id, False
    if match.placement is not None:
        placement = await _placement(conn, match.placement.placement_id)
        result = await conn.execute(
            text("SELECT id FROM cases WHERE placement_id = :p AND state <> 'closed'"),
            {"p": placement.id},
        )
        existing = result.scalar_one_or_none()
        if existing:
            return str(existing), False
        created = await _create_case(
            conn,
            tenant,
            client_id=placement.client_id,
            placement_id=placement.id,
            candidate_id=placement.candidate_id,
            start_date=placement.start_date,
            triage=False,
        )
        return created, True
    # A triage case has no client yet, so every coordinator sees it until someone assigns it.
    created = await _create_case(
        conn,
        tenant,
        client_id=None,
        placement_id=None,
        candidate_id=match.candidate_id,
        start_date=None,
        triage=True,
    )
    return created, True


def _summary(ready: FilesReady, rejected: Sequence[Any]) -> str:
    passed = sum(isinstance(v, PassedVerdict) for v in ready.verdicts)
    refused = [v for v in ready.verdicts if isinstance(v, FailedVerdict)]
    parts = [f"{passed} file{'s' if passed != 1 else ''} passed the scan"]
    if refused:
        reasons = ", ".join(sorted({v.reason.value for v in refused}))
        parts.append(f"{len(refused)} refused ({reasons})")
    if rejected:
        parts.append(f"{len(rejected)} refused at intake")
    if not ready.verdicts and not rejected:
        return "An email arrived with no files"
    return "; ".join(parts)


def _scan_detail(ready: FilesReady, rejected: Sequence[Any]) -> str:
    """The scan step's result on the activity board (counts and reasons, never file names)."""
    passed = sum(isinstance(v, PassedVerdict) for v in ready.verdicts)
    refused = sum(isinstance(v, FailedVerdict) for v in ready.verdicts) + len(rejected)
    if passed == 0 and refused == 0:
        return "No files to check"
    parts = [f"{passed} file{'s' if passed != 1 else ''} passed"]
    if refused:
        parts.append(f"{refused} refused")
    return ", ".join(parts)


MATCH_LABELS: dict[MatchedBy, str] = {
    MatchedBy.THREAD: "the email thread",
    MatchedBy.SUBJECT: "the case reference in the subject",
    MatchedBy.EXPLICIT_CASE: "the case it was uploaded to",
    MatchedBy.EXPLICIT_PLACEMENT: "the placement it was uploaded to",
    MatchedBy.SENDER: "the sender's address",
}


async def _activity_steps(
    conn: AsyncConnection,
    upload_id: Any,
    case: cases.CaseRow,
    ready: FilesReady,
    rejected: Sequence[Any],
    match: Match,
) -> None:
    """The upload's card (SPEC-29): scanned, matched, and now part of the case."""
    cards = await activity.link_upload(conn, upload_id, case.id, case.client_id)
    if not cards:
        return
    refused = any(isinstance(v, FailedVerdict) for v in ready.verdicts) or bool(rejected)
    empty = not ready.verdicts and not rejected
    client = None
    if case.client_id:
        client = (
            await conn.execute(
                text("SELECT name FROM clients WHERE id = :id"), {"id": case.client_id}
            )
        ).scalar_one_or_none()
    if match.by is MatchedBy.AMBIGUOUS:
        matched = ActivityStepStatus.WARNING, "Several placements fit; a person must choose"
    elif match.by is MatchedBy.NONE:
        matched = ActivityStepStatus.WARNING, "No placement matches; a person must choose"
    elif match.by is MatchedBy.UNVERIFIED_SENDER:
        matched = ActivityStepStatus.WARNING, f"{SENDER_NOT_VERIFIED}; a person must choose"
    else:
        how = MATCH_LABELS.get(match.by, "its details")
        matched = ActivityStepStatus.DONE, f"{case.id}{f' · {client}' if client else ''}, by {how}"
    for card in cards:
        await activity.finish_stage(
            conn,
            card,
            ActivityStage.SCANNED,
            status=ActivityStepStatus.WARNING if refused or empty else ActivityStepStatus.DONE,
            detail=_scan_detail(ready, rejected),
        )
        await activity.add_step(
            conn,
            card,
            ActivityStage.MATCHED,
            "Matched to a case",
            status=matched[0],
            detail=matched[1],
        )


async def handle_files_ready(context: MessageContext) -> None:
    envelope = context.envelope
    if not isinstance(envelope, FilesReadyEnvelope):
        raise PermanentError(f"files-ready consumer got {envelope.type.value}")
    conn = context.connection
    tenant = envelope.tenant_id
    ready = envelope.payload
    with workflow_span("intake", tenant_id=tenant) as span:
        result = await conn.execute(
            text(
                """
                SELECT id, purpose, inbound_email_id, case_id, placement_id, uploaded_by,
                       settled_at, roster_client_id
                  FROM uploads WHERE id = :id FOR UPDATE
                """
            ),
            {"id": ready.upload_id},
        )
        upload = result.first()
        if upload is None:
            raise PermanentError(f"no upload {ready.upload_id}")
        if upload.purpose != "case":
            raise PermanentError("case.files_ready for a policy upload")
        if upload.settled_at is not None:
            log.info("upload already settled", extra={"upload_id": str(upload.id)})
            return

        await _record_verdicts(conn, tenant, upload.id, ready)
        if await _import_rosters(conn, tenant, upload, ready, envelope.traceparent):
            for card in await activity.upload_cards(conn, upload.id):
                await activity.finish_stage(
                    conn, card, ActivityStage.SCANNED, detail=_scan_detail(ready, [])
                )
                await activity.finish(conn, card, ActivityStatus.DONE, "Imported as a roster")
            return
        match = await match_upload(conn, await _facts(conn, upload, envelope.case_id))
        case_id, created = await resolve_case(conn, tenant, match)
        set_attributes(
            span,
            {
                "lanyard.case_id": case_id,
                "langfuse.session.id": case_id,
                "lanyard.case.created": created,
            },
        )
        await conn.execute(
            text("UPDATE uploads SET case_id = :case, settled_at = now() WHERE id = :id"),
            {"case": case_id, "id": upload.id},
        )
        # The trace that opened the case: the case page links to it until an agent run's trace
        # replaces it (SPEC-21 R21-2).
        await conn.execute(
            text("UPDATE cases SET trace_id = COALESCE(trace_id, :trace) WHERE id = :case"),
            {"trace": current_trace_id(), "case": case_id},
        )
        for verdict in ready.verdicts:
            if isinstance(verdict, PassedVerdict):
                await conn.execute(
                    text(
                        """
                        INSERT INTO documents (id, tenant_id, case_id, file_id, sha256,
                                               document_type, pages, clean_key)
                        VALUES (:id, :tenant, :case, :file, :sha, 'unknown', :pages, :key)
                        ON CONFLICT (id) DO NOTHING
                        """
                    ),
                    {
                        "id": document_id(verdict.file_id),
                        "tenant": tenant,
                        "case": case_id,
                        "file": verdict.file_id,
                        "sha": verdict.sha256,
                        "pages": list(range(1, (verdict.page_count or 1) + 1)),
                        "key": verdict.clean_key,
                    },
                )
        rejected = (
            await conn.execute(
                text(
                    "SELECT id FROM upload_files WHERE upload_id = :u "
                    "AND intake_rejection_reason IS NOT NULL"
                ),
                {"u": upload.id},
            )
        ).all()

        case = await cases.get_case(conn, case_id, lock=True)
        if case is None:
            raise LookupError(f"case {case_id} vanished inside its own transaction")
        if upload.uploaded_by:
            actor = str(upload.uploaded_by)
        else:
            actor = "candidate" if upload.inbound_email_id else "system"
        await cases.append_event(
            conn,
            case,
            "files_received",
            _summary(ready, rejected),
            actor=actor,
            payload={"upload_id": str(upload.id), "matched_by": match.by.value},
        )
        if created and match.by is MatchedBy.AMBIGUOUS:
            await cases.append_event(
                conn,
                case,
                "triage",
                f"{len(match.options)} active placements fit this email; a person must choose",
                payload={"placements": [option.describe() for option in match.options]},
            )
        elif created and match.by is MatchedBy.NONE:
            await cases.append_event(
                conn, case, "triage", "No placement matches this email; a person must choose"
            )
        elif created and match.by is MatchedBy.UNVERIFIED_SENDER:
            await cases.append_event(
                conn,
                case,
                "triage",
                f"{SENDER_NOT_VERIFIED}; a person must choose the placement",
                payload={
                    "reason": "sender_not_verified",
                    "placements": [option.describe() for option in match.options],
                },
            )

        settings = await cases.client_settings(conn, case.client_id)
        priority, lane = choose_lane(
            start_date=case.start_date,
            urgent_window_days=settings.get("urgent_window_working_days"),
            roster_child=await _is_roster_child(conn, case_id),
            today=datetime.now(UTC).date(),
            country=await _country(conn, case.placement_id),
        )
        if (priority.value, lane.value) != (case.priority, case.lane):
            await conn.execute(
                text(
                    "UPDATE cases SET priority = :p, lane = :l, updated_at = now() WHERE id = :id"
                ),
                {"p": priority.value, "l": lane.value, "id": case_id},
            )
        await cases.notify(conn, case)
        await _activity_steps(conn, upload.id, case, ready, rejected, match)

        run = build_envelope(
            ready,
            tenant_id=tenant,
            idempotency_key=f"case.run:{upload.id}",
            case_id=case_id,
            traceparent=current_traceparent() or envelope.traceparent,
            message_id=uuid.uuid5(NAMESPACE, f"{tenant}:case.run:{upload.id}"),
        )
        await write_outbox(conn, run, producer="workflow", routing_key=lane_queue(lane))
        log.info(
            "upload settled onto case",
            extra={
                "case_id": case_id,
                "matched_by": match.by.value,
                "lane": lane.value,
                "case_created": created,
            },
        )


async def _import_rosters(
    conn: AsyncConnection, tenant: str, upload: Any, ready: FilesReady, traceparent: str | None
) -> bool:
    """Import every roster file of an upload from a client contact; True when it was a roster.

    Only an upload whose files are all rosters is taken this way: a roster sent together with
    other documents goes to a person (triage), who can sort it out."""
    passed = [v for v in ready.verdicts if isinstance(v, PassedVerdict)]
    imported = upload.roster_client_id is not None
    if imported:
        # A People CSV import (SPEC-31): staff chose the client; only roster files are read, and
        # the upload never becomes a case, whatever else it holds.
        passed = [v for v in passed if roster_kind(v.true_type, v.filename)]
        if not passed:
            await conn.execute(
                text("UPDATE uploads SET settled_at = now() WHERE id = :id"), {"id": upload.id}
            )
            log.warning(
                "people import had no readable roster file", extra={"upload": str(upload.id)}
            )
            return True
    if not passed:
        return False
    kinds = [roster_kind(v.true_type, v.filename) for v in passed]
    if not all(kinds):
        return False
    sender = (
        await _importer(conn, upload)
        if imported
        else await roster_sender(conn, upload.inbound_email_id)
    )
    if sender is None:
        return False
    client_id, address = sender
    source = RosterSource(upload_id=upload.id, client_id=client_id, sender=address)
    for verdict, kind in zip(passed, kinds, strict=True):
        if kind is None:  # every kind was checked above; this narrows the type
            continue
        data = await _read_clean(verdict.clean_key)
        await import_roster(
            conn,
            tenant,
            source,
            RosterFile(
                file_id=verdict.file_id,
                filename=verdict.filename,
                kind=kind,
                clean_key=verdict.clean_key,
            ),
            data,
            today=datetime.now(UTC).date(),
            traceparent=current_traceparent() or traceparent,
        )
    await conn.execute(
        text("UPDATE uploads SET settled_at = now() WHERE id = :id"), {"id": upload.id}
    )
    return True


async def _importer(conn: AsyncConnection, upload: Any) -> tuple[str, str]:
    """(client ID, who imported it) for a People CSV import: the staff member's address."""
    who = (
        await conn.execute(
            text("SELECT email FROM users WHERE id = :id"), {"id": upload.uploaded_by}
        )
    ).scalar_one_or_none()
    return str(upload.roster_client_id), str(who or "people import")


async def _is_roster_child(conn: AsyncConnection, case_id: str) -> bool:
    result = await conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM batch_rows WHERE case_id = :case)"), {"case": case_id}
    )
    return bool(result.scalar_one())


async def _country(conn: AsyncConnection, placement_id: Any) -> str | None:
    if placement_id is None:
        return None
    result = await conn.execute(
        text("SELECT country FROM placements WHERE id = :id"), {"id": placement_id}
    )
    found = result.scalar_one_or_none()
    return str(found) if found else None
