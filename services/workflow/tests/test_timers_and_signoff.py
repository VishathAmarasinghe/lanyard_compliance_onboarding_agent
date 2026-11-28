"""SPEC-18 acceptance against a real Postgres: the durable scheduler, reminders and the chase
limit, review escalation, start-date escalation, sign-off links, placement start and retention
(R18-1 to R18-6)."""

from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_contracts.events import FailureReason
from lanyard_workflow.retention.job import RetentionJob
from lanyard_workflow.review.tokens import sign_token, token_hash, verify_token
from lanyard_workflow.scheduler.loop import Scheduler, fire_due
from pipeline_kit import configure_clients
from py_common.messaging.errors import StaleMessage
from review_kit import (
    SECRET,
    approve_all,
    decide,
    deliver,
    events,
    execute,
    make_runner,
    packet,
    set_settings,
    settle,
    signoff_envelope,
    state_of,
    timer_envelopes,
)
from workflow_testkit import TENANT, TestFile, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration

PRIYA = "priya.nair@example.test"


async def kasun_waiting(env: Env) -> tuple[str, Any]:
    """Kasun's case waiting on him: his only file was password-protected."""
    configure_clients(env.admin)
    runner = make_runner(env)
    upload = add_upload(env.admin, [TestFile("nic.pdf", reason=FailureReason.ENCRYPTED)])
    case_id = await settle(env, upload)
    await runner.run(TENANT, case_id)
    assert state_of(env, case_id) == "waiting_on_candidate"
    return case_id, runner


def job(env: Env, case_id: str, kind: str) -> Any:
    found = rows(
        env.admin,
        "SELECT id, fire_at, payload, status FROM scheduled_jobs WHERE case_id = :c AND kind = :k "
        "AND status = 'pending' ORDER BY fire_at",
        c=case_id,
        k=kind,
    )
    assert found, f"no pending {kind} timer"
    return found[0]


async def fire(env: Env, runner: Any, case_id: str, at: datetime) -> None:
    """Run the scheduler with a frozen clock, then deliver what it published."""
    before = len(timer_envelopes(env, case_id))
    await fire_due(env.db, TENANT, now=at)
    for envelope in timer_envelopes(env, case_id)[before:]:
        with contextlib.suppress(StaleMessage):
            await deliver(env, runner, envelope)


# ------------------------------------------------------------------- reminders, chase limit


async def test_a_reminder_fires_after_the_interval_and_the_chase_limit_sends_to_review(
    env: Env,
) -> None:
    case_id, runner = await kasun_waiting(env)
    set_settings(env, "lumio", chase_limit=1)
    first = job(env, case_id, "reminder")
    # Lumio reminds after 2 working days, counted in the Sri Lankan calendar.
    assert first.fire_at.date() > datetime.now(UTC).date()
    # Nothing is due before the interval.
    assert await fire_due(env.db, TENANT, now=first.fire_at - timedelta(minutes=1)) == 0

    await fire(env, runner, case_id, first.fire_at + timedelta(minutes=1))
    assert state_of(env, case_id) == "waiting_on_candidate"
    reminders = rows(
        env.admin,
        "SELECT status, payload FROM approvals WHERE case_id = :c AND email_purpose = 'reminder'",
        c=case_id,
    )
    assert len(reminders) == 1 and reminders[0].status == "pending"
    assert "reminder_drafted" in events(env, case_id)

    second = job(env, case_id, "reminder")
    assert second.payload == {"reminder": 2}
    await fire(env, runner, case_id, second.fire_at + timedelta(minutes=1))
    assert state_of(env, case_id) == "needs_review"
    assert [r["code"] for r in packet(env, case_id)] == ["CHASE_LIMIT_REACHED"]
    # Entering review cancelled the reminders and set the review time limit.
    assert (
        scalar(
            env.admin,
            "SELECT count(*) FROM scheduled_jobs WHERE case_id = :c AND kind = 'reminder' "
            "AND status = 'pending'",
            c=case_id,
        )
        == 0
    )
    assert job(env, case_id, "review_timeout")


async def test_a_timer_for_a_state_the_case_left_is_dropped(env: Env) -> None:
    case_id, runner = await kasun_waiting(env)
    first = job(env, case_id, "reminder")
    # A person moves the case on before the reminder is due.
    await decide(env, runner, case_id, {"kind": "withdraw"})
    assert scalar(env.admin, "SELECT status FROM scheduled_jobs WHERE id = :j", j=first.id) == (
        "cancelled"
    )
    assert await fire_due(env.db, TENANT, now=first.fire_at + timedelta(days=1)) == 0


