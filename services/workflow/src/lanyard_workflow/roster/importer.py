"""Turn a roster attachment into a batch of cases on the bulk lane (SPEC-19 commit 1).

Called by the `case.files_ready` consumer, in its transaction, when an upload's email came from a
client contact (`client_contacts`, R19-1) and carries a CSV or XLSX file that passed the scan. A
roster from anyone else is not a roster: the upload takes the normal path and becomes a triage
case.

For each data row (R19-2):

- `invalid`: the row cannot be read as a person (no name). It is listed on the batch page only.
- `merged_duplicate`: the same keyed identity hash, or the same email and name, as an earlier
  row. No second case; `merged_into_row` names the row it joined.
- `flagged`: a fixable problem (missing email, invalid NIC, formula cell, ambiguous date). The
  row still becomes a placement and a case, and its first Checking pass lands in Needs review
  with the flags as reasons (the gate reads them, `gate/inputs.py`).
- `case_created`: a placement and a case, queued on the bulk lane. With no documents yet, the
  Checking pass ends in Waiting on candidate with a drafted request for batch approval.

A returning contractor (the same keyed identity hash on an earlier placement, at any client) is
linked: the new placement's `previous_placement_id` and the row's `linked_placement_id`. Verified
documents are not carried over: no client setting allows reuse across placements, so the case
asks again, with a note saying why.

Everything is keyed on the upload and file, so a redelivered message creates nothing twice.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any

from lanyard_contracts.case import Lane
from lanyard_contracts.events import FilesReady, build_envelope
from lanyard_db.identity import IdentityCipher, IdentityKeyError
from py_common.outbox import write_outbox
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.lanes import choose_lane, lane_queue
from lanyard_workflow.roster.parse import RosterReadError, read_roster
from lanyard_workflow.roster.rows import (
    FLAG_TEXT,
    HeaderError,
    RosterRow,
    dedupe_key_email_name,
    map_header,
    read_row,
)

log = logging.getLogger(__name__)

NAMESPACE = uuid.UUID("5f0c8a52-3e7b-4d1a-9c2f-8b6e4a1d7c35")
DEFAULT_CONTRACT = "contractor"
NO_ROLE = "Not given"


@dataclass(frozen=True)
class RosterFile:
    file_id: uuid.UUID
    filename: str
    kind: str
    clean_key: str


@dataclass(frozen=True)
class RosterSource:
    upload_id: uuid.UUID
    client_id: str
    sender: str


@dataclass
class ImportResult:
    batch_id: uuid.UUID
    status: str
    cases: list[str]
    counts: Counter[str]


def batch_id_for(upload_id: uuid.UUID, file_id: uuid.UUID) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"batch:{upload_id}:{file_id}")


async def roster_sender(conn: AsyncConnection, inbound_email_id: Any) -> tuple[str, str] | None:
    """(client ID, sender address) when the email came from a known client contact (R19-1)."""
    if inbound_email_id is None:
        return None
    row = (
        await conn.execute(
            text(
                """
                SELECT c.client_id, lower(e.from_address) AS sender
                  FROM inbound_emails e
                  JOIN client_contacts c ON lower(c.email) = lower(e.from_address)
                 WHERE e.id = :id
                 ORDER BY c.client_id LIMIT 1
                """
            ),
            {"id": inbound_email_id},
        )
    ).first()
    return (str(row.client_id), str(row.sender)) if row else None


def _cipher() -> IdentityCipher:
    try:
        return IdentityCipher.from_env()
    except IdentityKeyError as error:
        # Transient by design: the message is retried, then dead-lettered with an alert.
        raise RuntimeError(f"roster import needs the identity keys: {error}") from None


def merge_duplicates(rows: list[RosterRow], cipher: IdentityCipher) -> dict[int, int]:
    """Row number -> the earlier row it duplicates (same identity hash, or email and name)."""
    by_identity: dict[bytes, int] = {}
    by_email_name: dict[tuple[str, str], int] = {}
    merged: dict[int, int] = {}
    for row in rows:
        if row.invalid:
            continue
        first: int | None = None
        digest = cipher.keyed_hash(row.identity) if row.identity else None
        key = dedupe_key_email_name(row)
        if digest is not None and digest in by_identity:
            first = by_identity[digest]
        elif key is not None and key in by_email_name:
            first = by_email_name[key]
        if first is not None:
            merged[row.row_number] = first
            continue
        if digest is not None:
            by_identity[digest] = row.row_number
        if key is not None:
            by_email_name[key] = row.row_number
    return merged


async def _client(conn: AsyncConnection, client_id: str) -> Any:
    return (
        await conn.execute(
            text("SELECT id, name, country FROM clients WHERE id = :id"), {"id": client_id}
        )
    ).one()


async def _candidate(
    conn: AsyncConnection, tenant: str, row: RosterRow, cipher: IdentityCipher, ref: str
) -> tuple[uuid.UUID, bool]:
    """The candidate for a row: an existing one with the same identity hash, or a new one."""
    digest = cipher.keyed_hash(row.identity) if row.identity else None
    column = "passport_hmac" if row.identity_kind == "passport" else "nic_hmac"
    if digest is not None:
        found = (
            await conn.execute(
                text(f"SELECT id FROM candidates WHERE {column} = :h ORDER BY created_at LIMIT 1"),  # noqa: S608 - column is one of two literals
                {"h": digest},
            )
        ).scalar_one_or_none()
        if found is not None:
            return uuid.UUID(str(found)), True
    nic = row.identity if row.identity and row.identity_kind == "nic" else None
    passport = row.identity if row.identity and row.identity_kind == "passport" else None
    created = (
        await conn.execute(
            text(
                """
                INSERT INTO candidates (tenant_id, external_ref, full_name, email, phone,
                                        nic_ciphertext, nic_hmac, passport_ciphertext,
                                        passport_hmac)
                VALUES (:t, :ref, :name, :email, :phone, :nic, :nic_h, :pp, :pp_h)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET updated_at = now()
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "ref": ref,
                "name": row.name,
                "email": row.email or None,
                "phone": row.phone or None,
                "nic": cipher.encrypt(nic) if nic else None,
                "nic_h": cipher.keyed_hash(nic) if nic else None,
                "pp": cipher.encrypt(passport) if passport else None,
                "pp_h": cipher.keyed_hash(passport) if passport else None,
            },
        )
    ).scalar_one()
    return uuid.UUID(str(created)), False


