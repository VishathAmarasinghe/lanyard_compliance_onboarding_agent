"""The review packet: what a paused case shows the person who decides it (SPEC-16 commit 1).

It is the payload of the review node's `interrupt()` and holds IDs, codes and plain words only,
never a document's values: the reasons to decide one by one, the required items with their
status and evidence references, whether the run was degraded or a security issue froze the case,
and what the agent could not verify. The screen loads the evidence itself through the API.
"""

from __future__ import annotations

from typing import Any

from py_common.masking import mask
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow.review.route import latest_decision


async def review_packet(conn: AsyncConnection, case_id: str) -> dict[str, Any]:
    case = (
        await conn.execute(
            text(
                "SELECT id, version, state, degraded, security_flag, triage, review_due_at "
                "FROM cases WHERE id = :id"
            ),
            {"id": case_id},
        )
    ).one()
    decision = await latest_decision(conn, case_id)
    reasons = list(decision.reasons) if decision is not None else []
    items = list(decision.items) if decision is not None else []
    return {
        "case_id": case.id,
        "case_version": case.version,
        "decision_id": str(decision.id) if decision is not None else None,
        "reasons": [
            # Reason texts can quote a value: masked, because the packet is checkpointed.
            {"code": r["code"], "text": mask(r["text"]), "citations": r.get("citations", [])}
            for r in reasons
        ],
        "items": [
            {
                "requirement_id": i["requirement_id"],
                "status": i["status"],
                "evidence": [
                    {"file_id": e.get("file_id"), "page": e.get("page")}
                    for e in i.get("evidence", [])
                ],
            }
            for i in items
        ],
        "not_verified": [i["requirement_id"] for i in items if i["status"] != "satisfied"],
        "degraded": bool(case.degraded),
        "security": bool(case.security_flag),
        "triage": bool(case.triage),
        "review_due_at": case.review_due_at.isoformat() if case.review_due_at else None,
    }