async def test_a_review_not_picked_up_in_time_is_escalated(env: Env) -> None:
    case_id, runner = await kasun_waiting(env)
    set_settings(env, "lumio", chase_limit=0)
    await fire(env, runner, case_id, job(env, case_id, "reminder").fire_at + timedelta(minutes=1))
    assert state_of(env, case_id) == "needs_review"
    timeout = job(env, case_id, "review_timeout")
    await fire(env, runner, case_id, timeout.fire_at + timedelta(minutes=1))
    assert "review_escalated" in events(env, case_id)
    assert (
        scalar(env.admin, "SELECT count(*) FROM audit_log WHERE action = 'review.escalated'") == 1
    )
    slack = rows(
        env.admin,
        "SELECT envelope FROM outbox WHERE case_id = :c "
        "AND idempotency_key LIKE '%review_escalated%'",
        c=case_id,
    )
    assert len(slack) == 1


# ------------------------------------------------------------------------ start date at risk


async def test_five_working_days_before_the_start_a_waiting_case_goes_to_review(env: Env) -> None:
    case_id, runner = await kasun_waiting(env)
    escalation = job(env, case_id, "start_date_escalation")
    start = scalar(env.admin, "SELECT start_date FROM cases WHERE id = :c", c=case_id)
    from py_common.calendar import calendars

    expected = calendars().for_country("LK").add_working_days(start, -5)
    assert escalation.fire_at.date() == expected

    await fire(env, runner, case_id, escalation.fire_at + timedelta(minutes=1))
    assert state_of(env, case_id) == "needs_review"
    assert [r["code"] for r in packet(env, case_id)] == ["START_DATE_AT_RISK"]
    case = rows(env.admin, "SELECT priority, lane FROM cases WHERE id = :c", c=case_id)[0]
    assert (case.priority, case.lane) == ("urgent", "urgent")
    assert rows(
        env.admin,
        "SELECT 1 FROM outbox WHERE case_id = :c AND idempotency_key LIKE '%start_date_at_risk%'",
        c=case_id,
    )


# ------------------------------------------------------------------------------ sign-off


async def priya_at_signoff(env: Env) -> tuple[str, Any, uuid.UUID]:
    configure_clients(env.admin)
    runner = make_runner(env)
    case_id = await settle(env, add_upload(env.admin, [TestFile("brp.pdf")], sender=PRIYA))
    await runner.run(TENANT, case_id)
    await decide(
        env,
        runner,
        case_id,
        {
            "kind": "record_rtw_check",
            "check": {
                "method": "online_share_code",
                "checked_at": datetime.now(UTC).isoformat(),
                "result": "permitted",
                "reference": "W7K-3QX-9PL",
                "checked_by": str(env.seed.tom),
            },
        },
        reviewer=env.seed.tom,
    )
    if state_of(env, case_id) == "needs_review":
        await decide(env, runner, case_id, approve_all(packet(env, case_id)), reviewer=env.seed.tom)
    assert state_of(env, case_id) == "client_signoff"
    token = scalar(env.admin, "SELECT id FROM signoff_tokens WHERE case_id = :c", c=case_id)
    return case_id, runner, token


def use_token(env: Env, token_id: uuid.UUID, decision: str) -> Any:
    """What the API does: mark the token used, in one statement, through the sign-off role."""
    hashed = token_hash(sign_token(token_id, SECRET))
    return rows(
        env.admin,
        "SELECT * FROM app.signoff_use(:h, :d)",
        h=hashed,
        d=decision,
    )


async def test_northbank_goes_through_signoff_to_ready(env: Env) -> None:
    case_id, runner, token_id = await priya_at_signoff(env)
    assert len(use_token(env, token_id, "approve")) == 1
    await deliver(env, runner, signoff_envelope(env, case_id, token_id, "approve"))
    assert state_of(env, case_id) == "ready"
    assert "signoff_decided" in events(env, case_id)
    # Northbank's hand-off: the summary email to HR, which waits for approval.
    handoff = rows(
        env.admin,
        "SELECT status FROM approvals WHERE case_id = :c AND email_purpose = 'client_handoff'",
        c=case_id,
    )
    assert len(handoff) == 1
    # Ready schedules the close on the start date (R18-2).
    started = job(env, case_id, "placement_started")
    await fire(env, runner, case_id, started.fire_at + timedelta(minutes=1))
    assert state_of(env, case_id) == "closed"
    assert (
        scalar(env.admin, "SELECT status FROM placements WHERE id = :p", p=env.seed.priya_northbank)
        == "started"
    )


async def test_a_used_token_is_refused_and_a_reject_returns_to_review(env: Env) -> None:
    case_id, runner, token_id = await priya_at_signoff(env)
    assert len(use_token(env, token_id, "reject")) == 1
    assert use_token(env, token_id, "approve") == []  # single use
    await deliver(
        env,
        runner,
        signoff_envelope(env, case_id, token_id, "reject", "The start date moved to January."),
    )
    assert state_of(env, case_id) == "needs_review"
    reasons = packet(env, case_id)
    assert reasons[0]["code"] == "CLIENT_SIGNOFF_REJECTED"
    assert "January" in reasons[0]["text"]
    assert "The start date moved to January" in scalar(
        env.admin,
        "SELECT payload ->> 'summary' FROM case_events WHERE case_id = :c "
        "AND type = 'signoff_decided'",
        c=case_id,
    )


