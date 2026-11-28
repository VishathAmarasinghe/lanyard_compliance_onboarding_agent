"""The SPEC-09 stub proposal, kept for tests and the graph export (`StubChecker`).

It looks only at what intake and the scan already know (R09-2): a case with a refused file, a
file-sharing link, or no file at all goes to Waiting on candidate; a triage case and everything
else go to Needs review. It never proposes Ready. Lane workers run the agent (SPEC-14) instead,
and every proposal, the stub's included, passes the real policy gate (SPEC-15).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from lanyard_contracts.case import Reason, Route
from lanyard_contracts.proposal import ProposedRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_REFUSAL_TEXT = {
    "infected": "did not pass the virus scan; please send a fresh copy",
    "encrypted": "is password-protected; please send a copy that opens without a password",
    "unsupported": "is in a format we cannot accept; please send a PDF, JPG, PNG or HEIC",
    "too_large": "is too large; please send a smaller file",
    "corrupt": "could not be opened; please send a fresh copy",
    "macro": "contains macros, which we cannot accept; please send a PDF instead",
    "active_content": "contains active content, which we cannot accept; please send a PDF",
    "archive_limit": "is an archive we could not open safely; please attach the files directly",
    "rejected_at_intake": "was one file too many for one email; please send it separately",
}


@dataclass(frozen=True)
class CaseFiles:
    """What the scan and intake recorded for the uploads one Checking pass covers."""

    passed: int
    refused: list[tuple[uuid.UUID, str, str]]  # file ID, file name, reason
    link_hosts: list[str]


async def files_of(conn: AsyncConnection, upload_ids: list[uuid.UUID]) -> CaseFiles:
    rows = (
        await conn.execute(
            text(
                """
                SELECT id, filename, scan_status, scan_failure_reason
                  FROM upload_files
                 WHERE upload_id = ANY(:uploads)
                 ORDER BY created_at, filename
                """
            ),
            {"uploads": upload_ids},
        )
    ).all()
    hosts = (
        await conn.execute(
            text(
                """
                SELECT DISTINCT link ->> 'host' AS host
                  FROM uploads u
                  JOIN inbound_emails e ON e.id = u.inbound_email_id
                 CROSS JOIN LATERAL jsonb_array_elements(e.links_found) AS link
                 WHERE u.id = ANY(:uploads)
                 ORDER BY 1
                """
            ),
            {"uploads": upload_ids},
        )
    ).scalars()
    # An archive's own row stays pending: its members carry the verdicts.
    passed = sum(1 for row in rows if row.scan_status == "passed")
    refused = [
        (row.id, row.filename, row.scan_failure_reason)
        for row in rows
        if row.scan_status == "failed" and row.scan_failure_reason
    ]
    return CaseFiles(passed=passed, refused=refused, link_hosts=[str(h) for h in hosts])


def stub_proposal(files: CaseFiles, *, triage: bool) -> ProposedRoute:
    if triage:
        return ProposedRoute(
            route=Route.NEEDS_REVIEW,
            items=[],
            reasons=[
                Reason(
                    code="TRIAGE_PLACEMENT",
                    text="This email could not be matched to one placement; choose the placement.",
                    citations=["workflow.matching"],
                )
            ],
        )
    reasons: list[Reason] = [
        Reason(
            code="FILE_REFUSED",
            text=f"{name} {_REFUSAL_TEXT.get(reason, 'could not be used')}.",
            citations=[f"scan:{file_id}"],
        )
        for file_id, name, reason in files.refused
    ]
    reasons += [
        Reason(
            code="LINK_NOT_FETCHED",
            text=f"A link to {host} was not opened; please attach the files to the email.",
            citations=[f"intake:link:{host}"],
        )
        for host in files.link_hosts
    ]
    if files.passed == 0 and not files.refused:
        reasons.append(
            Reason(
                code="NO_DOCUMENTS",
                text="No documents arrived; please attach them to your reply.",
                citations=["intake:no_files"],
            )
        )
    if reasons:
        return ProposedRoute(route=Route.WAITING_ON_CANDIDATE, items=[], reasons=reasons)
    return ProposedRoute(
        route=Route.NEEDS_REVIEW,
        items=[],
        reasons=[
            Reason(
                code="AGENT_NOT_AVAILABLE",
                text=(
                    "The documents passed the scan; a person reviews them until checking is "
                    "automated."
                ),
                citations=["workflow.stub"],
            )
        ],
    )
