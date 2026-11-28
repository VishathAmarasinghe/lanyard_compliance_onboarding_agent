"""SPEC-09 acceptance against a real Postgres: matching, the case graph, events, the per-case
lock with one extra pass, stale events, NOTIFY, lanes and the Postgres checkpointer."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import psycopg
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from lanyard_contracts.case import CaseChanged, CaseState
from lanyard_contracts.events import FailureReason, TimerFired, TimerKind, build_envelope
from lanyard_workflow import cases
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import handle_files_ready
from lanyard_workflow.runner import CaseRunner, handle_case_message
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import StaleMessage
from sqlalchemy import text
from workflow_testkit import TENANT, TestFile, Upload, add_placement, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env  # type only: several test folders have a conftest

pytestmark = pytest.mark.integration


async def settle(env: Env, upload: Upload, *, case_id: str | None = None) -> str:
    envelope = upload.envelope(case_id=case_id)
    async with env.db.transaction(TENANT) as conn:
        await handle_files_ready(MessageContext(envelope, conn, 0, "case.files_ready"))
    return str(scalar(env.admin, "SELECT case_id FROM uploads WHERE id = :u", u=upload.upload_id))


def runner(env: Env, nodes: CaseNodes | None = None) -> CaseRunner:
    return CaseRunner(env.db, build_case_graph(nodes or CaseNodes(env.db), InMemorySaver()))


def state_of(env: Env, case_id: str) -> str:
    return str(scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id))


def events(env: Env, case_id: str) -> list[str]:
    return [
        r.type
        for r in rows(
            env.admin, "SELECT type FROM case_events WHERE case_id = :c ORDER BY seq", c=case_id
        )
    ]


# --------------------------------------------------------------------------------- matching


async def test_a_clean_pdf_becomes_a_case_that_reaches_needs_review(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("degree.pdf")]))
    assert case_id.startswith("TB-")
    case = rows(
        env.admin,
        "SELECT placement_id, client_id, triage, state FROM cases WHERE id = :c",
        c=case_id,
    )[0]
    assert (case.placement_id, case.client_id, case.triage, case.state) == (
        env.seed.kasun_lumio,
        "lumio",
        False,
        "received",
    )
    lane = rows(env.admin, "SELECT routing_key, producer FROM outbox WHERE case_id = :c", c=case_id)
    assert [(r.routing_key, r.producer) for r in lane] == [("case.normal", "workflow")]

    await runner(env).run(TENANT, case_id)
    assert state_of(env, case_id) == "needs_review"
    assert events(env, case_id) == [
        "files_received",
        "state_changed",
        "checking_started",
        "checking_finished",
        "state_changed",
        "actions_planned",
    ]
    decision = rows(
        env.admin, "SELECT proposed_route, final_route FROM decisions WHERE case_id = :c", c=case_id
    )
    assert [(d.proposed_route, d.final_route) for d in decision] == [
        ("needs_review", "needs_review")
    ]
    assert scalar(env.admin, "SELECT review_due_at IS NOT NULL FROM cases WHERE id = :c", c=case_id)


async def test_another_email_from_kasun_joins_his_lumio_case(env: Env) -> None:
    first = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    second = await settle(env, add_upload(env.admin, [TestFile("degree.pdf")]))
    assert first == second
    assert scalar(env.admin, "SELECT count(*) FROM cases") == 1


async def test_a_redelivered_message_creates_no_second_case(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("nic.pdf")])
    await settle(env, upload)
    await settle(env, upload)
    assert scalar(env.admin, "SELECT count(*) FROM cases") == 1
    assert scalar(env.admin, "SELECT count(*) FROM documents") == 1
    assert scalar(env.admin, "SELECT count(*) FROM outbox WHERE producer = 'workflow'") == 1


async def test_two_active_placements_give_a_triage_case_listing_both(env: Env) -> None:
    twist = add_placement(env.admin, env.seed.kasun, "northbank", "PL-9")
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    case = rows(
        env.admin,
        "SELECT client_id, placement_id, triage, candidate_id FROM cases WHERE id = :c",
        c=case_id,
    )[0]
    assert (case.client_id, case.placement_id, case.triage, case.candidate_id) == (
        None,
        None,
        True,
        env.seed.kasun,
    )
    payload = scalar(
        env.admin,
        "SELECT payload FROM case_events WHERE case_id = :c AND type = 'triage'",
        c=case_id,
    )
    assert {p["placement_id"] for p in payload["placements"]} == {
        str(env.seed.kasun_lumio),
        str(twist),
    }

    await runner(env).run(TENANT, case_id)
    assert state_of(env, case_id) == "needs_review"
    reasons = scalar(env.admin, "SELECT reasons FROM decisions WHERE case_id = :c", c=case_id)
    assert reasons[0]["code"] == "TRIAGE_PLACEMENT"


async def test_an_unknown_sender_gets_a_triage_case_with_no_placement(env: Env) -> None:
    case_id = await settle(
        env, add_upload(env.admin, [TestFile("x.pdf")], sender="stranger@example.test")
    )
    assert scalar(
        env.admin, "SELECT triage AND placement_id IS NULL FROM cases WHERE id = :c", c=case_id
    )


async def test_a_reply_to_a_drafted_request_joins_that_case(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    with env.admin.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO outbox (tenant_id, producer, message_id, event_type, routing_key,
                                    case_id,
                                    idempotency_key, envelope, status, sent_at, external_id)
                VALUES (:t, 'workflow', :m, 'action.requested', 'action.requested', :c, :k, '{}',
                        'sent', now(), '<request-1@lanyard.example.test>')
                """
            ),
            {"t": TENANT, "m": uuid.uuid4(), "c": case_id, "k": f"{case_id}:send_email:1"},
        )
    reply = add_upload(
        env.admin,
        [TestFile("share-code.pdf")],
        sender="another.address@example.test",
        in_reply_to="<request-1@lanyard.example.test>",
    )
    assert await settle(env, reply) == case_id