async def test_an_expired_token_is_refused_and_the_case_goes_to_review(env: Env) -> None:
    case_id, runner, token_id = await priya_at_signoff(env)
    expire = "UPDATE signoff_tokens SET expires_at = now() - interval '1 minute' WHERE id = :t"
    execute(env, expire, t=token_id)
    assert use_token(env, token_id, "approve") == []
    timeout = job(env, case_id, "signoff_timeout")
    await fire(env, runner, case_id, max(timeout.fire_at, datetime.now(UTC)) + timedelta(minutes=1))
    assert state_of(env, case_id) == "needs_review"
    assert [r["code"] for r in packet(env, case_id)] == ["SIGNOFF_EXPIRED"]


def test_tokens_are_signed_and_only_their_hash_is_stored() -> None:
    token_id = uuid.uuid4()
    token = sign_token(token_id, SECRET)
    assert verify_token(token, SECRET) == token_id
    assert verify_token(token, "another-secret") is None
    assert verify_token(token[:-1] + ("0" if token[-1] != "0" else "1"), SECRET) is None
    assert verify_token("not-a-token", SECRET) is None
    assert len(token_hash(token)) == 64 and token not in token_hash(token)


# ------------------------------------------------------------------------- retention


class FakeStore:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, str]] = []

    async def delete(self, bucket: str, key: str) -> None:
        self.deleted.append((bucket, key))


async def test_retention_past_northbanks_limit_deletes_files_and_keeps_the_audit(env: Env) -> None:
    configure_clients(env.admin)
    runner = make_runner(env)
    case_id = await settle(env, add_upload(env.admin, [TestFile("brp.pdf")], sender=PRIYA))
    await runner.run(TENANT, case_id)
    document = rows(env.admin, "SELECT id, clean_key FROM documents WHERE case_id = :c", c=case_id)[
        0
    ]
    execute(
        env,
        "INSERT INTO extractions (tenant_id, document_id, case_id, schema_version, data) "
        "VALUES (:t, :d, :c, 1, '{}'::jsonb)",
        t=TENANT,
        d=document.id,
        c=case_id,
    )
    start = scalar(env.admin, "SELECT start_date FROM cases WHERE id = :c", c=case_id)
    store = FakeStore()
    job_ = RetentionJob(env.db, store=store)
    # Before the limit nothing happens.
    early = datetime.combine(start + timedelta(days=29), datetime.min.time(), tzinfo=UTC)
    assert (await job_.run(TENANT, now=early)).deleted == 0
    # A frozen clock past Northbank's 30 days after the start: a dry run first.
    late = datetime.combine(start + timedelta(days=31), datetime.min.time(), tzinfo=UTC)
    dry = await job_.run(TENANT, now=late, client="northbank", dry_run=True)
    assert [c["case_id"] for c in dry.cases] == [case_id] and store.deleted == []

    report = await job_.run(TENANT, now=late, client="northbank")
    assert report.deleted == 1
    assert ("clean", document.clean_key) in store.deleted
    assert scalar(env.admin, "SELECT deleted_at FROM documents WHERE id = :d", d=document.id)
    assert scalar(env.admin, "SELECT count(*) FROM extractions WHERE case_id = :c", c=case_id) == 0
    assert state_of(env, case_id) == "closed"
    audit = rows(
        env.admin,
        "SELECT action, target, details FROM audit_log WHERE action = 'retention.deleted'",
    )
    assert [(a.target, a.details["files"]) for a in audit] == [(f"case:{case_id}", 1)]
    assert "retention_deleted" in events(env, case_id)
    # Twice deletes nothing more.
    assert (await job_.run(TENANT, now=late, client="northbank")).deleted == 0


async def test_the_scheduler_runs_retention_once_a_day(env: Env) -> None:
    calls: list[str] = []

    async def retention(tenant: str, now: datetime) -> None:
        calls.append(f"{tenant}:{now.date()}")

    clock = [datetime(2026, 11, 27, 1, 0, tzinfo=UTC)]
    scheduler = Scheduler(env.db, [TENANT], clock=lambda: clock[0], retention=retention)
    await scheduler.tick()
    assert calls == []  # before the retention hour
    clock[0] = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)
    await scheduler.tick()
    await scheduler.tick()
    clock[0] = datetime(2026, 11, 28, 3, 0, tzinfo=UTC)
    await scheduler.tick()
    assert calls == [f"{TENANT}:2026-11-27", f"{TENANT}:2026-11-28"]
