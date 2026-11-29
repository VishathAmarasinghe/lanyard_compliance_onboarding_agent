"""SPEC-29 against a real Postgres: the workflow carries the activity card the API opened through
the scan, the match, the agent pass and the gate to where the case rests; resumed runs, timers
and outbound actions get their own cards; steps appear only for committed work; live tool steps
show while the run goes on; and the sweep keeps the board to its window."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from lanyard_contracts.activity import ActivityStage, ActivityStatus, ActivityStepStatus
from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import (
    ActionRequested,
    ActionRequestedEnvelope,
    FailureReason,
    Recipient,
    SendEmailAction,
    build_envelope,
)
from lanyard_workflow import activity
from lanyard_workflow.actions.adapters.base import OutcomeUnknown
from lanyard_workflow.actions.adapters.email import SendEmailAdapter
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.actions.settings import ActionSettings
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import handle_files_ready
from lanyard_workflow.runner import CaseRunner
from py_common.messaging.consumer import MessageContext
from sqlalchemy import text
from workflow_testkit import TENANT, TestFile, Upload, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env  # type only: several test folders have a conftest

pytestmark = pytest.mark.integration


def api_card(env: Env, upload: Upload, *, files: int = 1) -> str:
    """The card the API opens with the email (SPEC-29): received, scan running."""
    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        card = conn.execute(
            text(
                "INSERT INTO activity (tenant_id, kind, title, file_count, inbound_email_id, "
                "upload_id) VALUES (:t, 'email', 'My documents', :n, :e, :u) RETURNING id"
            ),
            {"t": TENANT, "n": files, "e": upload.email_id, "u": upload.upload_id},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO activity_steps (tenant_id, activity_id, stage, status, label, "
                "finished_at) VALUES (:t, :a, 'received', 'done', 'Email received', now())"
            ),
            {"t": TENANT, "a": card},
        )
        conn.execute(
            text(
                "INSERT INTO activity_steps (tenant_id, activity_id, stage, status, label, "
                "started_at) VALUES (:t, :a, 'scanned', 'running', 'Virus scan', "
                "clock_timestamp() + interval '1 millisecond')"
            ),
            {"t": TENANT, "a": card},
        )
    return str(card)


async def settle(env: Env, upload: Upload) -> str:
    async with env.db.transaction(TENANT) as conn:
        await handle_files_ready(MessageContext(upload.envelope(), conn, 0, "case.files_ready"))
    return str(scalar(env.admin, "SELECT case_id FROM uploads WHERE id = :u", u=upload.upload_id))


def runner(env: Env) -> CaseRunner:
    return CaseRunner(env.db, build_case_graph(CaseNodes(env.db), InMemorySaver()))


def card(env: Env, card_id: str) -> Any:
    return rows(env.admin, "SELECT * FROM activity WHERE id = :id", id=card_id)[0]


def steps(env: Env, card_id: str) -> list[tuple[str, str]]:
    return [
        (r.stage, r.status)
        for r in rows(
            env.admin,
            "SELECT stage, status FROM activity_steps WHERE activity_id = :a "
            "ORDER BY started_at, id",
            a=card_id,
        )
    ]


async def test_an_email_card_goes_from_the_scan_to_where_the_case_rests(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("degree.pdf")])
    card_id = api_card(env, upload)
    case_id = await settle(env, upload)

    linked = card(env, card_id)
    assert (linked.case_id, linked.client_id, linked.status) == (case_id, "lumio", "running")
    assert steps(env, card_id) == [
        ("received", "done"),
        ("scanned", "done"),
        ("matched", "done"),
    ]
    matched = scalar(
        env.admin,
        "SELECT detail FROM activity_steps WHERE activity_id = :a AND stage = 'matched'",
        a=card_id,
    )
    assert matched.startswith(case_id) and "by the sender's address" in matched

    await runner(env).run(TENANT, case_id)
    done = card(env, card_id)
    assert done.status == "done"
    assert done.outcome == "Needs review: waiting for a person"
    assert done.finished_at is not None
    assert steps(env, card_id) == [
        ("received", "done"),
        ("scanned", "done"),
        ("matched", "done"),
        ("agent", "done"),
        ("decided", "done"),
        ("actions", "done"),
        ("finished", "done"),
    ]


async def test_an_unknown_sender_is_a_warning_and_refused_files_are_counted(env: Env) -> None:
    upload = add_upload(
        env.admin,
        [
            TestFile("a.pdf"),
            TestFile("b.exe", rejected_at_intake=True, reason=FailureReason.UNSUPPORTED),
        ],
        sender="stranger@example.test",
    )
    card_id = api_card(env, upload, files=2)
    case_id = await settle(env, upload)
    detail = rows(
        env.admin,
        "SELECT stage, status, detail FROM activity_steps WHERE activity_id = :a "
        "AND stage IN ('scanned', 'matched') ORDER BY started_at",
        a=card_id,
    )
    assert [(r.stage, r.status) for r in detail] == [
        ("scanned", "warning"),
        ("matched", "warning"),
    ]
    assert detail[0].detail == "1 file passed, 1 refused"
    assert detail[1].detail == "No placement matches; a person must choose"
    assert card(env, card_id).client_id is None  # triage: every staff member sees it
    await runner(env).run(TENANT, case_id)
    assert card(env, card_id).status == "done"


async def test_a_step_appears_only_if_its_work_commits(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    card_id = api_card(env, upload)
    case_id = await settle(env, upload)
    before = steps(env, card_id)
    with pytest.raises(RuntimeError):
        async with env.db.transaction(TENANT) as conn:
            await activity.case_step(conn, case_id, ActivityStage.DECIDED, "Policy gate decided")
            raise RuntimeError("the gate failed")
    assert steps(env, card_id) == before


async def test_tool_steps_show_while_the_run_goes_on(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    card_id = api_card(env, upload)
    case_id = await settle(env, upload)
    live = activity.LiveSteps(env.db, TENANT, case_id)
    reading = await live.started("read_document")
    assert steps(env, card_id)[-1] == ("tool", "running")
    label = scalar(
        env.admin,
        "SELECT label FROM activity_steps WHERE activity_id = :a AND stage = 'tool'",
        a=card_id,
    )
    assert label == "Reading a document"
    await live.finished(reading, ok=True, detail=None)
    failing = await live.started("some_mcp_tool")
    await live.finished(failing, ok=False, detail="The tool reported a problem")
    assert steps(env, card_id)[-2:] == [("tool", "done"), ("tool", "warning")]
    assert card(env, card_id).status == "running"


async def test_a_resumed_run_gets_its_own_card(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    api_card(env, upload)
    case_id = await settle(env, upload)
    case_runner = runner(env)
    await case_runner.run(TENANT, case_id)
    assert await case_runner.deliver(TENANT, case_id, {"kind": "withdraw"})
    resumed = rows(
        env.admin,
        "SELECT kind, title, status, outcome FROM activity WHERE case_id = :c AND kind = 'recheck'",
        c=case_id,
    )
    assert [(r.kind, r.title, r.status, r.outcome) for r in resumed] == [
        ("recheck", "Withdrawn", "done", "Case closed")
    ]


async def test_a_fired_timer_gets_a_timer_card(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    api_card(env, upload)
    case_id = await settle(env, upload)
    case_runner = runner(env)
    await case_runner.run(TENANT, case_id)  # Needs review: a review time limit is scheduled
    job = scalar(
        env.admin,
        "SELECT id FROM scheduled_jobs WHERE case_id = :c AND kind = 'review_timeout'",
        c=case_id,
    )
    assert job is not None
    assert await case_runner.deliver(TENANT, case_id, {"kind": "timer", "job_id": str(job)})
    timers = rows(
        env.admin,
        "SELECT title, status FROM activity WHERE case_id = :c AND kind = 'timer'",
        c=case_id,
    )
    assert [(r.title, r.status) for r in timers] == [("Review time limit", "done")]


class Transport:
    def __init__(self, *, explode: bool = False) -> None:
        self.sent: list[EmailMessage] = []
        self.explode = explode

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        self.sent.append(message)
        if self.explode:
            raise RuntimeError("connection reset after DATA")
        return f"smtp-{len(self.sent)}"


def welcome(case_id: str, key: str) -> ActionRequestedEnvelope:
    action = SendEmailAction(
        purpose=EmailPurpose.WELCOME,
        recipient=Recipient.CANDIDATE,
        to=["kasun.perera@example.test"],
        subject="Welcome",
        body_text="Hello Kasun",
    )
    envelope = build_envelope(
        ActionRequested(action_id=uuid.uuid5(uuid.NAMESPACE_URL, key), action=action),
        tenant_id=TENANT,
        idempotency_key=key,
        case_id=case_id,
    )
    assert isinstance(envelope, ActionRequestedEnvelope)
    return envelope


async def test_an_outbound_action_has_one_card_that_ends_sent_or_failed(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("a.pdf")]))
    key = f"{case_id}:send_email:welcome:v1"
    sender = ActionRunner(
        env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(Transport(), ActionSettings())}
    )
    async with env.db.transaction(TENANT) as conn:
        await sender.handle(MessageContext(welcome(case_id, key), conn, 0, "action.requested"))
    sent = rows(env.admin, "SELECT * FROM activity WHERE idempotency_key = :k", k=key)
    assert [(r.kind, r.status, r.outcome, r.client_id) for r in sent] == [
        ("send", "done", "Sent", "lumio")
    ]
    assert steps(env, str(sent[0].id)) == [("sending", "done")]

    broken = f"{case_id}:send_email:welcome:v2"
    exploding = ActionRunner(
        env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(Transport(explode=True), ActionSettings())}
    )
    with pytest.raises(RuntimeError):
        async with env.db.transaction(TENANT) as conn:
            await exploding.handle(
                MessageContext(welcome(case_id, broken), conn, 0, "action.requested")
            )
    retrying = rows(env.admin, "SELECT * FROM activity WHERE idempotency_key = :k", k=broken)[0]
    assert (retrying.status, retrying.outcome) == ("running", None)
    calm = ActionRunner(
        env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(Transport(), ActionSettings())}
    )
    with pytest.raises(OutcomeUnknown):
        async with env.db.transaction(TENANT) as conn:
            await calm.handle(MessageContext(welcome(case_id, broken), conn, 1, "action.requested"))
    failed = rows(env.admin, "SELECT * FROM activity WHERE idempotency_key = :k", k=broken)[0]
    assert failed.status == "failed"
    assert "a person must look" in failed.outcome


async def test_the_sweep_keeps_the_board_to_its_window(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    card_id = api_card(env, upload)
    case_id = await settle(env, upload)
    await runner(env).run(TENANT, case_id)
    history = scalar(env.admin, "SELECT count(*) FROM case_events WHERE case_id = :c", c=case_id)
    stuck = api_card(env, add_upload(env.admin, [TestFile("b.pdf")]))
    with env.admin.begin() as conn:
        conn.execute(
            text("UPDATE activity SET started_at = now() - interval '25 hours' WHERE id = :id"),
            {"id": stuck},
        )

    now = datetime.now(UTC)
    async with env.db.transaction(TENANT) as conn:
        assert await activity.purge(conn, now=now, retention_hours=3) == (1, 0)
    assert card(env, stuck).status == "stalled"
    async with env.db.transaction(TENANT) as conn:
        closed, deleted = await activity.purge(
            conn, now=now + timedelta(hours=4), retention_hours=3
        )
    assert (closed, deleted) == (0, 2)
    assert scalar(env.admin, "SELECT count(*) FROM activity WHERE id = :id", id=card_id) == 0
    assert (
        scalar(env.admin, "SELECT count(*) FROM case_events WHERE case_id = :c", c=case_id)
        == history
    )


async def test_finishing_a_card_ends_its_running_steps(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")])
    card_id = api_card(env, upload)
    async with env.db.transaction(TENANT) as conn:
        await activity.add_step(
            conn,
            uuid.UUID(card_id),
            ActivityStage.AGENT,
            "Agent checking",
            status=ActivityStepStatus.RUNNING,
        )
        await activity.finish(conn, uuid.UUID(card_id), ActivityStatus.FAILED, "Broken")
    assert all(status != "running" for _, status in steps(env, card_id))
    assert steps(env, card_id)[-1] == ("agent", "failed")
