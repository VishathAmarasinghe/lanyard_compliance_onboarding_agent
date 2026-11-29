"""Sending from the mailbox an admin connected in Settings → Email (SPEC-28, ADR-0045)."""

from __future__ import annotations

import base64
import os
import uuid
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from google.auth.exceptions import RefreshError
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.events import Recipient, SendEmailAction
from lanyard_workflow.actions.adapters.base import ActionContext, AdapterConfigError, CaseContext
from lanyard_workflow.actions.adapters.email import (
    GoogleGmailApi,
    MailboxRefused,
    SendEmailAdapter,
)
from lanyard_workflow.actions.mailbox import (
    SCOPE_GMAIL_SEND,
    ConnectedMailbox,
    MailboxStore,
    MailboxUnavailable,
    SealedTokenError,
    open_sealed,
    seal_context,
    token_key,
)
from lanyard_workflow.actions.settings import ActionSettings
from workflow_testkit import TENANT, rows

if TYPE_CHECKING:
    from conftest import Env  # type only: several test folders have a conftest

# The vector the API's tests seal (apps/api/src/mailbox/crypto.test.ts): one format, two languages.
KEY = base64.b64encode(bytes([7]) * 32).decode()
ROW = uuid.UUID("0197c0de-0000-7000-8000-000000000001")
VECTOR = "v1.AQEBAQEBAQEBAQEBBJWk5MD6r0eckZIMI24-ZeC-QL1b4MuSuqz1gbSbbzEgQvB5tQ"
TOKEN = "rt-SPECIMEN-SYNTHETIC"  # noqa: S105 - a synthetic test value
ADDRESS = "compliance@talentbridge.example.test"
CTX = ActionContext(TENANT, "TB-2026-0141", uuid.uuid4(), "TB-2026-0141:send_email:welcome:v4")


def seal(token: str, key: bytes, tenant: str, connection: uuid.UUID) -> str:
    iv = os.urandom(12)
    body = AESGCM(key).encrypt(iv, token.encode(), seal_context(tenant, connection))
    return "v1." + base64.urlsafe_b64encode(iv + body).decode().rstrip("=")


def case() -> CaseContext:
    return CaseContext(
        case_id="TB-2026-0141",
        client_id="lumio",
        client_name="Lumio",
        settings=None,
        placement_id=None,
        candidate_name="Kasun Perera",
        candidate_email="kasun.perera@example.test",
    )


def welcome() -> SendEmailAction:
    return SendEmailAction(
        purpose=EmailPurpose.WELCOME,
        recipient=Recipient.CANDIDATE,
        to=["kasun.perera@example.test"],
        subject="Welcome",
        body_text="Hello",
    )


class Recording:
    def __init__(self, *, refuse: bool = False) -> None:
        self.sent: list[EmailMessage] = []
        self.refuse = refuse

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        if self.refuse:
            raise MailboxRefused("Google refused the stored sign-in")
        self.sent.append(message)
        return f"id-{len(self.sent)}"


class FakeMailboxes:
    def __init__(self, mailbox: ConnectedMailbox | None = None, *, broken: bool = False) -> None:
        self.mailbox = mailbox
        self.broken = broken
        self.flagged: list[uuid.UUID] = []

    async def sender(self, tenant_id: str) -> ConnectedMailbox | None:
        if self.broken:
            raise MailboxUnavailable("the compliance mailbox needs reconnecting")
        return self.mailbox

    async def needs_reconnect(self, tenant_id: str, connection_id: uuid.UUID) -> None:
        self.flagged.append(connection_id)


CONNECTED = ConnectedMailbox(connection_id=ROW, address=ADDRESS, refresh_token=TOKEN)


def adapter(
    mode: str, mailboxes: FakeMailboxes, *, smtp: Recording | None, gmail: Recording
) -> SendEmailAdapter:
    settings = ActionSettings(ACTIONS_EMAIL_TRANSPORT=mode)  # type: ignore[call-arg]
    return SendEmailAdapter(smtp, settings, mailboxes=mailboxes, gmail_for=lambda _: gmail)


# ------------------------------------------------------------------------------ the seal


def test_the_api_s_seal_opens_here_and_nowhere_else() -> None:
    key = token_key(KEY)
    assert open_sealed(VECTOR, key, "talentbridge", ROW) == TOKEN
    for tenant, row in (("rival", ROW), ("talentbridge", uuid.uuid4())):
        with pytest.raises(SealedTokenError):
            open_sealed(VECTOR, key, tenant, row)
    with pytest.raises(SealedTokenError):
        open_sealed(VECTOR[:-2] + "AA", key, "talentbridge", ROW)
    with pytest.raises(SealedTokenError):
        open_sealed(VECTOR, bytes(32), "talentbridge", ROW)


