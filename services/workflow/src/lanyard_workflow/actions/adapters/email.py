"""`send_email` (R15-4, R15-8; ADR-0031): Mailpit (SMTP) locally, the Gmail API on the VM.

Safety first: every recipient must be an address already on the case (the candidate's email
for candidate mail, the client's HR contacts for client mail). Anything else is refused before
a connection is opened. Each email carries a Message-ID made from the action's idempotency key,
and `In-Reply-To`/`References` from the case's last message (and the Gmail `threadId`), so the
candidate's reply lands on the same thread and SPEC-09 matches it to the case. The runner
stores the Message-ID on the outbox row, which is where thread matching looks.

Neither transport can tell afterwards whether a timed-out send went out (the Gmail credential
has the `gmail.send` scope only), so a send whose outcome is unknown is never retried: it is
dead-lettered for a person.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import smtplib
import socket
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
from lanyard_workflow.actions.settings import ActionSettings, SecretNotFound, resolve_secret

log = logging.getLogger(__name__)

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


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
    action: SendEmailAction, case: CaseContext, ctx: ActionContext, settings: ActionSettings
) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((settings.from_name, settings.mailbox))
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
    """`users.messages.send` with a `gmail.send`-only credential (authorised-user OAuth or a
    service account with domain-wide delegation to the compliance mailbox)."""

    def __init__(self, credentials_json: str, mailbox: str, *, timeout_s: float = 30.0) -> None:
        from google.auth.transport.requests import AuthorizedSession

        info = json.loads(credentials_json)
        if info.get("type") == "service_account":
            from google.oauth2 import service_account

            creds: Any = service_account.Credentials.from_service_account_info(
                info, scopes=[GMAIL_SEND_SCOPE], subject=mailbox
            )
        else:
            from google.oauth2.credentials import Credentials

            creds = Credentials.from_authorized_user_info(info, scopes=[GMAIL_SEND_SCOPE])
        self._session = AuthorizedSession(creds)
        self._timeout = timeout_s

    def send(self, raw: str, thread_id: str | None) -> dict[str, Any]:
        import requests

        body: dict[str, Any] = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        try:
            response = self._session.post(GMAIL_SEND_URL, json=body, timeout=self._timeout)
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

    def __init__(self, transport: EmailTransport, settings: ActionSettings) -> None:
        self.transport = transport
        self.settings = settings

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
        message = build_message(action, case, ctx, self.settings)
        thread = action.provider_thread_id or case.provider_thread_id
        provider_id = await self.transport.send(message, thread)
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


def email_transport(settings: ActionSettings) -> EmailTransport:
    if settings.email_transport == "smtp":
        return SmtpTransport(
            settings.smtp_host, settings.smtp_port, timeout_s=settings.smtp_timeout_s
        )
    try:
        credentials = resolve_secret(settings.gmail_credentials, settings.secrets_dir)
    except SecretNotFound as error:
        raise AdapterConfigError(str(error)) from None
    return GmailTransport(GoogleGmailApi(credentials, settings.mailbox))