async def _previous_placement(conn: AsyncConnection, candidate_id: uuid.UUID) -> Any:
    return (
        await conn.execute(
            text(
                """
                SELECT p.id, p.client_id, cl.name AS client_name, p.role, p.start_date
                  FROM placements p LEFT JOIN clients cl ON cl.id = p.client_id
                 WHERE p.candidate_id = :c ORDER BY p.start_date DESC LIMIT 1
                """
            ),
            {"c": candidate_id},
        )
    ).first()


async def _placement(
    conn: AsyncConnection,
    tenant: str,
    *,
    ref: str,
    candidate_id: uuid.UUID,
    client: Any,
    row: RosterRow,
    start: date,
    previous: Any,
) -> uuid.UUID:
    created = (
        await conn.execute(
            text(
                """
                INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role,
                                        contract_type, country, start_date, status,
                                        previous_placement_id)
                VALUES (:t, :ref, :cand, :client, :role, :contract, :country, :start, 'active',
                        :previous)
                ON CONFLICT (tenant_id, external_ref) DO UPDATE SET updated_at = now()
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "ref": ref,
                "cand": candidate_id,
                "client": client.id,
                "role": (row.role or NO_ROLE)[:200],
                "contract": row.contract_type or DEFAULT_CONTRACT,
                "country": client.country,
                "start": start,
                "previous": previous.id if previous is not None else None,
            },
        )
    ).scalar_one()
    return uuid.UUID(str(created))


async def _case_for(
    conn: AsyncConnection,
    tenant: str,
    *,
    client: Any,
    placement_id: uuid.UUID,
    candidate_id: uuid.UUID,
    start: date,
    today: date,
    urgent_window: int | None,
) -> tuple[str, bool]:
    existing = (
        await conn.execute(
            text("SELECT id FROM cases WHERE placement_id = :p AND state <> 'closed'"),
            {"p": placement_id},
        )
    ).scalar_one_or_none()
    if existing:
        return str(existing), False
    priority, lane = choose_lane(
        start_date=start,
        urgent_window_days=urgent_window,
        roster_child=True,
        today=today,
        country=client.country,
    )
    created = (
        await conn.execute(
            text(
                """
                INSERT INTO cases (id, tenant_id, client_id, placement_id, candidate_id,
                                   start_date, triage, rule_set_version, settings_version,
                                   priority, lane)
                SELECT next_case_id(:tenant), :tenant, :client, :placement, :candidate, :start,
                       false,
                       (SELECT max(version) FROM rule_sets
                         WHERE scope = :client AND layer = 'client'),
                       (SELECT settings_version FROM clients WHERE id = :client),
                       :priority, :lane
                RETURNING id
                """
            ),
            {
                "tenant": tenant,
                "client": client.id,
                "placement": placement_id,
                "candidate": candidate_id,
                "start": start,
                "priority": priority.value,
                "lane": lane.value,
            },
        )
    ).scalar_one()
    return str(created), True


async def _row_record(
    conn: AsyncConnection,
    tenant: str,
    batch_id: uuid.UUID,
    row: RosterRow,
    *,
    status: str,
    case_id: str | None = None,
    placement_id: uuid.UUID | None = None,
    linked: uuid.UUID | None = None,
    merged_into: int | None = None,
    notes: list[str] | None = None,
) -> None:
    errors = row.errors or [FLAG_TEXT.get(f, f) for f in row.flags]
    await conn.execute(
        text(
            """
            INSERT INTO batch_rows (tenant_id, batch_id, row_number, status, errors, case_id,
                                    merged_into_row, display_name, flags, placement_id,
                                    linked_placement_id)
            VALUES (:t, :b, :n, :status, CAST(:errors AS jsonb), :case, :merged, :name, :flags,
                    :placement, :linked)
            ON CONFLICT (batch_id, row_number) DO NOTHING
            """
        ),
        {
            "t": tenant,
            "b": batch_id,
            "n": row.row_number,
            "status": status,
            "errors": json.dumps([*errors, *(notes or [])]),
            "case": case_id,
            "merged": merged_into,
            "name": row.name[:200] or None,
            "flags": row.flags,
            "placement": placement_id,
            "linked": linked,
        },
    )


async def import_roster(
    conn: AsyncConnection,
    tenant: str,
    source: RosterSource,
    file: RosterFile,
    data: bytes,
    *,
    today: date,
    traceparent: str | None = None,
) -> ImportResult:
    """Create the batch, its rows, placements and cases, and queue each case on the bulk lane."""
    batch_id = batch_id_for(source.upload_id, file.file_id)
    existing = (
        await conn.execute(text("SELECT status FROM batches WHERE id = :id"), {"id": batch_id})
    ).scalar_one_or_none()
    if existing in ("completed", "failed"):
        log.info("roster already imported", extra={"batch_id": str(batch_id)})
        return ImportResult(batch_id, str(existing), [], Counter())

    client = await _client(conn, source.client_id)
    settings = await cases.client_settings(conn, client.id)
    day_first = True  # Sri Lanka and the UK both write the day first (R19-2).

    rows: list[RosterRow] = []
    failure: str | None = None
    try:
        table = read_roster(data, file.kind)
        columns = map_header(table[0])
        rows = [
            read_row(number, cells, columns, day_first=day_first)
            for number, cells in enumerate(table[1:], start=1)
            if any(c.strip() for c in cells)
        ]
    except (RosterReadError, HeaderError) as error:
        failure = str(error)

    await conn.execute(
        text(
            """
            INSERT INTO batches (id, tenant_id, client_id, upload_id, file_id, row_count, status,
                                 filename, sender)
            VALUES (:id, :t, :client, :upload, :file, :rows, 'processing', :name, :sender)
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {
            "id": batch_id,
            "t": tenant,
            "client": client.id,
            "upload": source.upload_id,
            "file": file.file_id,
            "rows": len(rows),
            "name": file.filename[:255],
            "sender": source.sender,
        },
    )
    if failure is not None:
        await _row_record(
            conn,
            tenant,
            batch_id,
            RosterRow(row_number=1, errors=[f"The roster could not be read: {failure}."]),
            status="invalid",
        )
        await _finish(conn, batch_id, "failed")
        log.warning("roster could not be read", extra={"batch_id": str(batch_id)})
        return ImportResult(batch_id, "failed", [], Counter({"invalid": 1}))

    cipher = _cipher()
    merged = merge_duplicates(rows, cipher)
    starts = Counter(r.start_date for r in rows if r.start_date and not r.flags)
    fallback_start = starts.most_common(1)[0][0] if starts else today
    urgent_window = settings.get("urgent_window_working_days")
    counts: Counter[str] = Counter()
    created_cases: list[str] = []
    stem = batch_id.hex[:8].upper()

    for row in rows:
        if row.invalid:
            await _row_record(conn, tenant, batch_id, row, status="invalid")
            counts["invalid"] += 1
            continue
        if row.row_number in merged:
            await _row_record(
                conn,
                tenant,
                batch_id,
                row,
                status="merged_duplicate",
                merged_into=merged[row.row_number],
                notes=[f"Merged into row {merged[row.row_number]}: the same person."],
            )
            counts["merged_duplicate"] += 1
            continue

        ref = f"RST-{stem}-{row.row_number:04d}"
        candidate_id, known = await _candidate(conn, tenant, row, cipher, ref)
        previous = await _previous_placement(conn, candidate_id) if known else None
        start = row.start_date or fallback_start
        placement_id = await _placement(
            conn,
            tenant,
            ref=ref,
            candidate_id=candidate_id,
            client=client,
            row=row,
            start=start,
            previous=previous,
        )
        case_id, case_created = await _case_for(
            conn,
            tenant,
            client=client,
            placement_id=placement_id,
            candidate_id=candidate_id,
            start=start,
            today=today,
            urgent_window=urgent_window if isinstance(urgent_window, int) else None,
        )
        notes: list[str] = []
        status = "flagged" if row.flags else "case_created"
        await _row_record(
            conn,
            tenant,
            batch_id,
            row,
            status=status,
            case_id=case_id,
            placement_id=placement_id,
            linked=previous.id if previous is not None else None,
            notes=notes,
        )
        counts[status] += 1
        if not case_created:
            continue
        case = await cases.get_case(conn, case_id, lock=True)
        if case is None:
            raise LookupError(f"case {case_id} vanished inside its own transaction")
        await cases.append_event(
            conn,
            case,
            "roster_row",
            f"Created from row {row.row_number} of {file.filename}",
            payload={
                "batch_id": str(batch_id),
                "row_number": row.row_number,
                "flags": row.flags,
            },
        )
        if previous is not None:
            await cases.append_event(
                conn,
                case,
                "returning_contractor",
                f"Returning contractor: placed before with {previous.client_name or 'a client'} "
                f"from {previous.start_date}. Documents from that placement are not reused "
                "(no policy allows it), so they are asked for again.",
                payload={"previous_placement_id": str(previous.id)},
            )
        await cases.notify(conn, case)
        run = build_envelope(
            FilesReady(upload_id=source.upload_id),
            tenant_id=tenant,
            idempotency_key=f"case.run:roster:{batch_id}:{row.row_number}",
            case_id=case_id,
            traceparent=traceparent,
            message_id=uuid.uuid5(NAMESPACE, f"{tenant}:roster-run:{batch_id}:{row.row_number}"),
        )
        await write_outbox(conn, run, producer="workflow", routing_key=lane_queue(case_lane(case)))
        created_cases.append(case_id)

    await conn.execute(
        text("UPDATE batches SET row_count = :n WHERE id = :id"), {"n": len(rows), "id": batch_id}
    )
    await _finish(conn, batch_id, "completed")
    log.info(
        "roster imported",
        extra={"batch_id": str(batch_id), "cases": len(created_cases), **dict(counts)},
    )
    return ImportResult(batch_id, "completed", created_cases, counts)


def case_lane(case: cases.CaseRow) -> Lane:
    return Lane(case.lane)


async def _finish(conn: AsyncConnection, batch_id: uuid.UUID, status: str) -> None:
    await conn.execute(
        text("UPDATE batches SET status = :s, completed_at = now() WHERE id = :id"),
        {"s": status, "id": batch_id},
    )
