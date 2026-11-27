"""Which case a settled upload belongs to (SPEC-09 R09-1, PRD B4 to B6).

Matching resolves to a placement and then to its open case, in this order:

1. Thread headers: `In-Reply-To` and `References` against message IDs already on a case (inbound
   emails, and outbound emails the action runner sent), then the provider's thread ID.
2. A case reference (`TB-YYYY-NNNN`) in the subject.
3. An explicit case or placement named by a manual upload (only one the uploader may see).
4. The sender against candidate emails with an active placement. For a forward from a
   coordinator or a client contact, the original sender is used instead.

Exactly one active placement attaches to its case (created the first time documents arrive).
Two or more give a triage case listing every placement that fits; none gives a triage case with
no placement. Lanyard never guesses between placements.
"""

from __future__ import annotations

import enum
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


class MatchedBy(enum.StrEnum):
    THREAD = "thread"
    SUBJECT = "subject"
    EXPLICIT_CASE = "explicit_case"
    EXPLICIT_PLACEMENT = "explicit_placement"
    SENDER = "sender"
    AMBIGUOUS = "ambiguous"
    NONE = "none"


@dataclass(frozen=True)
class PlacementOption:
    placement_id: uuid.UUID
    candidate_id: uuid.UUID
    client_id: str
    role: str
    start_date: date

    def describe(self) -> dict[str, str]:
        return {
            "placement_id": str(self.placement_id),
            "client_id": self.client_id,
            "role": self.role,
            "start_date": self.start_date.isoformat(),
        }


@dataclass(frozen=True)
class Match:
    by: MatchedBy
    case_id: str | None = None
    placement: PlacementOption | None = None
    candidate_id: uuid.UUID | None = None
    options: list[PlacementOption] = field(default_factory=list)

    @property
    def triage(self) -> bool:
        return self.by in {MatchedBy.AMBIGUOUS, MatchedBy.NONE}


@dataclass(frozen=True)
class UploadFacts:
    """What matching may use: the upload, and the email it came with, if any."""

    upload_id: uuid.UUID
    named_case_id: str | None
    named_placement_id: uuid.UUID | None
    uploaded_by: uuid.UUID | None
    sender: str | None
    forwarded_from: str | None
    is_forward: bool
    subject: str
    thread_refs: list[str]
    provider_thread_id: str | None
    inbound_email_id: uuid.UUID | None


async def _open_case(conn: AsyncConnection, case_id: str) -> str | None:
    result = await conn.execute(
        text("SELECT id FROM cases WHERE id = :id AND state <> 'closed'"), {"id": case_id}
    )
    return result.scalar_one_or_none()


async def _by_thread(conn: AsyncConnection, facts: UploadFacts) -> str | None:
    if facts.thread_refs:
        result = await conn.execute(
            text(
                """
                SELECT c.id FROM inbound_emails e
                  JOIN uploads u ON u.inbound_email_id = e.id
                  JOIN cases c ON c.id = u.case_id
                 WHERE e.message_id = ANY(:refs) AND c.state <> 'closed'
                UNION ALL
                SELECT c.id FROM outbox o
                  JOIN cases c ON c.id = o.case_id
                 WHERE o.event_type = 'action.requested' AND o.external_id = ANY(:refs)
                   AND c.state <> 'closed'
                LIMIT 1
                """
            ),
            {"refs": facts.thread_refs},
        )
        found = result.scalar_one_or_none()
        if found:
            return str(found)
    if facts.provider_thread_id:
        result = await conn.execute(
            text(
                """
                SELECT c.id FROM inbound_emails e
                  JOIN uploads u ON u.inbound_email_id = e.id
                  JOIN cases c ON c.id = u.case_id
                 WHERE e.provider_thread_id = :thread AND e.id IS DISTINCT FROM :email
                   AND c.state <> 'closed'
                 ORDER BY e.received_at DESC LIMIT 1
                """
            ),
            {"thread": facts.provider_thread_id, "email": facts.inbound_email_id},
        )
        found = result.scalar_one_or_none()
        if found:
            return str(found)
    return None


