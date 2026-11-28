"""Builders for the review, approval, sign-off and timer tests (SPEC-16, SPEC-18)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from langgraph.checkpoint.memory import InMemorySaver
from lanyard_contracts.events import (
    ReviewDecided,
    ReviewDecidedEnvelope,
    SignoffDecided,
    SignoffDecidedEnvelope,
    TimerFiredEnvelope,
    build_envelope,
    parse_envelope,
)
from lanyard_contracts.review import SignoffDecision
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import handle_files_ready
from lanyard_workflow.review.consumer import (
    handle_review_decided,
    handle_signoff_decided,
    handle_timer_fired,
)
from lanyard_workflow.runner import CaseRunner
from py_common.messaging.consumer import MessageContext
from pydantic import TypeAdapter
from workflow_testkit import TENANT, Upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

SECRET = "test-signoff-secret"  # noqa: S105 - a test value, never a real secret
DECISION: TypeAdapter[Any] = TypeAdapter(Any)


def make_runner(env: Env, *, clock: Any = None) -> CaseRunner:
    nodes = CaseNodes(env.db, signoff_secret=lambda: SECRET, clock=clock)
    return CaseRunner(env.db, build_case_graph(nodes, InMemorySaver()))


async def settle(env: Env, upload: Upload) -> str:
    async with env.db.transaction(TENANT) as conn:
        await handle_files_ready(MessageContext(upload.envelope(), conn, 0, "case.files_ready"))
    return str(scalar(env.admin, "SELECT case_id FROM uploads WHERE id = :u", u=upload.upload_id))


def state_of(env: Env, case_id: str) -> str:
    return str(scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id))


def version_of(env: Env, case_id: str) -> int:
    return int(scalar(env.admin, "SELECT version FROM cases WHERE id = :c", c=case_id))


def packet(env: Env, case_id: str) -> list[dict[str, Any]]:
    found = scalar(
        env.admin,
        "SELECT reasons FROM decisions WHERE case_id = :c ORDER BY created_at DESC, id DESC "
        "LIMIT 1",
        c=case_id,
    )
    return list(found or [])


def events(env: Env, case_id: str) -> list[str]:
    return [
        r.type
        for r in rows(
            env.admin, "SELECT type FROM case_events WHERE case_id = :c ORDER BY seq", c=case_id
        )
    ]


def approve_all(reasons: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "kind": "decide_reasons",
        "decisions": [{"reason_code": r["code"], "decision": "approve"} for r in reasons],
    }


def review_envelope(
    env: Env,
    case_id: str,
    decision: dict[str, Any],
    *,
    reviewer: uuid.UUID | None = None,
    version: int | None = None,
    review_id: uuid.UUID | None = None,
) -> ReviewDecidedEnvelope:
    rid = review_id or uuid.uuid4()
    envelope = build_envelope(
        ReviewDecided.model_validate(
            {
                "review_id": rid,
                "reviewer_id": reviewer or env.seed.dilini,
                "decided_at": datetime.now(UTC),
                "decision": decision,
            }
        ),
        tenant_id=TENANT,
        idempotency_key=f"{case_id}:review:{rid}",
        case_id=case_id,
        expected_case_version=version if version is not None else version_of(env, case_id),
    )
    assert isinstance(envelope, ReviewDecidedEnvelope)
    return envelope


async def deliver(env: Env, runner: CaseRunner, envelope: Any) -> None:
    handlers = {
        "case.review_decided": handle_review_decided,
        "case.signoff_decided": handle_signoff_decided,
        "case.timer_fired": handle_timer_fired,
    }
    async with env.db.transaction(TENANT) as conn:
        context = MessageContext(envelope, conn, 0, envelope.type.value)
        await handlers[envelope.type.value](runner, env.db, context)


async def decide(
    env: Env, runner: CaseRunner, case_id: str, decision: dict[str, Any], **kw: Any
) -> ReviewDecidedEnvelope:
    envelope = review_envelope(env, case_id, decision, **kw)
    await deliver(env, runner, envelope)
    return envelope


def signoff_envelope(
    env: Env, case_id: str, token_id: uuid.UUID, decision: str, comment: str | None = None
) -> SignoffDecidedEnvelope:
    envelope = build_envelope(
        SignoffDecided(
            token_id=token_id,
            decided_at=datetime.now(UTC),
            decision=SignoffDecision.model_validate({"decision": decision, "comment": comment}),
        ),
        tenant_id=TENANT,
        idempotency_key=f"{case_id}:signoff:{token_id}",
        case_id=case_id,
        expected_case_version=version_of(env, case_id),
    )
    assert isinstance(envelope, SignoffDecidedEnvelope)
    return envelope


def timer_envelopes(env: Env, case_id: str) -> list[TimerFiredEnvelope]:
    found = rows(
        env.admin,
        "SELECT envelope FROM outbox WHERE case_id = :c AND event_type = 'case.timer_fired' "
        "ORDER BY created_at",
        c=case_id,
    )
    out = []
    for row in found:
        envelope = parse_envelope(json.dumps(row.envelope))
        assert isinstance(envelope, TimerFiredEnvelope)
        out.append(envelope)
    return out


def pending_approvals(env: Env, case_id: str) -> list[Any]:
    return rows(
        env.admin,
        "SELECT id, email_purpose, status, payload FROM approvals WHERE case_id = :c "
        "ORDER BY created_at",
        c=case_id,
    )


def set_settings(env: Env, client: str, **changes: Any) -> None:
    current = dict(scalar(env.admin, "SELECT settings FROM clients WHERE id = :c", c=client))
    current.update(changes)
    with env.admin.begin() as conn:
        from sqlalchemy import text

        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(
            text("UPDATE clients SET settings = CAST(:s AS jsonb) WHERE id = :c"),
            {"s": json.dumps(current), "c": client},
        )


def execute(env: Env, sql: str, **params: Any) -> None:
    from sqlalchemy import text

    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(text(sql), params)
