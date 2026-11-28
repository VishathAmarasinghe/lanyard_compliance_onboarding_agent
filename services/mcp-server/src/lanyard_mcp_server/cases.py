"""Case reads for the MCP tools, through the client-scoped `mcp_cases` view (migration 0009).

Every transaction sets the tenant and the caller's client, then turns read-only; the view returns
nothing for any other client, and the role can read nothing else. Text that leaves the server
is masked (identity, passport and bank numbers, dates of birth, emails, phones).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any

from py_common.db import Database
from py_common.masking import mask
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_mcp_server.credentials import Caller

STATE_LABEL = {
    "received": "Received",
    "checking": "Checking",
    "waiting_on_candidate": "Waiting on candidate",
    "needs_review": "Needs review",
    "client_signoff": "Client sign-off",
    "ready": "Ready",
    "closed": "Closed",
}

NEXT_STEP = {
    "received": "Lanyard is matching the email to a placement.",
    "checking": "Lanyard is checking the documents now.",
    "waiting_on_candidate": "Waiting for the candidate to send the open items.",
    "needs_review": "A coordinator must review the reasons listed.",
    "client_signoff": "Waiting for the client's HR to sign off.",
    "ready": "All checks passed; ready to start.",
    "closed": "The case is closed.",
}

COLUMNS = (
    "case_id, client_id, client_name, candidate_name, role, country, start_date, state, "
    "priority, review_due_at, updated_at, reasons, items, pending_approvals"
)


def _iso(value: Any) -> str | None:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return None if value is None else str(value)


def _reasons(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for reason in raw or []:
        if isinstance(reason, dict):
            out.append(
                {
                    "code": str(reason.get("code", "")),
                    "text": mask(str(reason.get("text", ""))),
                }
            )
    return out


def _open_items(raw: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in raw or []:
        if isinstance(item, dict) and item.get("status") != "satisfied":
            out.append(
                {
                    "requirement_id": str(item.get("requirement_id", "")),
                    "status": str(item.get("status", "")),
                }
            )
    return out


def case_view(row: Any) -> dict[str, Any]:
    """A case as an assistant sees it: where it is, what blocks it and what happens next."""
    state = str(row.state)
    return {
        "case_id": row.case_id,
        "client": row.client_name,
        "candidate_name": row.candidate_name,
        "role": row.role,
        "start_date": _iso(row.start_date),
        "state": state,
        "state_label": STATE_LABEL.get(state, state),
        "priority": row.priority,
        "blocking": _reasons(row.reasons) if state not in ("ready", "closed") else [],
        "open_items": _open_items(row.items) if state not in ("ready", "closed") else [],
        "pending_approvals": int(row.pending_approvals or 0),
        "review_due_at": _iso(row.review_due_at),
        "next_step": NEXT_STEP.get(state, ""),
        "updated_at": _iso(row.updated_at),
    }


def _like(fragment: str) -> str:
    escaped = fragment.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class CaseReader:
    def __init__(self, db: Database) -> None:
        self._db = db

    @asynccontextmanager
    async def _scoped(self, caller: Caller) -> AsyncIterator[AsyncConnection]:
        async with self._db.transaction(caller.tenant_id) as conn:
            await conn.execute(
                text("SELECT set_config('app.mcp_client_id', :c, true)"), {"c": caller.client_id}
            )
            await conn.execute(text("SET LOCAL transaction_read_only = on"))
            yield conn

    async def by_id(self, caller: Caller, case_id: str) -> dict[str, Any] | None:
        async with self._scoped(caller) as conn:
            row = (
                await conn.execute(
                    text(f"SELECT {COLUMNS} FROM mcp_cases WHERE case_id = :id"),  # noqa: S608
                    {"id": case_id.strip()[:40]},
                )
            ).first()
        return case_view(row) if row else None

    async def by_name(self, caller: Caller, name: str, limit: int = 5) -> list[dict[str, Any]]:
        async with self._scoped(caller) as conn:
            rows = (
                await conn.execute(
                    text(
                        f"SELECT {COLUMNS} FROM mcp_cases "  # noqa: S608
                        "WHERE candidate_name ILIKE :name ESCAPE '\\' "
                        "ORDER BY (state = 'closed'), start_date NULLS LAST, case_id LIMIT :n"
                    ),
                    {"name": _like(name.strip()[:200]), "n": limit},
                )
            ).all()
        return [case_view(row) for row in rows]

    async def needing_review(self, caller: Caller, limit: int = 20) -> list[dict[str, Any]]:
        async with self._scoped(caller) as conn:
            rows = (
                await conn.execute(
                    text(
                        f"SELECT {COLUMNS} FROM mcp_cases "  # noqa: S608
                        "WHERE state = 'needs_review' "
                        "ORDER BY review_due_at NULLS LAST, start_date NULLS LAST, case_id "
                        "LIMIT :n"
                    ),
                    {"n": limit},
                )
            ).all()
        return [case_view(row) for row in rows]