async def _by_subject(conn: AsyncConnection, subject: str) -> str | None:
    result = await conn.execute(text("SELECT case_prefix FROM tenants"))
    prefix = result.scalar_one_or_none()
    if not prefix or not subject:
        return None
    for reference in re.findall(rf"\b({re.escape(prefix)}-\d{{4}}-\d{{4,6}})\b", subject.upper()):
        case_id = await _open_case(conn, reference)
        if case_id:
            return case_id
    return None


_PLACEMENTS = """
    SELECT p.id, p.candidate_id, p.client_id, p.role, p.start_date
      FROM placements p
"""


def _options(rows: Any) -> list[PlacementOption]:
    return [
        PlacementOption(row.id, row.candidate_id, row.client_id, row.role, row.start_date)
        for row in rows
    ]


async def _uploader_may_see(
    conn: AsyncConnection, user_id: uuid.UUID | None, client_id: str
) -> bool:
    if user_id is None:
        return False
    result = await conn.execute(
        text(
            """
            SELECT EXISTS (
                SELECT 1 FROM users u
                 WHERE u.id = :user AND u.active
                   AND (u.role IN ('admin', 'compliance_lead')
                        OR EXISTS (SELECT 1 FROM user_client_assignments a
                                    WHERE a.user_id = u.id AND a.client_id = :client)))
            """
        ),
        {"user": user_id, "client": client_id},
    )
    return bool(result.scalar_one())


async def _explicit_placement(conn: AsyncConnection, facts: UploadFacts) -> PlacementOption | None:
    if facts.named_placement_id is None:
        return None
    result = await conn.execute(
        text(_PLACEMENTS + " WHERE p.id = :id AND p.status = 'active'"),
        {"id": facts.named_placement_id},
    )
    options = _options(result.all())
    if options and await _uploader_may_see(conn, facts.uploaded_by, options[0].client_id):
        return options[0]
    return None


async def _sender_address(conn: AsyncConnection, facts: UploadFacts) -> str | None:
    """The sender, or the original sender when staff or a client contact forwarded the email."""
    if facts.sender is None:
        return None
    if facts.is_forward and facts.forwarded_from:
        result = await conn.execute(
            text(
                """
                SELECT EXISTS (SELECT 1 FROM users WHERE lower(email) = :sender)
                    OR EXISTS (SELECT 1 FROM client_contacts WHERE lower(email) = :sender)
                """
            ),
            {"sender": facts.sender.lower()},
        )
        if result.scalar_one():
            return facts.forwarded_from.lower()
    return facts.sender.lower()


async def _by_sender(conn: AsyncConnection, facts: UploadFacts) -> Match:
    address = await _sender_address(conn, facts)
    if address is None:
        return Match(MatchedBy.NONE)
    result = await conn.execute(
        text(
            _PLACEMENTS
            + """
              JOIN candidates c ON c.id = p.candidate_id
             WHERE lower(c.email) = :address AND p.status = 'active'
             ORDER BY p.start_date, p.id
            """
        ),
        {"address": address},
    )
    options = _options(result.all())
    if len(options) == 1:
        return Match(MatchedBy.SENDER, placement=options[0], candidate_id=options[0].candidate_id)
    if len(options) > 1:
        candidates = {option.candidate_id for option in options}
        candidate = next(iter(candidates)) if len(candidates) == 1 else None
        return Match(MatchedBy.AMBIGUOUS, candidate_id=candidate, options=options)
    return Match(MatchedBy.NONE)


async def match_upload(conn: AsyncConnection, facts: UploadFacts) -> Match:
    """Find the case or placement for an upload; see the module docstring for the order."""
    case_id = await _by_thread(conn, facts)
    if case_id:
        return Match(MatchedBy.THREAD, case_id=case_id)
    case_id = await _by_subject(conn, facts.subject)
    if case_id:
        return Match(MatchedBy.SUBJECT, case_id=case_id)
    if facts.named_case_id:
        case_id = await _open_case(conn, facts.named_case_id)
        if case_id:
            return Match(MatchedBy.EXPLICIT_CASE, case_id=case_id)
    placement = await _explicit_placement(conn, facts)
    if placement:
        return Match(
            MatchedBy.EXPLICIT_PLACEMENT, placement=placement, candidate_id=placement.candidate_id
        )
    return await _by_sender(conn, facts)
