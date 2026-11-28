"""The action runner against a real Postgres: exactly once (SPEC-15 acceptance), the record
(R15-2), and Gmail threading back to the case (R15-8)."""

from __future__ import annotations

import uuid
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any

import pytest
from agent_harness_kit import kit
from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import (
    ActionRequested,
    ActionRequestedEnvelope,
    Recipient,
    SaveRecordAction,
    SendEmailAction,
    build_envelope,
)
from lanyard_workflow.actions.adapters.base import OutcomeUnknown
from lanyard_workflow.actions.adapters.email import GmailTransport, SendEmailAdapter
from lanyard_workflow.actions.adapters.record import SaveRecordAdapter
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.actions.settings import ActionSettings
from lanyard_workflow.intake import handle_files_ready
from pipeline_kit import configure_clients
from py_common.messaging.consumer import MessageContext
from py_common.outbox import write_outbox
from workflow_testkit import TENANT, TestFile, Upload, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env  # type only: several test folders have a conftest

pytestmark = pytest.mark.integration


async def settle(env: Env, upload: Upload) -> str:
    async with env.db.transaction(TENANT) as conn:
        await handle_files_ready(MessageContext(upload.envelope(), conn, 0, "case.files_ready"))
    return str(scalar(env.admin, "SELECT case_id FROM uploads WHERE id = :u", u=upload.upload_id))


class Transport:
    def __init__(self, *, explode: bool = False) -> None:
        self.sent: list[EmailMessage] = []
        self.explode = explode

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        self.sent.append(message)
        if self.explode:
            raise RuntimeError("connection reset after DATA")  # it may have gone out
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


async def deliver(env: Env, runner: ActionRunner, envelope: Any) -> None:
    async with env.db.transaction(TENANT) as conn:
        await runner.handle(MessageContext(envelope, conn, 0, "action.requested"))


async def test_a_duplicated_action_message_sends_one_email(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("a.pdf")]))
    transport = Transport()
    runner = ActionRunner(
        env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(transport, ActionSettings())}
    )
    key = f"{case_id}:send_email:welcome:v3"
    first = welcome(case_id, key)
    async with env.db.transaction(TENANT) as conn:
        await write_outbox(conn, first)
    await deliver(env, runner, first)
    # The same action again under a new message ID (a re-written row, a relay replay...).
    await deliver(env, runner, first.model_copy(update={"message_id": uuid.uuid4()}))
    assert len(transport.sent) == 1
    run = rows(
        env.admin,
        "SELECT status, attempts, message_id FROM action_runs WHERE idempotency_key = :k",
        k=key,
    )
    assert [(r.status, r.attempts) for r in run] == [("succeeded", 1)]
    outbox_id = scalar(
        env.admin, "SELECT external_id FROM outbox WHERE idempotency_key = :k", k=key
    )
    assert outbox_id == run[0].message_id == transport.sent[0]["Message-ID"]
    events = [
        r.type
        for r in rows(env.admin, "SELECT type FROM case_events WHERE case_id = :c", c=case_id)
    ]
    assert events.count("action_completed") == 1


async def test_an_unknown_outcome_is_dead_lettered_and_never_sent_twice(env: Env) -> None:
    case_id = await settle(env, add_upload(env.admin, [TestFile("a.pdf")]))
    exploding = Transport(explode=True)
    key = f"{case_id}:send_email:welcome:v3"
    runner = ActionRunner(
        env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(exploding, ActionSettings())}
    )
    with pytest.raises(RuntimeError):
        await deliver(env, runner, welcome(case_id, key))
    assert (
        scalar(env.admin, "SELECT status FROM action_runs WHERE idempotency_key = :k", k=key)
        == "running"
    )
    calm = Transport()
    retry = ActionRunner(env.db, {ActionType.SEND_EMAIL: SendEmailAdapter(calm, ActionSettings())})
    with pytest.raises(OutcomeUnknown):
        await deliver(env, retry, welcome(case_id, key))
    assert calm.sent == []
    assert (
        scalar(env.admin, "SELECT status FROM action_runs WHERE idempotency_key = :k", k=key)
        == "unknown"
    )


async def test_save_record_writes_the_case_record_to_the_placement(env: Env) -> None:
    configure_clients(env.admin)
    case_id = await settle(env, add_upload(env.admin, [TestFile("a.pdf")]))
    placement = scalar(env.admin, "SELECT placement_id FROM cases WHERE id = :c", c=case_id)
    envelope = build_envelope(
        ActionRequested(action_id=uuid.uuid4(), action=SaveRecordAction(placement_id=placement)),
        tenant_id=TENANT,
        idempotency_key=f"{case_id}:save_record:record:v1",
        case_id=case_id,
    )
    runner = ActionRunner(env.db, {ActionType.SAVE_RECORD: SaveRecordAdapter(env.db)})
    await deliver(env, runner, envelope)
    record = scalar(env.admin, "SELECT record FROM placements WHERE id = :p", p=placement)
    assert record["case_id"] == case_id and record["client"] == "lumio"
    assert record["candidate"]["email"]["value"] == "kasun.perera@example.test"


async def test_a_reply_to_a_gmail_request_matches_the_same_case(env: Env) -> None:
    upload = add_upload(env.admin, [TestFile("a.pdf")], thread_id="gmail-thread-9")
    case_id = await settle(env, upload)

    class FakeGmail:
        def send(self, raw: str, thread_id: str | None) -> dict[str, Any]:
            assert thread_id == "gmail-thread-9"
            return {"id": "gmail-abc", "threadId": thread_id}

    key = f"{case_id}:send_email:candidate_request:v3"
    envelope = welcome(case_id, key)
    async with env.db.transaction(TENANT) as conn:
        await write_outbox(conn, envelope)
    runner = ActionRunner(
        env.db,
        {ActionType.SEND_EMAIL: SendEmailAdapter(GmailTransport(FakeGmail()), ActionSettings())},
    )
    await deliver(env, runner, envelope)
    sent = rows(
        env.admin,
        "SELECT external_id, message_id FROM action_runs WHERE idempotency_key = :k",
        k=key,
    )[0]
    assert sent.external_id == "gmail-abc" and sent.message_id.startswith("<lanyard.")
    # The candidate replies to our email, from a different address and with a new subject.
    reply = add_upload(
        env.admin,
        [TestFile("share-code.pdf")],
        sender="priya.other@example.test",
        subject="Re: documents",
        in_reply_to=sent.message_id,
    )
    assert await settle(env, reply) == case_id


async def test_the_runner_refuses_other_messages_and_unknown_actions(env: Env) -> None:
    from py_common.messaging.errors import PermanentError

    case_id = await settle(env, add_upload(env.admin, [TestFile("a.pdf")]))
    runner = ActionRunner(env.db, {})
    with pytest.raises(PermanentError, match="no adapter"):
        await deliver(env, runner, welcome(case_id, f"{case_id}:send_email:x:v1"))
    _ = kit  # the fixture kit is imported for the shared settings
