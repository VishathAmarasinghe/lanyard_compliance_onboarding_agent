"""Before the first email: is the stack able to finish a case at all?

A case needs the API (intake), the database (the record we read), the scan worker (every file is
scanned before anything reads it) and the workflow workers. Without this check a stack whose
scanner is down looks like a slow stack: every case waits out its full timeout. The scanner is
also watched during the run (`observe.wait_for_case`): files that stay unscanned for
`EVAL_SCAN_STALL_S` stop the whole run (ADR-0044 explains why a scanner can stop on purpose).

RabbitMQ's management API shows whether each queue the cases pass through has a consumer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx
from sqlalchemy import text

from lanyard_eval.settings import EvalSettings
from lanyard_eval.stack import Stack

CONSUMED = (
    "scan.requested",  # the scan worker
    "case.files_ready",  # workflow intake
    "case.normal",  # the lanes the cases run in
    "case.urgent",
    "case.bulk",
)


@dataclass
class Preflight:
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


async def _consumers(
    settings: EvalSettings, result: Preflight, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    if not settings.rabbitmq_admin_password:
        result.notes.append("queue consumers not checked (RABBITMQ_ADMIN_PASSWORD is not set)")
        return
    vhost = quote(settings.rabbitmq_vhost, safe="")
    url = f"{settings.rabbitmq_ui_url.rstrip('/')}/api/queues/{vhost}?columns=name,consumers"
    try:
        async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
            response = await client.get(
                url, auth=(settings.rabbitmq_admin_user, settings.rabbitmq_admin_password)
            )
    except httpx.HTTPError as error:
        result.notes.append(f"queue consumers not checked (RabbitMQ: {type(error).__name__})")
        return
    if response.status_code != 200:
        result.notes.append(f"queue consumers not checked (RabbitMQ: {response.status_code})")
        return
    consumers = {q["name"]: int(q.get("consumers") or 0) for q in response.json()}
    for queue in CONSUMED:
        if consumers.get(queue, 0) < 1:
            result.problems.append(f"nothing consumes {queue} (is its worker running?)")


async def check_stack(stack: Stack) -> Preflight:
    """Every problem that would stop a case from finishing, before any case starts."""
    result = Preflight()
    try:
        ready = await stack.http.get("/readyz")
        if ready.status_code != 200:
            result.problems.append(
                f"the API is not ready ({ready.status_code}): {ready.text[:200]}"
            )
    except httpx.HTTPError as error:
        result.problems.append(f"the API is not reachable at {stack.settings.api_url}: {error}")
    try:
        async with stack.db() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as error:  # any driver error means the same thing here
        result.problems.append(f"the database is not reachable: {type(error).__name__}")
    await _consumers(stack.settings, result)
    return result


__all__ = ["CONSUMED", "Preflight", "check_stack"]


async def wait_ready(stack: Stack, *, timeout_s: float, every_s: float = 5.0) -> Preflight:
    """Repeat the pre-flight check until it passes or `timeout_s` runs out. A container's
    "healthy" only says its loop is alive: the workflow beats before it has connected to
    RabbitMQ and started its consumers, minutes earlier on a busy laptop (SPEC-23)."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        result = await check_stack(stack)
        if result.ok or asyncio.get_running_loop().time() >= deadline:
            return result
        await asyncio.sleep(every_s)