async def test_a_case_reference_in_the_subject_joins_that_case(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    other = add_upload(
        env.admin, [TestFile("b.pdf")], sender="someone@example.test", subject=f"Re: {case_id} docs"
    )
    assert await settle(env, other) == case_id


async def test_a_forward_from_a_client_contact_matches_the_original_sender(env: Env) -> None:
    forwarded = add_upload(
        env.admin,
        [TestFile("degree.pdf")],
        sender="hiring@lumio.example.test",
        forwarded_from="kasun.perera@example.test",
    )
    case_id = await settle(env, forwarded)
    assert (
        scalar(env.admin, "SELECT placement_id FROM cases WHERE id = :c", c=case_id)
        == env.seed.kasun_lumio
    )


async def test_a_manual_upload_naming_a_placement_joins_it_only_for_a_permitted_user(
    env: Env,
) -> None:
    mine = add_upload(
        env.admin,
        [TestFile("p.pdf")],
        sender=None,
        placement_id=env.seed.kasun_lumio,
        uploaded_by=env.seed.dilini,
    )
    case_id = await settle(env, mine)
    assert (
        scalar(env.admin, "SELECT placement_id FROM cases WHERE id = :c", c=case_id)
        == env.seed.kasun_lumio
    )
    theirs = add_upload(
        env.admin,
        [TestFile("q.pdf")],
        sender=None,
        placement_id=env.seed.kasun_lumio,
        uploaded_by=env.seed.tom,
    )
    other = await settle(env, theirs)
    assert scalar(env.admin, "SELECT triage FROM cases WHERE id = :c", c=other) is True


async def test_an_urgent_start_routes_to_the_urgent_lane(env: Env) -> None:
    with env.admin.begin() as conn:
        conn.execute(
            text("UPDATE placements SET start_date = :d WHERE id = :p"),
            {"d": date.today() + timedelta(days=2), "p": env.seed.kasun_lumio},
        )
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    assert (
        scalar(env.admin, "SELECT priority || '/' || lane FROM cases WHERE id = :c", c=case_id)
        == "urgent/urgent"
    )
    assert (
        scalar(env.admin, "SELECT routing_key FROM outbox WHERE case_id = :c", c=case_id)
        == "case.urgent"
    )


# ----------------------------------------------------------------------------- files on cases


async def test_every_file_is_recorded_and_a_refused_one_asks_the_candidate(env: Env) -> None:
    upload = add_upload(
        env.admin, [TestFile("degree.pdf"), TestFile("payslip.pdf", FailureReason.ENCRYPTED)]
    )
    case_id = await settle(env, upload)
    files = rows(
        env.admin,
        "SELECT filename, scan_status, scan_failure_reason FROM upload_files "
        "WHERE upload_id = :u ORDER BY filename",
        u=upload.upload_id,
    )
    assert [(f.filename, f.scan_status, f.scan_failure_reason) for f in files] == [
        ("degree.pdf", "passed", None),
        ("payslip.pdf", "failed", "encrypted"),
    ]
    assert scalar(env.admin, "SELECT count(*) FROM documents WHERE case_id = :c", c=case_id) == 1

    await runner(env).run(TENANT, case_id)
    assert state_of(env, case_id) == "waiting_on_candidate"
    # SPEC-15: the request is a drafted email waiting for a person's approval.
    approval = rows(
        env.admin,
        "SELECT action_type, email_purpose, recipient, status, payload FROM approvals "
        "WHERE case_id = :c",
        c=case_id,
    )
    assert [(a.action_type, a.email_purpose, a.recipient, a.status) for a in approval] == [
        ("send_email", "candidate_request", "candidate", "pending")
    ]
    body = approval[0].payload["action"]["body_text"]
    assert "payslip.pdf is password-protected" in body
    assert approval[0].payload["action"]["to"] == ["kasun.perera@example.test"]


async def test_an_email_with_no_attachment_still_reaches_the_candidate(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, []))
    await runner(env).run(TENANT, case_id)
    assert state_of(env, case_id) == "waiting_on_candidate"
    reasons = scalar(env.admin, "SELECT reasons FROM decisions WHERE case_id = :c", c=case_id)
    assert [r["code"] for r in reasons] == ["NO_DOCUMENTS"]


