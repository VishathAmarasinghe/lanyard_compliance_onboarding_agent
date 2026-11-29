"""`send_email` (R15-4, R15-8; ADR-0031, ADR-0045): Mailpit (SMTP) locally, and the mailbox an
admin connected in Settings → Email (SPEC-28) when one is.

Who sends (`ACTIONS_EMAIL_TRANSPORT`): `smtp` always Mailpit; `gmail` always the connected
mailbox (none connected: refused); `auto` the connected mailbox when there is one, Mailpit when
there is none. A connected mailbox that needs reconnecting or may not send is refused in both
`gmail` and `auto`, so mail meant for a real inbox never goes somewhere else.

Safety first: every recipient must be an address already on the case (the candidate's email
for candidate mail, the client's HR contacts for client mail). Anything else is refused before
a connection is opened. Each email carries a Message-ID made from the action's idempotency key,
and `In-Reply-To`/`References` from the case's last message (and the Gmail `threadId`), so the
candidate's reply lands on the same thread and SPEC-09 matches it to the case. The runner
stores the Message-ID on the outbox row, which is where thread matching looks.

Neither transport can tell afterwards whether a timed-out send went out (the runner's Gmail
access tokens carry the `gmail.send` scope only), so a send whose outcome is unknown is never
retried: it is dead-lettered for a person.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import smtplib
import socket
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from typing import Any, Protocol

from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import Recipient, SendEmailAction

from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    AdapterResult,
    CaseContext,
    NotPerformed,
    RecipientNotAllowed,
)
from lanyard_workflow.actions.mailbox import ConnectedMailbox, Mailboxes, MailboxUnavailable
from lanyard_workflow.actions.settings import ActionSettings, SecretNotFound, resolve_secret

log = logging.getLogger(__name__)

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret


class MailboxRefused(Exception):  # noqa: N818 - reads as a state
    """Google refused the mailbox's stored sign-in before anything was sent (`invalid_grant`)."""


def allowed_recipients(action: SendEmailAction, case: CaseContext) -> frozenset[str]:
    if action.recipient is Recipient.CANDIDATE:
        return frozenset({case.candidate_email.lower()}) if case.candidate_email else frozenset()
    return frozenset(a.lower() for a in case.hr_contacts)


def check_recipients(action: SendEmailAction, case: CaseContext) -> None:
    """Raise `RecipientNotAllowed` unless every address is one already on the case."""
    allowed = allowed_recipients(action, case)
    for address in [*action.to, *action.cc]:
        if address.lower() not in allowed:
            raise RecipientNotAllowed(
                f"{action.recipient.value} email to an address that is not on the case"
            )


def message_id_for(key: str, domain: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return f"<lanyard.{digest}@{domain}>"


def build_message(
    action: SendEmailAction,
    case: CaseContext,
    ctx: ActionContext,
    settings: ActionSettings,
    from_address: str | None = None,
) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((settings.from_name, from_address or settings.mailbox))
    message["To"] = ", ".join(action.to)
    if action.cc:
        message["Cc"] = ", ".join(action.cc)
    message["Subject"] = action.subject
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = message_id_for(ctx.idempotency_key, settings.message_id_domain)
    in_reply_to = action.in_reply_to or case.last_message_id
    references = list(
        dict.fromkeys(
            [*case.references, *action.references, *([in_reply_to] if in_reply_to else [])]
        )
    )
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
    if references:
        message["References"] = " ".join(references)
    message["X-Lanyard-Case"] = ctx.case_id
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(action.body_text)
    return message


class EmailTransport(Protocol):
    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        """Send; return the provider's ID for the message."""
        ...


class SmtpTransport:
    """Plain SMTP (Mailpit on the local stack; no auth, no TLS on the internal network)."""

    def __init__(self, host: str, port: int, *, timeout_s: float = 20.0) -> None:
        self.host, self.port, self.timeout_s = host, port, timeout_s

    def _send(self, message: EmailMessage) -> str:
        try:
            client = smtplib.SMTP(self.host, self.port, timeout=self.timeout_s)
        except (ConnectionRefusedError, socket.gaierror, TimeoutError, OSError) as error:
            raise NotPerformed(f"SMTP server unreachable ({type(error).__name__})") from error
        with client:
            client.send_message(message)
        return str(message["Message-ID"])

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        return await asyncio.to_thread(self._send, message)


class GmailApi(Protocol):
    def send(self, raw: str, thread_id: str | None) -> dict[str, Any]: ...


class GoogleGmailApi:
    """`users.messages.send` for the connected mailbox. Its access tokens are refreshed for the
    `gmail.send` scope only, though the stored grant can also read (ADR-0045)."""

    def __init__(
        self, client_id: str, client_secret: str, refresh_token: str, *, timeout_s: float = 30.0
    ) -> None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=GOOGLE_TOKEN_URI,
            client_id=client_id,
            client_secret=client_secret,
            scopes=[GMAIL_SEND_SCOPE],
        )
        self._session = AuthorizedSession(creds)
        self._timeout = timeout_s

    def send(self, raw: str, thread_id: str | None) -> dict[str, Any]:
        import requests
        from google.auth.exceptions import RefreshError

        body: dict[str, Any] = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        try:
            response = self._session.post(GMAIL_SEND_URL, json=body, timeout=self._timeout)
        except RefreshError as error:
            # Raised while refreshing the access token, before the message is posted.
            if "invalid_grant" in str(error):
                raise MailboxRefused("Google refused the stored sign-in") from None
            raise NotPerformed(f"Google token refresh failed ({type(error).__name__})") from None
        except requests.ConnectionError as error:
            raise NotPerformed(f"Gmail unreachable ({type(error).__name__})") from error
        if response.status_code in (400, 401, 403):
            raise AdapterConfigError(f"Gmail refused the message ({response.status_code})")
        response.raise_for_status()
        return dict(response.json())


