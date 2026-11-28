"""The running stack, as the evaluation sees it: the signed test email webhook, the API (as a
logged-in person) and the database (as the admin role, read-mostly).

Cases enter only through `POST /v1/webhooks/email` with the test adapter's HMAC signature, the
same door every real email uses, so the scan worker and intake stop what they would stop in
production (R23-2). The database is read to follow a case and to read its record; the only
writes are the evaluation's own fixtures (`fixtures.py`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

import httpx
from lanyard_db.settings import DatabaseSettings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from lanyard_eval.settings import EvalSettings


class StackError(RuntimeError):
    """The stack refused a request or is not reachable."""


@dataclass(frozen=True)
class OutboundFile:
    filename: str
    data: bytes


def build_email(
    *,
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    files: list[OutboundFile],
    message_id: str | None = None,
) -> tuple[bytes, str]:
    """A new email with the files attached, as raw RFC 5322 bytes, and its Message-ID."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now(UTC))
    message_id = message_id or make_msgid(domain="eval.lanyard.local")
    message["Message-ID"] = message_id
    message.set_content(body)
    for file in files:
        content_type, _ = mimetypes.guess_type(file.filename)
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        message.add_attachment(
            file.data, maintype=maintype, subtype=subtype, filename=file.filename
        )
    return message.as_bytes(), message_id


def sign(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    """The test adapter's headers: HMAC-SHA256 over `<timestamp>.<body>` (SPEC-06)."""
    stamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return {
        "content-type": "application/json",
        "x-lanyard-timestamp": str(stamp),
        "x-lanyard-signature": f"v1={digest}",
    }


@dataclass(frozen=True)
class Accepted:
    status: str
    email_id: str | None


class Stack:
    """One evaluation process's handles on the stack. Open with `Stack.open(settings)`."""

    def __init__(self, settings: EvalSettings, engine: AsyncEngine, http: httpx.AsyncClient):
        self.settings = settings
        self.engine = engine
        self.http = http

    @classmethod
    @asynccontextmanager
    async def open(cls, settings: EvalSettings) -> AsyncIterator[Stack]:
        if settings.email_mode != "test":
            raise StackError("evaluation needs EMAIL_MODE=test (the signed test webhook)")
        if len(settings.webhook_secret) < 16:
            raise StackError("WEBHOOK_HMAC_SECRET is not set")
        engine = create_async_engine(DatabaseSettings.from_env().url(), pool_size=5)
        http = httpx.AsyncClient(base_url=settings.api_url.rstrip("/"), timeout=60.0)
        try:
            yield cls(settings, engine, http)
        finally:
            await http.aclose()
            await engine.dispose()

    # ------------------------------------------------------------------------- database

    @asynccontextmanager
    async def db(self) -> AsyncIterator[AsyncConnection]:
        """A transaction as the admin role, scoped to the evaluation tenant."""
        async with self.engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"),
                {"t": self.settings.tenant_id},
            )
            yield conn

    # --------------------------------------------------------------------------- intake

    async def send_email(self, raw: bytes, *, attempts: int = 5) -> Accepted:
        """Post one raw email to the signed webhook; wait and retry when rate-limited."""
        body = json.dumps({"raw": base64.b64encode(raw).decode("ascii")}).encode("utf-8")
        delay = 2.0
        for _ in range(attempts):
            response = await self.http.post(
                "/v1/webhooks/email", content=body, headers=sign(self.settings.webhook_secret, body)
            )
            if response.status_code == 202:
                payload = response.json()
                if payload.get("status") == "rate_limited":
                    await _sleep(delay)
                    delay *= 2
                    continue
                return Accepted(str(payload.get("status")), payload.get("id"))
            if response.status_code in (429, 503):
                await _sleep(float(response.headers.get("retry-after", delay)))
                delay *= 2
                continue
            raise StackError(f"webhook answered {response.status_code}: {response.text[:300]}")
        raise StackError("webhook kept rate-limiting the evaluation sender")

    # ------------------------------------------------------------------------------ API

    @asynccontextmanager
    async def session(self, email: str, password: str) -> AsyncIterator[ApiSession]:
        """A logged-in API session (cookies and the CSRF token), logged out on exit."""
        if not password:
            raise StackError(f"no password configured for {email}")
        client = httpx.AsyncClient(base_url=self.settings.api_url.rstrip("/"), timeout=60.0)
        try:
            response = await client.post(
                "/v1/auth/login", json={"email": email, "password": password}
            )
            if response.status_code != 200:
                raise StackError(f"login as {email} failed: {response.status_code}")
            session = ApiSession(client, response.json().get("csrf_token", ""))
            yield session
            await session.post("/v1/auth/logout", None)
        finally:
            await client.aclose()


@dataclass
class ApiSession:
    client: httpx.AsyncClient
    csrf: str

    async def get(self, path: str) -> httpx.Response:
        return await self.client.get(path)

    async def put(self, path: str, payload: Any) -> httpx.Response:
        return await self.client.put(
            path, json=payload, headers={"x-csrf-token": self.csrf, "idempotency-key": _key()}
        )

    async def post(self, path: str, payload: Any) -> httpx.Response:
        return await self.client.post(
            path, json=payload, headers={"x-csrf-token": self.csrf, "idempotency-key": _key()}
        )


def _key() -> str:
    return str(uuid.uuid4())


async def _sleep(seconds: float) -> None:
    import asyncio

    await asyncio.sleep(seconds)


__all__ = ["Accepted", "ApiSession", "OutboundFile", "Stack", "StackError", "build_email", "sign"]
