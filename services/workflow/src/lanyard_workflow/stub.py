"""The stub agent and stub gate: placeholders until SPEC-14 (agent) and SPEC-15 (policy gate).

The stub proposal looks only at what intake and the scan already know (R09-2): a case with a
refused file, a file-sharing link, or no file at all goes to Waiting on candidate with a
placeholder draft; a triage case and everything else go to Needs review. It never proposes
Ready. The stub gate already keeps the gate's one promise: it may make a route safer, never
riskier, so a Ready proposal becomes Needs review until the real gate exists.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from lanyard_contracts.case import CaseState, Reason, Route
from lanyard_contracts.proposal import ProposedRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.cases import TRANSITIONS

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


@dataclass(frozen=True)
class GateResult:
    route: Route
    reasons: list[Reason]
    conditions: list[str]


def stub_gate(proposal: ProposedRoute, current: CaseState) -> GateResult:
    """Allowed from the current state, and never riskier than proposed (architecture section 8)."""
    target = CaseState(proposal.route.value)
    if target not in TRANSITIONS[current]:
        return GateResult(
            Route.NEEDS_REVIEW,
            [
                *proposal.reasons,
                Reason(
                    code="GATE_ROUTE_NOT_ALLOWED",
                    text="That route is not allowed from the case's state; a person decides.",
                    citations=["gate.transition"],
                ),
            ],
            ["route_not_allowed"],
        )
    if proposal.route is Route.READY:
        return GateResult(
            Route.NEEDS_REVIEW,
            [
                *proposal.reasons,
                Reason(
                    code="GATE_NOT_READY",
                    text="Automatic approval needs the policy gate; a person approves for now.",
                    citations=["gate.stub"],
                ),
            ],
            ["gate_not_available"],
        )
    return GateResult(proposal.route, list(proposal.reasons), [])


def placeholder_draft(reasons: list[Reason]) -> str:
    """A plain request listing what is needed; the real draft comes from templates (SPEC-15)."""
    lines = "\n".join(f"- {reason.text}" for reason in reasons)
    return (
        "Hello,\n\nThank you for your email. To continue, we need the following:\n"
        f"{lines}\n\nThank you."
    )