def test_the_key_must_be_32_bytes_of_base64() -> None:
    assert len(token_key(base64.urlsafe_b64encode(bytes(32)).decode())) == 32
    for bad in (base64.b64encode(bytes(16)).decode(), "not base64!"):
        with pytest.raises(ValueError, match="mailbox token key"):
            token_key(bad)


# ------------------------------------------------------------------------------ who sends


async def test_auto_with_no_mailbox_sends_to_mailpit_from_the_configured_address() -> None:
    smtp, gmail = Recording(), Recording()
    await adapter("auto", FakeMailboxes(), smtp=smtp, gmail=gmail).perform(CTX, welcome(), case())
    assert len(smtp.sent) == 1 and gmail.sent == []
    assert "compliance@example.test" in str(smtp.sent[0]["From"])


async def test_gmail_with_no_mailbox_refuses_and_sends_nothing() -> None:
    gmail = Recording()
    with pytest.raises(AdapterConfigError, match="Settings → Email"):
        await adapter("gmail", FakeMailboxes(), smtp=None, gmail=gmail).perform(
            CTX, welcome(), case()
        )
    assert gmail.sent == []


@pytest.mark.parametrize("mode", ["auto", "gmail"])
async def test_a_connected_mailbox_sends_from_its_own_address(mode: str) -> None:
    smtp, gmail = Recording(), Recording()
    result = await adapter(mode, FakeMailboxes(CONNECTED), smtp=smtp, gmail=gmail).perform(
        CTX, welcome(), case()
    )
    assert smtp.sent == [] and len(gmail.sent) == 1
    assert ADDRESS in str(gmail.sent[0]["From"]) and result.external_id == "id-1"


@pytest.mark.parametrize("mode", ["auto", "gmail"])
async def test_a_mailbox_that_needs_reconnecting_never_falls_back(mode: str) -> None:
    smtp, gmail = Recording(), Recording()
    with pytest.raises(AdapterConfigError, match="reconnecting"):
        await adapter(mode, FakeMailboxes(broken=True), smtp=smtp, gmail=gmail).perform(
            CTX, welcome(), case()
        )
    assert smtp.sent == [] and gmail.sent == []


async def test_a_refused_sign_in_flags_the_mailbox_and_dead_letters() -> None:
    mailboxes = FakeMailboxes(CONNECTED)
    smtp = Recording()
    with pytest.raises(AdapterConfigError, match="reconnects it"):
        await adapter("auto", mailboxes, smtp=smtp, gmail=Recording(refuse=True)).perform(
            CTX, welcome(), case()
        )
    assert mailboxes.flagged == [ROW] and smtp.sent == []


def test_the_gmail_api_turns_invalid_grant_into_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    api = GoogleGmailApi("client.apps.googleusercontent.com", "secret", TOKEN)
    assert api._session.credentials.scopes == [SCOPE_GMAIL_SEND]  # send-only access tokens

    def refuse(*_: Any, **__: Any) -> None:
        raise RefreshError("invalid_grant: Token has been expired or revoked.")  # type: ignore[no-untyped-call]

    monkeypatch.setattr(api._session, "post", refuse)
    with pytest.raises(MailboxRefused):
        api.send("cmF3", None)


# ------------------------------------------------------------------------------ Postgres


@pytest.mark.integration
async def test_the_store_reads_the_connection_and_marks_it(env: Env) -> None:
    key = token_key(KEY)
    store = MailboxStore(env.db, key)
    assert await store.sender(TENANT) is None

    connection = uuid.uuid4()
    rows(
        env.admin,
        "INSERT INTO mailbox_connections (id, tenant_id, email_address, status, scopes, "
        "refresh_token_sealed) VALUES (:id, :t, :a, 'connected', :s, :sealed) RETURNING id",
        id=connection,
        t=TENANT,
        a=ADDRESS,
        s=["openid", SCOPE_GMAIL_SEND],
        sealed=seal(TOKEN, key, TENANT, connection),
    )
    found = await store.sender(TENANT)
    assert found == ConnectedMailbox(connection_id=connection, address=ADDRESS, refresh_token=TOKEN)

    await store.needs_reconnect(TENANT, connection)
    [(status, error)] = rows(env.admin, "SELECT status, last_error FROM mailbox_connections")
    assert status == "needs_reconnect" and "Reconnect" in error
    with pytest.raises(MailboxUnavailable, match="reconnecting"):
        await store.sender(TENANT)
