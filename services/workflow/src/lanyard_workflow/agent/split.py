"""One case per person (SPEC-30 build 5, PRD A3 "Several people's documents in one email").

After the reader has stored a pass's extractions, and in the same transaction, code (never the
model) groups the case's documents by person:

1. the keyed identity hash (NIC, passport, BRP or police-clearance identity number) when found;
2. otherwise the normalised name plus the date of birth;
3. otherwise the name, when `compare_names` passes and no date of birth contradicts it.

A document with no identity (a bank form, an emergency contact) stays with the case. One group
changes nothing. With several:

- the group that matches the case's placement stays (by identity hash, then by name against the
  case's candidate); a case with no placement keeps its largest group;
- every other group is matched to an active placement, by identity hash first, then by exact
  normalised name plus a date of birth already read on that candidate's cases, within the
  clients the email could belong to. Never by name alone;
- a group with exactly one placement moves to that placement's open case (created if needed);
  any other group moves to a new triage case holding only its documents;
- the documents and their extractions move (storage keys are kept; files are never copied), with
  an event on both cases, and each target case is queued on its lane after this transaction.

A file holding several people (a PDF with two identity cards) is split at the document level,
because the reader already splits a PDF into documents. A single document naming two people
cannot be split and stays, with `MULTIPLE_IDENTITIES`, as before.

Identity values never leave this module: events carry document and case IDs only (rule 12).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from lanyard_checks.names import compare_names, normalise_name
from lanyard_contracts.events import FilesReady, build_envelope
from lanyard_contracts.intake import MatchReason, PersonDocumentsMoved
from lanyard_db.identity import IdentityCipher, IdentityKeyError
from lanyard_workflow import cases
from lanyard_workflow.lanes import lane_queue
from lanyard_workflow.matching import Match, PlacementOption
from py_common.outbox import write_outbox
from py_common.telemetry import current_traceparent
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

SPLIT_NAMESPACE = uuid.UUID("5b1d7c2e-8f3a-4d6b-9e0c-1a2b3c4d5e6f")
MOVED_IN = "documents_moved_in"
MOVED_OUT = "documents_moved_out"

_NUMBER_FIELDS = ("nic_number", "passport_number", "brp_number", "identity_number")
_NAME_FIELDS = ("full_name", "holder_name", "signatory_name", "candidate_name")


@dataclass
class Doc:
    document_id: uuid.UUID
    file_id: uuid.UUID
    upload_id: uuid.UUID | None
    hashes: frozenset[bytes]
    name: str | None
    dob: date | None
    identities_detected: int

    @property
    def has_identity(self) -> bool:
        return bool(self.hashes) or self.name is not None


@dataclass
class Group:
    docs: list[Doc] = field(default_factory=list)

    @property
    def hashes(self) -> frozenset[bytes]:
        return frozenset(h for d in self.docs for h in d.hashes)

    @property
    def names(self) -> list[str]:
        return [d.name for d in self.docs if d.name]

    @property
    def dobs(self) -> set[date]:
        return {d.dob for d in self.docs if d.dob is not None}


@dataclass(frozen=True)
class Moved:
    """One group that left the case: where it went and which documents."""

    case_id: str
    document_ids: tuple[uuid.UUID, ...]
    triage: bool


def _value(data: dict[str, Any], name: str) -> Any:
    found = data.get(name)
    if isinstance(found, dict) and found.get("status") == "found":
        return found.get("value")
    return None


def _cipher() -> IdentityCipher | None:
    try:
        return IdentityCipher.from_env()
    except IdentityKeyError:
        return None


def _doc(row: Any, cipher: IdentityCipher | None) -> Doc:
    extraction = row.data or {}
    data = extraction.get("data") or {}
    hashes: set[bytes] = set()
    if cipher is not None:
        for field_name in _NUMBER_FIELDS:
            number = _value(data, field_name)
            if isinstance(number, str) and number.strip():
                hashes.add(cipher.keyed_hash(number))
    name: str | None = None
    for candidate in _NAME_FIELDS:
        found = _value(data, candidate)
        if isinstance(found, str) and found.strip():
            name = found
            break
    if name is None:
        given, surname = _value(data, "given_names"), _value(data, "surname")
        joined = " ".join(p for p in (given, surname) if isinstance(p, str) and p.strip())
        name = joined or None
    dob_raw = _value(data, "date_of_birth")
    dob: date | None = None
    if isinstance(dob_raw, str):
        try:
            dob = date.fromisoformat(dob_raw[:10])
        except ValueError:
            dob = None
    return Doc(
        document_id=row.document_id,
        file_id=row.file_id,
        upload_id=row.upload_id,
        hashes=frozenset(hashes),
        name=name,
        dob=dob,
        identities_detected=int(extraction.get("identities_detected") or 1),
    )


def same_person(a: Doc, b: Doc) -> bool:
    """The grouping rule: identity hash, then name and date of birth, then the name alone when
    no date of birth contradicts it."""
    if a.hashes & b.hashes:
        return True
    if a.dob is not None and b.dob is not None and a.dob != b.dob:
        return False
    if a.name is None or b.name is None:
        return False
    if a.dob is not None and a.dob == b.dob and normalise_name(a.name) == normalise_name(b.name):
        return True
    return compare_names(a.name, b.name).matched


def group_people(docs: list[Doc]) -> tuple[list[Group], list[Doc]]:
    """Person groups (in document order) and the documents with no identity."""
    people = [d for d in docs if d.has_identity]
    rest = [d for d in docs if not d.has_identity]
    parent = list(range(len(people)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(people)):
        for j in range(i + 1, len(people)):
            if same_person(people[i], people[j]):
                parent[find(j)] = find(i)
    groups: dict[int, Group] = {}
    for i, doc in enumerate(people):
        groups.setdefault(find(i), Group()).docs.append(doc)
    return list(groups.values()), rest


async def _documents(conn: AsyncConnection, case_id: str) -> list[Any]:
    return list(
        (
            await conn.execute(
                text(
                    """
                    SELECT d.id AS document_id, d.file_id, f.upload_id, x.data
                      FROM documents d
                      JOIN extractions x ON x.document_id = d.id AND x.superseded_at IS NULL
                      JOIN upload_files f ON f.id = d.file_id
                     WHERE d.case_id = :case AND d.deleted_at IS NULL
                     ORDER BY f.created_at, d.id
                    """
                ),
                {"case": case_id},
            )
        ).all()
    )


async def _candidate(conn: AsyncConnection, candidate_id: Any) -> Any:
    if candidate_id is None:
        return None
    return (
        await conn.execute(
            text("SELECT full_name, nic_hmac, passport_hmac FROM candidates WHERE id = :id"),
            {"id": candidate_id},
        )
    ).first()


def _matches_candidate(group: Group, candidate: Any) -> bool:
    if candidate is None:
        return False
    own = {h for h in (candidate.nic_hmac, candidate.passport_hmac) if h}
    if own and group.hashes & {bytes(h) for h in own}:
        return True
    return any(compare_names(n, candidate.full_name).matched for n in group.names)


async def _allowed_clients(conn: AsyncConnection, case: cases.CaseRow) -> list[str] | None:
    """The clients the email could belong to: a client contact's clients; otherwise any."""
    rows = (
        await conn.execute(
            text(
                """
                SELECT DISTINCT cc.client_id FROM uploads u
                  JOIN inbound_emails e ON e.id = u.inbound_email_id
                  JOIN client_contacts cc ON lower(cc.email) = lower(e.from_address)
                 WHERE u.case_id = :case
                """
            ),
            {"case": case.id},
        )
    ).scalars()
    found = [str(c) for c in rows]
    return found or None