async def test_a_file_sharing_link_asks_for_attachments(env: Env) -> None:
    upload = add_upload(
        env.admin, [TestFile("a.pdf")], links=[{"host": "drive.google.com", "kind": "google_drive"}]
    )
    case_id = await settle(env, upload)
    await runner(env).run(TENANT, case_id)
    assert state_of(env, case_id) == "waiting_on_candidate"


async def test_files_refused_at_intake_are_on_the_case(env: Env) -> None:
    upload = add_upload(
        env.admin,
        [
            TestFile("ok.pdf"),
            TestFile("huge.mov", FailureReason.TOO_LARGE, rejected_at_intake=True),
        ],
    )
    case_id = await settle(env, upload)
    await runner(env).run(TENANT, case_id)
    reasons = scalar(env.admin, "SELECT reasons FROM decisions WHERE case_id = :c", c=case_id)
    assert any("huge.mov is too large" in r["text"] for r in reasons)


# ------------------------------------------------------------------------- locking and passes


async def test_uploads_during_a_run_lead_to_one_extra_pass_and_never_run_in_parallel(
    env: Env,
) -> None:
    first = add_upload(env.admin, [TestFile("nic.pdf")])
    case_id = await settle(env, first)
    entered, release = asyncio.Event(), asyncio.Event()
    active = peak = calls = 0

    async def hook(_case: str) -> None:
        nonlocal active, peak, calls
        calls += 1
        active += 1
        peak = max(peak, active)
        if calls == 1:
            entered.set()
            await release.wait()
        active -= 1

    shared = runner(env, CaseNodes(env.db, during_check=hook))
    holder = asyncio.create_task(shared.run(TENANT, case_id))
    await entered.wait()
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        late = add_upload(env.admin, [TestFile(name)])
        await settle(env, late)
        assert await shared.run(TENANT, case_id) == 0, (
            "the case is locked: this run returns at once"
        )
    release.set()
    await holder

    assert peak == 1, "two runs of one case never overlap"
    passes = rows(
        env.admin,
        "SELECT payload FROM case_events "
        "WHERE case_id = :c AND type = 'checking_started' ORDER BY seq",
        c=case_id,
    )
    assert [len(p.payload["upload_ids"]) for p in passes] == [1, 3], "one extra pass, not three"
    assert state_of(env, case_id) == "needs_review"


async def test_a_stale_event_is_dropped(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    await runner(env).run(TENANT, case_id)
    version = scalar(env.admin, "SELECT version FROM cases WHERE id = :c", c=case_id)
    old = build_envelope(
        TimerFired(job_id=uuid.uuid4(), kind=TimerKind.REMINDER, fire_at=datetime.now(UTC)),
        tenant_id=TENANT,
        idempotency_key="timer:1",
        case_id=case_id,
        expected_case_version=version - 1,
    )
    async with env.db.transaction(TENANT) as conn:
        with pytest.raises(StaleMessage):
            await handle_case_message(runner(env), MessageContext(old, conn, 0, "case.normal"))


async def test_a_state_change_sends_a_notify(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    async with await psycopg.AsyncConnection.connect(
        env.workflow_conninfo(), autocommit=True
    ) as listener:
        await listener.execute("LISTEN lanyard_case_changed")
        async with env.db.transaction(TENANT) as conn:
            await cases.transition(conn, case_id, CaseState.CHECKING, summary="test")
        received = []
        async for message in listener.notifies(timeout=5, stop_after=1):
            received.append(CaseChanged.model_validate_json(message.payload))
    assert received[0].case_id == case_id
    assert received[0].state is CaseState.CHECKING
    assert received[0].client_id == "lumio"


async def test_the_postgres_checkpointer_keeps_the_thread_across_processes(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    pool = AsyncConnectionPool(
        env.workflow_conninfo(),
        max_size=4,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=False,
    )
    async with pool:
        first = CaseRunner(env.db, build_case_graph(CaseNodes(env.db), AsyncPostgresSaver(pool)))  # type: ignore[arg-type]
        await first.run(TENANT, case_id)
        assert state_of(env, case_id) == "needs_review"
        threads = rows(env.admin, "SELECT DISTINCT thread_id FROM checkpoints")
        assert [t.thread_id for t in threads] == [case_id]

        # A new process: a fresh graph over the same checkpoints resumes the waiting thread.
        await settle(env, add_upload(env.admin, [TestFile("later.pdf")]))
        second = CaseRunner(env.db, build_case_graph(CaseNodes(env.db), AsyncPostgresSaver(pool)))  # type: ignore[arg-type]
        assert await second.run(TENANT, case_id) == 1
    passes = rows(
        env.admin,
        "SELECT count(*) AS n FROM case_events WHERE case_id = :c AND type = 'checking_started'",
        c=case_id,
    )
    assert passes[0].n == 2
