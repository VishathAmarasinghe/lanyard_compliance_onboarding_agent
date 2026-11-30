"""Request and reply over RabbitMQ, for the few reads the API needs a worker to answer at once
(ADR-0040): an admin's test search (served by the ingestion worker) and MCP tool discovery
(served by the action runner).

The API never calls a worker over HTTP (architecture section 7). It publishes a request to an
`rpc.*` queue with `reply_to` set to RabbitMQ's direct reply-to pseudo-queue, a correlation ID,
the tenant in a header and a short expiration, then waits a few seconds for the answer.

The server here answers each request once and acknowledges it whatever happens: a request is a
question, not work to redo, so it is never retried or dead-lettered. A request that expired in
the queue (the API already gave up) is dropped by the broker. Handlers are reads; anything they
change must be idempotent.

Reply bodies are JSON. A failure answers `{"error": "<code>", "detail": "<text>"}` with the
header `x-rpc-status: error`; the detail never carries personal data.

`current_sender()` is the broker user that published the request, when the publisher set the
`user_id` property; RabbitMQ refuses a `user_id` that is not the connection's own user, so a
handler can trust it to keep an operation for one caller (only the API may switch a policy
version on or off). `RpcClient` is the Python side of a request, used by the read-only Lanyard
MCP server for its policy lookup (SPEC-19 R19-5).

Trace context rides in a `traceparent` header, so an admin's test search shows in the same trace
as the API request that asked it (SPEC-21).
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from aio_pika import DeliveryMode, Message
from aio_pika.abc import (
    AbstractChannel,
    AbstractConnection,
    AbstractIncomingMessage,
    AbstractQueue,
)
from opentelemetry.trace import SpanKind

from py_common.telemetry.context import continue_trace, current_traceparent
from py_common.telemetry.genai import langfuse_hop
from py_common.telemetry.spans import start_span

log = logging.getLogger(__name__)

TENANT_HEADER = "x-tenant-id"
STATUS_HEADER = "x-rpc-status"
TRACEPARENT_HEADER = "traceparent"
_TENANT = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")

EXCHANGE = "lanyard"
REPLY_TO = "amq.rabbitmq.reply-to"

RpcHandler = Callable[[str, bytes], Awaitable[bytes]]

_sender: contextvars.ContextVar[str | None] = contextvars.ContextVar("rpc_sender", default=None)


def current_sender() -> str | None:
    """The broker user that sent the request being answered, if it declared one (validated by
    RabbitMQ against the connection's user); None otherwise."""
    return _sender.get()


class RpcRequestError(ValueError):
    """The request itself is wrong (bad JSON, failed validation): answered as `bad_request`."""


class RpcServer:
    """Answers requests on one `rpc.*` queue with `handler(tenant, body) -> reply body`."""

    def __init__(
        self,
        *,
        name: str,
        queue: str,
        handler: RpcHandler,
        channel: AbstractChannel,
        timeout_s: float = 9.0,
    ) -> None:
        self.name = name
        self.queue_name = queue
        self._handler = handler
        self._channel = channel
        self._timeout_s = timeout_s
        self._queue: AbstractQueue | None = None
        self._tag: str | None = None

    async def start(self, *, prefetch: int = 4) -> None:
        await self._channel.set_qos(prefetch_count=prefetch)
        self._queue = await self._channel.get_queue(self.queue_name, ensure=False)
        self._tag = await self._queue.consume(self._on_message)

    async def stop(self) -> None:
        if self._queue is not None and self._tag is not None:
            await self._queue.cancel(self._tag)
            self._tag = None

    async def _reply(
        self, request: AbstractIncomingMessage, body: bytes, *, status: str = "ok"
    ) -> None:
        if not request.reply_to:
            return
        await self._channel.default_exchange.publish(
            Message(
                body,
                content_type="application/json",
                correlation_id=request.correlation_id,
                delivery_mode=DeliveryMode.NOT_PERSISTENT,
                headers={STATUS_HEADER: status},
            ),
            routing_key=request.reply_to,
        )

    async def answer(self, request: AbstractIncomingMessage) -> tuple[str, bytes]:
        """The reply to one request: (status, body). Never raises."""
        headers = request.headers or {}
        tenant = str(headers.get(TENANT_HEADER, ""))
        if not _TENANT.match(tenant):
            return "error", _error("bad_request", "the request names no valid tenant")
        token = _sender.set(request.user_id or None)
        traceparent = headers.get(TRACEPARENT_HEADER)
        try:
            with (
                continue_trace(str(traceparent) if traceparent else None),
                start_span(
                    f"{self.queue_name} process",
                    {
                        "messaging.system": "rabbitmq",
                        "messaging.operation.type": "process",
                        "messaging.destination.name": self.queue_name,
                        "rpc.system": "lanyard-rpc",
                        "rpc.method": self.name,
                        **langfuse_hop(trace_name=None if traceparent else self.name),
                    },
                    kind=SpanKind.SERVER,
                    tracer_name="lanyard.rpc",
                ),
            ):
                body = await asyncio.wait_for(self._handler(tenant, request.body), self._timeout_s)
        except RpcRequestError as error:
            return "error", _error("bad_request", str(error)[:300])
        except TimeoutError:
            return "error", _error("timeout", "the worker did not answer in time")
        except Exception as error:
            log.exception("rpc handler failed", extra={"rpc": self.name})
            return "error", _error("failed", type(error).__name__)
        finally:
            _sender.reset(token)
        return "ok", body

    async def _on_message(self, message: AbstractIncomingMessage) -> None:
        # Acknowledged whatever happens: a question is answered once, never redone.
        async with message.process(requeue=False, ignore_processed=True):
            if not message.reply_to or not message.correlation_id:
                log.warning("rpc request without reply_to or correlation_id; dropped")
                return
            status, body = await self.answer(message)
            try:
                await self._reply(message, body, status=status)
            except Exception:
                log.exception("rpc reply could not be sent", extra={"rpc": self.name})


def _error(code: str, detail: str) -> bytes:
    return json.dumps({"error": code, "detail": detail}).encode()


class RpcError(RuntimeError):
    """The worker answered with an error, or did not answer in time."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


class RpcClient:
    """Asks one question at a time on `rpc.*` queues and waits for the answer (ADR-0040).

    It publishes to the `lanyard` exchange with the queue name as routing key, `reply_to` set to
    direct reply-to, the tenant in a header and an expiration equal to the timeout, so a request
    the worker never picked up is dropped. `user` is set as the message's `user_id`, which the
    broker checks against the connection's user.
    """

    def __init__(
        self, connection: AbstractConnection, *, user: str | None = None, timeout_s: float = 10.0
    ) -> None:
        self._connection = connection
        self._user = user
        self._timeout_s = timeout_s
        self._channel: AbstractChannel | None = None
        self._pending: dict[str, asyncio.Future[AbstractIncomingMessage]] = {}
        self._lock = asyncio.Lock()

    async def _open(self) -> AbstractChannel:
        async with self._lock:
            if self._channel is None or self._channel.is_closed:
                channel = await self._connection.channel()
                reply = await channel.get_queue(REPLY_TO, ensure=False)
                # Consume the reply pseudo-queue before publishing on this channel (RabbitMQ rule).
                await reply.consume(self._on_reply, no_ack=True)
                self._channel = channel
            return self._channel

    async def _on_reply(self, message: AbstractIncomingMessage) -> None:
        future = self._pending.pop(message.correlation_id or "", None)
        if future is not None and not future.done():
            future.set_result(message)

    async def request(self, queue: str, tenant: str, body: Any) -> Any:
        """The decoded JSON answer; raises `RpcError` on an error answer or a timeout."""
        if not _TENANT.match(tenant):
            raise ValueError("invalid tenant")
        channel = await self._open()
        correlation = str(uuid.uuid4())
        future: asyncio.Future[AbstractIncomingMessage] = asyncio.get_running_loop().create_future()
        self._pending[correlation] = future
        try:
            exchange = await channel.get_exchange(EXCHANGE, ensure=False)
            await exchange.publish(
                Message(
                    json.dumps(body).encode(),
                    content_type="application/json",
                    correlation_id=correlation,
                    reply_to=REPLY_TO,
                    expiration=self._timeout_s,
                    delivery_mode=DeliveryMode.NOT_PERSISTENT,
                    headers={
                        TENANT_HEADER: tenant,
                        **({TRACEPARENT_HEADER: tp} if (tp := current_traceparent()) else {}),
                    },
                    user_id=self._user,
                ),
                routing_key=queue,
            )
            message = await asyncio.wait_for(future, self._timeout_s)
        except TimeoutError:
            raise RpcError("timeout", "the worker did not answer in time") from None
        finally:
            self._pending.pop(correlation, None)
        answer: Any = json.loads(message.body)
        status = str((message.headers or {}).get(STATUS_HEADER, "ok"))
        if status != "ok":
            error = answer if isinstance(answer, dict) else {}
            raise RpcError(str(error.get("error", "failed")), str(error.get("detail", ""))[:300])
        return answer