class GmailTransport:
    def __init__(self, api: GmailApi) -> None:
        self.api = api

    async def send(self, message: EmailMessage, thread_id: str | None) -> str:
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        result = await asyncio.to_thread(self.api.send, raw, thread_id)
        gmail_id = result.get("id")
        if not isinstance(gmail_id, str):
            raise RuntimeError("Gmail did not return a message ID")
        return gmail_id


class SendEmailAdapter:
    action_type = ActionType.SEND_EMAIL

    def __init__(
        self,
        transport: EmailTransport | None,
        settings: ActionSettings,
        *,
        mailboxes: Mailboxes | None = None,
        gmail_for: Callable[[ConnectedMailbox], EmailTransport] | None = None,
    ) -> None:
        """`transport` sends from `settings.mailbox` (Mailpit, or a test fake). With
        `mailboxes`, each send first looks for the connected mailbox (SPEC-28)."""
        self.transport = transport
        self.settings = settings
        self.mailboxes = mailboxes
        self.gmail_for = gmail_for

    async def _sender(
        self, tenant_id: str
    ) -> tuple[EmailTransport, str | None, ConnectedMailbox | None]:
        """The transport, the From address, and the connected mailbox when it is one."""
        if self.mailboxes is not None:
            try:
                connected = await self.mailboxes.sender(tenant_id)
            except MailboxUnavailable as error:
                raise AdapterConfigError(str(error)) from None
            if connected is not None:
                if self.gmail_for is None:
                    raise AdapterConfigError("sign-in with Google is not set up for sending")
                return self.gmail_for(connected), connected.address, connected
        if self.transport is None:
            raise AdapterConfigError(
                "no compliance mailbox is connected; an admin connects one in Settings → Email"
            )
        return self.transport, None, None

    def _with_link(self, action: SendEmailAction, case: CaseContext) -> SendEmailAction:
        """Put the sign-off link in at send time; the raw token is never stored (SPEC-18)."""
        from lanyard_workflow.review.tokens import LINK_PLACEHOLDER, SignoffSettings, signoff_link

        if LINK_PLACEHOLDER not in action.body_text:
            return action
        if action.purpose is not EmailPurpose.SIGNOFF_REQUEST or case.signoff_token_id is None:
            raise AdapterConfigError("a sign-off link with no open sign-off token on the case")
        settings = SignoffSettings()
        try:
            secret = resolve_secret(settings.secret_ref, self.settings.secrets_dir)
        except SecretNotFound as error:
            raise AdapterConfigError(str(error)) from None
        link = signoff_link(case.signoff_token_id, secret=secret, base_url=settings.base_url)
        return action.model_copy(
            update={"body_text": action.body_text.replace(LINK_PLACEHOLDER, link)}
        )

    async def perform(
        self, ctx: ActionContext, action: SendEmailAction, case: CaseContext
    ) -> AdapterResult:
        check_recipients(action, case)
        action = self._with_link(action, case)
        transport, from_address, connected = await self._sender(ctx.tenant_id)
        message = build_message(action, case, ctx, self.settings, from_address)
        thread = action.provider_thread_id or case.provider_thread_id
        try:
            provider_id = await transport.send(message, thread)
        except MailboxRefused:
            if connected is not None and self.mailboxes is not None:
                await self.mailboxes.needs_reconnect(ctx.tenant_id, connected.connection_id)
            raise AdapterConfigError(
                "Google refused the compliance mailbox's sign-in; an admin reconnects it in "
                "Settings → Email"
            ) from None
        log.info(
            "email sent",
            extra={
                "case_id": ctx.case_id,
                "purpose": action.purpose.value,
                "recipient": action.recipient.value,
            },
        )
        return AdapterResult(
            external_id=provider_id,
            message_id=str(message["Message-ID"]),
            details={"purpose": action.purpose.value, "recipient": action.recipient.value},
        )

    async def reconcile(
        self, ctx: ActionContext, action: SendEmailAction, case: CaseContext
    ) -> AdapterResult | None:
        return None  # neither SMTP nor a gmail.send credential can look a sent message up


def email_adapter(settings: ActionSettings, mailboxes: Mailboxes | None) -> SendEmailAdapter:
    """The adapter for `ACTIONS_EMAIL_TRANSPORT` (see the module docstring)."""
    smtp = SmtpTransport(settings.smtp_host, settings.smtp_port, timeout_s=settings.smtp_timeout_s)
    if settings.email_transport == "smtp":
        return SendEmailAdapter(smtp, settings)
    if mailboxes is None:
        raise AdapterConfigError("sending from the connected mailbox needs MAILBOX_TOKEN_KEY")
    if not settings.google_oauth_client_id:
        raise AdapterConfigError("sending from the connected mailbox needs GOOGLE_OAUTH_CLIENT_ID")
    try:
        client_secret = resolve_secret(settings.google_oauth_client_secret, settings.secrets_dir)
    except SecretNotFound as error:
        raise AdapterConfigError(str(error)) from None
    client_id = settings.google_oauth_client_id

    def gmail_for(connected: ConnectedMailbox) -> EmailTransport:
        return GmailTransport(GoogleGmailApi(client_id, client_secret, connected.refresh_token))

    return SendEmailAdapter(
        smtp if settings.email_transport == "auto" else None,
        settings,
        mailboxes=mailboxes,
        gmail_for=gmail_for,
    )