_PLACEMENT_COLUMNS = "p.id, p.candidate_id, p.client_id, p.role, p.start_date"


async def _placements_by_hash(
    conn: AsyncConnection, group: Group, clients: list[str] | None
) -> list[PlacementOption]:
    if not group.hashes:
        return []
    rows = (
        await conn.execute(
            text(
                f"""
                SELECT {_PLACEMENT_COLUMNS} FROM placements p
                  JOIN candidates c ON c.id = p.candidate_id
                 WHERE p.status = 'active'
                   AND (c.nic_hmac = ANY(:hashes) OR c.passport_hmac = ANY(:hashes))
                   AND (CAST(:clients AS text[]) IS NULL OR p.client_id = ANY(:clients))
                 ORDER BY p.start_date, p.id
                """  # noqa: S608 - constant column list
            ),
            {"hashes": list(group.hashes), "clients": clients},
        )
    ).all()
    return [PlacementOption(r.id, r.candidate_id, r.client_id, r.role, r.start_date) for r in rows]


async def _placements_by_name_and_dob(
    conn: AsyncConnection, group: Group, clients: list[str] | None
) -> list[PlacementOption]:
    """Exact normalised name, and a date of birth already read on that candidate's cases."""
    if not group.dobs or not group.names:
        return []
    wanted = {normalise_name(n) for n in group.names}
    rows = (
        await conn.execute(
            text(
                f"""
                SELECT {_PLACEMENT_COLUMNS}, c.full_name FROM placements p
                  JOIN candidates c ON c.id = p.candidate_id
                 WHERE p.status = 'active'
                   AND (CAST(:clients AS text[]) IS NULL OR p.client_id = ANY(:clients))
                 ORDER BY p.start_date, p.id
                """  # noqa: S608 - constant column list
            ),
            {"clients": clients},
        )
    ).all()
    named = [r for r in rows if normalise_name(r.full_name) in wanted]
    found: list[PlacementOption] = []
    dobs = {d.isoformat() for d in group.dobs}
    for row in named:
        seen = (
            await conn.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM extractions x JOIN cases k ON k.id = x.case_id
                         WHERE k.candidate_id = :candidate AND x.superseded_at IS NULL
                           AND x.data -> 'data' -> 'date_of_birth' ->> 'value' = ANY(:dobs))
                    """
                ),
                {"candidate": row.candidate_id, "dobs": sorted(dobs)},
            )
        ).scalar_one()
        if seen:
            found.append(
                PlacementOption(row.id, row.candidate_id, row.client_id, row.role, row.start_date)
            )
    return found


async def _target(
    conn: AsyncConnection, case: cases.CaseRow, group: Group, clients: list[str] | None
) -> tuple[str, bool]:
    """The case this group moves to (created if needed) and whether it is a triage case."""
    from lanyard_workflow.intake import resolve_case

    options = await _placements_by_hash(conn, group, clients)
    if not options:
        options = await _placements_by_name_and_dob(conn, group, clients)
    if len(options) == 1:
        target, _created = await resolve_case(
            conn, case.tenant_id, Match(MatchReason.SENDER, placement=options[0])
        )
        return target, False
    target, _created = await resolve_case(conn, case.tenant_id, Match(MatchReason.NONE))
    return target, True


async def _move(
    conn: AsyncConnection,
    source: cases.CaseRow,
    target_id: str,
    docs: list[Doc],
    split_files: set[uuid.UUID],
) -> None:
    ids = [d.document_id for d in docs]
    await conn.execute(
        text("UPDATE documents SET case_id = :target WHERE id = ANY(:ids) AND case_id = :source"),
        {"target": target_id, "ids": ids, "source": source.id},
    )
    await conn.execute(
        text("UPDATE extractions SET case_id = :target WHERE document_id = ANY(:ids)"),
        {"target": target_id, "ids": ids},
    )
    resolved = [d.document_id for d in docs if d.file_id in split_files]
    if resolved:
        # The file held several people; each of its documents now sits with its own person.
        await conn.execute(
            text(
                """
                UPDATE extractions SET data = jsonb_set(data, '{identities_detected}', '1')
                 WHERE document_id = ANY(:ids) AND superseded_at IS NULL
                """
            ),
            {"ids": resolved},
        )


async def split_people(conn: AsyncConnection, case: cases.CaseRow, pass_number: int) -> list[Moved]:
    """Move every other person's documents off `case`; the caller holds the case's row lock."""
    rows = await _documents(conn, case.id)
    if len(rows) < 2:
        return []
    cipher = _cipher()
    docs = [_doc(r, cipher) for r in rows]
    groups, _rest = group_people(docs)
    if len(groups) < 2:
        return []

    candidate = await _candidate(conn, case.candidate_id)
    staying = next((g for g in groups if _matches_candidate(g, candidate)), None)
    if staying is None:
        if case.placement_id is not None:
            # Nobody matches the placement: a person must sort it out (MULTIPLE_IDENTITIES).
            log.info("split skipped: no group matches the placement", extra={"case_id": case.id})
            return []
        staying = max(groups, key=lambda g: len(g.docs))
    leaving = [g for g in groups if g is not staying]

    files_per_group = [{d.file_id for d in g.docs} for g in groups]
    counts = Counter(f for files in files_per_group for f in files)
    split_files = {f for f, n in counts.items() if n > 1}

    clients = await _allowed_clients(conn, case)
    moved: list[Moved] = []
    for group in leaving:
        target_id, triage = await _target(conn, case, group, clients)
        if target_id == case.id:
            continue
        await _move(conn, case, target_id, group.docs, split_files)
        moved.append(Moved(target_id, tuple(d.document_id for d in group.docs), triage))
    if split_files:
        await _move(
            conn, case, case.id, [d for d in staying.docs if d.file_id in split_files], split_files
        )
    if not moved:
        return []

    targets = ", ".join(m.case_id for m in moved)
    people = len(moved)
    await cases.append_event(
        conn,
        case,
        MOVED_OUT,
        f"Documents for {people} other {'person were' if people == 1 else 'people were'} moved "
        f"to {targets}",
        payload={
            "pass": pass_number,
            "moved": [
                PersonDocumentsMoved(
                    case_id=m.case_id, document_ids=list(m.document_ids), triage=m.triage
                ).model_dump(mode="json")
                for m in moved
            ],
        },
    )
    upload_of = {d.document_id: d.upload_id for d in docs}
    for item in moved:
        target = await cases.get_case(conn, item.case_id, lock=True)
        if target is None:
            continue
        move_id = uuid.uuid5(SPLIT_NAMESPACE, f"{case.id}:{pass_number}:{item.case_id}")
        await cases.append_event(
            conn,
            target,
            MOVED_IN,
            f"{len(item.document_ids)} document(s) for this person were moved here from {case.id}",
            payload={
                "move_id": str(move_id),
                "from_case": case.id,
                "document_ids": [str(d) for d in item.document_ids],
            },
        )
        if item.triage:
            await cases.append_event(
                conn,
                target,
                "triage",
                "Documents for a person with no single matching placement; a person must choose",
                payload={"from_case": case.id},
            )
        await cases.notify(conn, target)
        upload = next((upload_of[d] for d in item.document_ids if upload_of.get(d)), None)
        run = build_envelope(
            FilesReady(upload_id=upload or move_id),
            tenant_id=case.tenant_id,
            idempotency_key=f"case.run:split:{move_id}",
            case_id=target.id,
            traceparent=current_traceparent(),
            message_id=uuid.uuid5(SPLIT_NAMESPACE, f"{case.tenant_id}:run:{move_id}"),
        )
        await write_outbox(
            conn, run, producer="workflow", routing_key=lane_queue(_lane(target.lane))
        )
    log.info(
        "documents moved to their own people's cases",
        extra={"case_id": case.id, "targets": [m.case_id for m in moved]},
    )
    return moved


def drop_moved(
    summary: Any, moved: list[Moved], files: dict[uuid.UUID, tuple[uuid.UUID, tuple[int, ...]]]
) -> Any:
    """The pass's proposal without the documents that moved during the run (SPEC-30): their
    evidence, citations and the `MULTIPLE_IDENTITIES` reason the split resolved. `files` maps a
    moved document to its file and pages."""
    from lanyard_contracts.case import ItemState, Reason

    gone = {d for m in moved for d in m.document_ids}
    if not gone:
        return summary
    cited = {f"document:{d}" for d in gone}
    pages = {(str(f), p) for d in gone if d in files for f, ps in [files[d]] for p in ps}

    def keep_citation(c: str) -> bool:
        return c not in cited

    def clean(reasons: list[Reason]) -> list[Reason]:
        out = []
        for reason in reasons:
            if reason.code == "MULTIPLE_IDENTITIES":
                continue  # resolved: each person now has their own case
            citations = [c for c in reason.citations if keep_citation(c)]
            if citations:
                out.append(reason.model_copy(update={"citations": citations}))
        return out

    proposal = summary.proposal
    items = []
    for item in proposal.items:
        evidence = [e for e in item.evidence if (e.file_id, e.page) not in pages]
        status = item.status
        if not evidence and item.evidence and status is ItemState.SATISFIED:
            status = ItemState.MISSING
        items.append(item.model_copy(update={"evidence": evidence, "status": status}))
    reasons = clean(list(proposal.reasons)) or [
        Reason(
            code="DOCUMENTS_MOVED",
            text="Documents for other people were moved to their own cases; this case is "
            "checked with the documents that remain.",
            citations=["workflow.split"],
        )
    ]
    summary.proposal = proposal.model_copy(update={"items": items, "reasons": reasons})
    summary.forced_reasons = clean(list(summary.forced_reasons))
    summary.citations = sorted(
        {*(c for c in summary.citations if keep_citation(c)), "workflow.split"}
    )
    summary.extraction_document_ids = [
        d for d in summary.extraction_document_ids if uuid.UUID(d) not in gone
    ]
    return summary


def _lane(value: str) -> Any:
    from lanyard_contracts.case import Lane

    return Lane(value)
