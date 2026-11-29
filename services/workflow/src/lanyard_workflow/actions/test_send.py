"""`rpc.actions.test`: *Send test* on a client's hand-off settings (SPEC-31 build 2).

An admin checks that a destination works before any case uses it. The action runner, the only
process that talks to email, Slack and spreadsheets, sends one synthetic message through the
same adapter a case action uses, with the client's saved settings, and answers with what the
destination said. It is not a case action: no case, no outbox row, no approval, and no personal
data (the text carries the synthetic-data watermark). The API audits the request.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from lanyard_contracts.api import HandoffTestResponse
from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import (
    AppendSheetRowAction,
    NotifySlackAction,
    Recipient,
    SendEmailAction,
)
from lanyard_contracts.settings import ClientSettings, HandoffDestination
from py_common.db import Database
from py_common.messaging.rpc import RpcRequestError
from pydantic import BaseModel, ValidationError
from sqlalchemy import text

from lanyard_workflow.actions.adapters.base import ActionAdapter, ActionContext, CaseContext

log = logging.getLogger(__name__)

QUEUE = "rpc.actions.test"
SPECIMEN = "SPECIMEN \u2013 SYNTHETIC"  # the watermark, with its en dash (rule 13)


class TestRequest(BaseModel):
    client_id: str
    destination: HandoffDestination


class HandoffTestRpc:
    def __init__(self, db: Database, adapters: dict[ActionType, ActionAdapter]) -> None:
        self._db = db
        self._adapters = adapters

    async def __call__(self, tenant: str, body: bytes) -> bytes:
        try:
            request = TestRequest.model_validate_json(body)
        except ValidationError:
            raise RpcRequestError("the request needs a client_id and a destination") from None
        async with self._db.transaction(tenant) as conn:
            row = (
                await conn.execute(
                    text("SELECT name, settings FROM clients WHERE id = :id"),
                    {"id": request.client_id},
                )
            ).first()
        if row is None:
            raise RpcRequestError("no such client")
        settings = ClientSettings.model_validate(row.settings)
        ok, detail = await self._send(tenant, request, settings, str(row.name))
        log.info(
            "hand-off test",
            extra={
                "client_id": request.client_id,
                "destination": request.destination.value,
                "ok": ok,
            },
        )
        return (
            HandoffTestResponse(destination=request.destination, ok=ok, detail=detail[:500])
            .model_dump_json()
            .encode()
        )

    async def _send(
        self, tenant: str, request: TestRequest, settings: ClientSettings, client_name: str
    ) -> tuple[bool, str]:
        destination = request.destination
        stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        ctx = ActionContext(
            tenant_id=tenant,
            case_id="handoff-test",
            action_id=uuid.uuid4(),
            idempotency_key=f"handoff-test:{request.client_id}:{destination.value}:{uuid.uuid4()}",
        )
        hr = settings.handoff_email or settings.signoff.hr_contact
        case = CaseContext(
            case_id="handoff-test",
            client_id=request.client_id,
            client_name=client_name,
            settings=settings,
            placement_id=None,
            candidate_name=None,
            candidate_email=None,
            hr_contacts=frozenset({hr.lower()}) if hr else frozenset(),
        )
        try:
            if destination is HandoffDestination.EMAIL:
                if not hr:
                    return False, "Set the hand-off email first."
                result = await self._adapters[ActionType.SEND_EMAIL].perform(
                    ctx,
                    SendEmailAction(
                        purpose=EmailPurpose.CLIENT_HANDOFF,
                        recipient=Recipient.CLIENT_HR,
                        to=[hr],
                        subject=f"Lanyard hand-off test for {client_name} ({SPECIMEN})",
                        body_text=(
                            f"This is a test message from Lanyard, sent {stamp} by an admin to "
                            f"check the hand-off email for {client_name}. It is not about a real "
                            f"person ({SPECIMEN}). No reply is needed."
                        ),
                    ),
                    case,
                )
                return True, f"Sent to the hand-off email ({result.external_id or 'accepted'})."
            if destination is HandoffDestination.SLACK:
                if not settings.slack_channel:
                    return False, "Set the Slack channel first."
                await self._adapters[ActionType.NOTIFY_SLACK].perform(
                    ctx,
                    NotifySlackAction(
                        channel=settings.slack_channel,
                        text=f"Lanyard hand-off test for {client_name}, {stamp} ({SPECIMEN}).",
                    ),
                    case,
                )
                return True, f"Posted to {settings.slack_channel}."
            if destination is HandoffDestination.SHEET:
                if settings.sheet is None:
                    return False, "Set the spreadsheet first."
                result = await self._adapters[ActionType.APPEND_SHEET_ROW].perform(
                    ctx,
                    AppendSheetRowAction(cells=[SPECIMEN, "Lanyard hand-off test", stamp]),
                    case,
                )
                return True, f"Appended a test row ({result.external_id or 'done'})."
            return (
                False,
                "A client system hand-off is tested from Admin → MCP connections (SPEC-32).",
            )
        except Exception as error:
            # The reason is shown to the admin: a short message, never a stack or a secret.
            log.warning(
                "hand-off test failed",
                extra={"destination": destination.value, "error": type(error).__name__},
            )
            message = str(error).strip() or type(error).__name__
            return False, f"The destination refused the test: {message[:300]}"
