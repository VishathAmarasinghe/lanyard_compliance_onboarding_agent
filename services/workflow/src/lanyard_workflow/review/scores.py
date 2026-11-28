"""People's review decisions and corrections as Langfuse scores (SPEC-21 R21-4).

Each applied review becomes a `review.decision` score, and each field correction also a
`review.correction` score, on the latest agent run's `invoke_agent` observation, so Langfuse
shows how often people overrule or fix the agent next to the run itself. The same events feed
the `lanyard_review_decisions` and `lanyard_review_corrections` counters behind the dashboard's
correction-rate alert.

Score IDs are derived from the review, so a transaction that is retried sends the same score
again rather than a second one. Comments carry no personal data: the decision kind, the next
step and the corrected field's name, never its value. Without Langfuse nothing is sent; the
metrics are counted either way.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from py_common.telemetry import metrics as m
from py_common.telemetry.langfuse import send_score
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

SCORE_NAMESPACE = uuid.UUID("4b9d2f1e-7c3a-4e8b-a6d5-1f2e3c4d5a6b")


def score_id(review_id: uuid.UUID, name: str) -> str:
    return str(uuid.uuid5(SCORE_NAMESPACE, f"{review_id}:{name}"))


def _field(decision: Any) -> str | None:
    if not isinstance(decision, dict):
        return None
    correction = decision.get("correction")
    if not isinstance(correction, dict):
        return None
    path = str(correction.get("field_path") or "")
    return path.rsplit(".", 1)[-1][:80] or None


async def score_review(
    conn: AsyncConnection,
    *,
    case_id: str,
    client_id: str | None,
    review_id: uuid.UUID,
    kind: str,
    next_node: str,
) -> None:
    """Count the decision and send it as scores on the case's latest agent run."""
    client = client_id or "none"
    m.review_decisions.add(1, {"client_id": client, "decision": kind})
    row = (
        await conn.execute(
            text(
                """
                SELECT r.decision, run.trace_id, run.observation_id
                  FROM reviews r
                  LEFT JOIN LATERAL (
                        SELECT trace_id, observation_id FROM agent_runs
                         WHERE case_id = r.case_id AND trace_id IS NOT NULL
                         ORDER BY started_at DESC LIMIT 1
                  ) run ON true
                 WHERE r.id = :id
                """
            ),
            {"id": review_id},
        )
    ).first()
    decision = row.decision if row is not None else None
    if isinstance(decision, str):
        decision = json.loads(decision)
    field = _field(decision) if kind == "correct_field" else None
    if field is not None:
        m.review_corrections.add(1, {"client_id": client, "field": field})
    if row is None or row.trace_id is None:
        return
    common = {
        "trace_id": row.trace_id,
        "observation_id": row.observation_id,
        "data_type": "CATEGORICAL",
        "metadata": {"case_id": case_id, "client_id": client, "review_id": str(review_id)},
    }
    send_score(
        name="review.decision",
        value=kind,
        comment=f"{kind}; next: {next_node}",
        score_id=score_id(review_id, "review.decision"),
        **common,
    )
    if field is not None:
        send_score(
            name="review.correction",
            value=field,
            comment=f"A reviewer corrected {field}",
            score_id=score_id(review_id, "review.correction"),
            **common,
        )
