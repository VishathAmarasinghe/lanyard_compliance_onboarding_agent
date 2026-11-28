"""`notify_slack` (R15-4): a masked message to a channel; faked locally (logged).

The message is built by the planner from the case reference, client, role and dates only,
never pay, salary or identity numbers; `mask()` then runs over it as a second layer, so even a
name with a number in it cannot leak a NIC or an account number.
"""

from __future__ import annotations

import logging
import re

import httpx
from lanyard_contracts.common import ActionType
from lanyard_contracts.events import NotifySlackAction
from py_common.masking import mask

from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    AdapterResult,
    CaseContext,
    NotPerformed,
)

log = logging.getLogger(__name__)

# A pay or identity label and whatever value follows it on the same line.
_LABELLED = re.compile(
    r"\b(salary|pay|wages?|rate|nic(?: number)?|passport(?: number| no\.?)?|"
    r"account(?: number| no\.?)?|date of birth|dob)\b\s*[:=]?\s*(?:[^\n;,]|,(?!\s))*",
    re.IGNORECASE,
)
_MONEY = re.compile(
    r"(?:\b[A-Z]{3}\s?|[$£€₹]\s?)\d[\d,]*(?:\.\d+)?\b|\b\d[\d,]*(?:\.\d+)?\s?(?:LKR|GBP|USD|EUR)\b"
)


def safe_text(text: str) -> str:
    """The message with personal data masked, and any pay or identity detail removed."""
    masked = mask(text)
    masked = _LABELLED.sub("[REDACTED]", masked)
    return _MONEY.sub("[REDACTED]", masked)


class SlackAdapter:
    action_type = ActionType.NOTIFY_SLACK

    def __init__(
        self,
        *,
        webhook_url: str | None,
        timeout_s: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.webhook_url = webhook_url
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s))
        self.sent: list[dict[str, str]] = []

    async def aclose(self) -> None:
        await self._client.aclose()

    async def perform(
        self, ctx: ActionContext, action: NotifySlackAction, case: CaseContext
    ) -> AdapterResult:
        text = safe_text(action.text)
        payload = {"channel": action.channel, "text": text}
        if self.webhook_url is None:
            self.sent.append(payload)
            log.info(
                "slack message (faked locally)", extra={"channel": action.channel, "text": text}
            )
            return AdapterResult(
                external_id=f"log:{ctx.action_id}", details={"channel": action.channel}
            )
        try:
            response = await self._client.post(self.webhook_url, json=payload)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise NotPerformed(f"Slack unreachable ({type(error).__name__})") from error
        if response.status_code in (400, 403, 404, 410):
            raise AdapterConfigError(f"Slack refused the message ({response.status_code})")
        response.raise_for_status()
        return AdapterResult(
            external_id=f"slack:{ctx.action_id}", details={"channel": action.channel}
        )

    async def reconcile(
        self, ctx: ActionContext, action: NotifySlackAction, case: CaseContext
    ) -> AdapterResult | None:
        return None  # incoming webhooks keep no record a sender can look up
