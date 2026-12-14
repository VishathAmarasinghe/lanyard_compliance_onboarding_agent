"""One MCP server over streamable HTTP or SSE (MCP Python SDK v2, `mcp.Client`; SPEC-32).

Every request goes through the guarded transport (`urlguard`): Squid's MCP port in production,
otherwise a connection pinned to the address the guard checked. Environment proxies are never
read. Every call is bounded by a timeout.

Outcomes, kept apart because they mean different things to a caller:

- `ServerUnreachable`: nothing reached the server (refused, DNS, connect timeout, a refused
  address). Safe to retry.
- `AuthFailed`: the server refused the sign-in (401 or 403). An OAuth connection refreshes once
  first; then the connection needs a person.
- `CallFailed`: the request may have reached the server; its outcome is unknown.
- `ToolError`: the server answered that the tool failed (`is_error`).

Results are data (rule 14): text blocks joined, structured content kept, binary content named
but not carried, everything capped.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import Client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from py_common.messaging.errors import PermanentError

from lanyard_workflow.mcp.registry import DiscoveredTool
from lanyard_workflow.mcp.settings import McpSettings
from lanyard_workflow.mcp.urlguard import UrlRefused, check_url, guarded_transport

MAX_TOOLS = 200
MAX_DESCRIPTION = 10_000
MAX_PAGES = 20


class McpError(RuntimeError):
    """A problem talking to an MCP server."""


class ServerUnreachable(McpError):  # noqa: N818 - reads as a state
    """The server could not be reached; nothing was sent."""


class AuthFailed(McpError):  # noqa: N818 - reads as a state
    """The server refused the sign-in."""


class CallFailed(McpError):  # noqa: N818 - reads as a state
    """The request may have reached the server; its outcome is unknown."""


class ToolError(McpError):
    """The server answered that the tool call failed (`is_error`)."""


@dataclass(frozen=True)
class Target:
    """Where and how to talk to one server: everything but the secret values' source."""

    url: str
    transport: str
    headers: dict[str, str] = field(default_factory=dict)
    auth: httpx2.Auth | None = None
    timeout_s: float = 15.0


@dataclass(frozen=True)
class ServerInfo:
    name: str | None
    version: str | None
    protocol_version: str | None


@dataclass(frozen=True)
class ToolResult:
    """A tool's answer: data only, never instructions (rule 14)."""

    structured: dict[str, Any] | None
    text: str
    truncated: bool = False


def _status_of(error: BaseException) -> int | None:
    if isinstance(error, httpx2.HTTPStatusError):
        return int(error.response.status_code)
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            status = _status_of(inner)
            if status is not None:
                return status
    cause = error.__cause__ or error.__context__
    if cause is not None and cause is not error:
        return _status_of(cause)
    return None


def _unreachable(error: BaseException) -> bool:
    if isinstance(error, httpx2.ConnectError | httpx2.ConnectTimeout | UrlRefused):
        return True
    if isinstance(error, BaseExceptionGroup):
        return all(_unreachable(e) for e in error.exceptions)
    cause = error.__cause__ or error.__context__
    return cause is not None and cause is not error and _unreachable(cause)


def _find(error: BaseException, kind: type[BaseException]) -> BaseException | None:
    if isinstance(error, kind):
        return error
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            found = _find(inner, kind)
            if found is not None:
                return found
    cause = error.__cause__ or error.__context__
    if cause is not None and cause is not error:
        return _find(cause, kind)
    return None


def classify(error: BaseException) -> McpError:
    """A transport failure as one of the outcomes above (never with a secret in it)."""
    own = _find(error, McpError)
    if isinstance(own, McpError):
        return own
    refused = _find(error, UrlRefused)
    if refused is not None:
        return ServerUnreachable(str(refused))
    status = _status_of(error)
    if status in (401, 403):
        return AuthFailed(f"the server refused the sign-in ({status})")
    if _unreachable(error):
        return ServerUnreachable(f"{type(error).__name__}: the server did not answer")
    if status is not None:
        return CallFailed(f"the server answered {status}")
    return CallFailed(f"{type(error).__name__} talking to the MCP server")


@dataclass
class Seen:
    """HTTP statuses the server answered: the SDK turns a 401 into a generic error, so the
    transport keeps the status to tell a refused sign-in from anything else."""

    refused: int | None = None

    async def __call__(self, response: httpx2.Response) -> None:
        if response.status_code in (401, 403):
            self.refused = response.status_code


def http_client_factory(
    settings: McpSettings,
    base_headers: dict[str, str],
    base_auth: httpx2.Auth | None,
    seen: Seen | None = None,
) -> Callable[..., httpx2.AsyncClient]:
    """The SDK's client factory, with our transport, headers and sign-in on every client."""

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=guarded_transport(
                proxy=settings.https_proxy, private_hosts=settings.private_hosts
            ),
            headers={**base_headers, **(headers or {})},
            timeout=timeout or httpx2.Timeout(settings.timeout_s, connect=5.0),
            auth=auth or base_auth,
            trust_env=False,
            follow_redirects=False,
            event_hooks={"response": [seen]} if seen is not None else None,
        )

    return factory


@asynccontextmanager
async def open_client(target: Target, settings: McpSettings) -> AsyncIterator[Client]:
    """A connected client; the URL guard runs first, every time."""
    try:
        await check_url(
            target.url,
            production=settings.production,
            private_hosts=settings.private_hosts,
            proxied=bool(settings.https_proxy),
        )
    except UrlRefused as error:
        raise ServerUnreachable(str(error)) from None
    seen = Seen()
    factory = http_client_factory(settings, target.headers, target.auth, seen)
    timeout = httpx2.Timeout(target.timeout_s, connect=min(target.timeout_s, 5.0))
    try:
        if target.transport == "sse":
            transport = sse_client(
                target.url,
                timeout=target.timeout_s,
                sse_read_timeout=max(target.timeout_s, 30.0),
                httpx_client_factory=factory,
            )
            async with Client(
                transport, read_timeout_seconds=target.timeout_s, cache=None
            ) as client:
                yield client
        else:
            async with (
                factory(timeout=timeout) as http,
                Client(
                    streamable_http_client(
                        target.url,
                        http_client=http,
                        max_sse_event_size=settings.max_response_bytes,
                    ),
                    read_timeout_seconds=target.timeout_s,
                    cache=None,
                ) as client,
            ):
                yield client
    except McpError:
        raise
    except BaseException as error:
        if isinstance(
            error, KeyboardInterrupt | SystemExit | GeneratorExit | asyncio.CancelledError
        ):
            raise
        # A refusal raised inside the session (a pin that drifted) is not a transport error.
        refusal = _find(error, PermanentError)
        if refusal is not None:
            raise refusal from None
        if seen.refused is not None and _find(error, McpError) is None:
            raise AuthFailed(f"the server refused the sign-in ({seen.refused})") from None
        raise classify(error) from None


def server_info(client: Client) -> ServerInfo:
    info = client.server_info
    try:
        protocol = client.protocol_version
    except Exception:
        protocol = None
    return ServerInfo(
        name=getattr(info, "name", None) if info else None,
        version=getattr(info, "version", None) if info else None,
        protocol_version=protocol,
    )


def _annotations(tool: Any) -> dict[str, Any]:
    annotations = tool.annotations
    if annotations is None:
        return {}
    found: dict[str, Any] = {}
    for key in (
        "title",
        "read_only_hint",
        "destructive_hint",
        "idempotent_hint",
        "open_world_hint",
    ):
        value = getattr(annotations, key, None)
        if value is not None:
            found[key] = value
    return found


async def list_tools(client: Client) -> list[DiscoveredTool]:
    """Every tool, page by page, at most 200; long descriptions cut at 10,000 characters."""
    found: list[DiscoveredTool] = []
    cursor: str | None = None
    for _page in range(MAX_PAGES):
        result = await client.list_tools(cursor=cursor, cache_mode="refresh")
        for tool in result.tools:
            annotations = _annotations(tool)
            found.append(
                DiscoveredTool(
                    name=tool.name,
                    description=(tool.description or "")[:MAX_DESCRIPTION],
                    input_schema=dict(tool.input_schema or {}),
                    title=getattr(tool, "title", None) or annotations.get("title"),
                    output_schema=dict(tool.output_schema) if tool.output_schema else None,
                    annotations=annotations,
                )
            )
            if len(found) >= MAX_TOOLS:
                return found
        cursor = result.next_cursor
        if not cursor:
            break
    return found


def normalise(result: Any, *, max_chars: int) -> ToolResult:
    """Text blocks joined; resources by their text or address; binary content named only
    (Loopwix `result.ts`). The text is capped; the structured part is kept when it fits."""
    parts: list[str] = []
    for block in result.content or []:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(str(getattr(block, "text", "")))
        elif kind == "resource":
            resource = getattr(block, "resource", None)
            body = getattr(resource, "text", None)
            parts.append(str(body) if body else f"[resource {getattr(resource, 'uri', '')}]")
        elif kind == "resource_link":
            parts.append(f"[link {getattr(block, 'uri', '')}]")
        elif kind in ("image", "audio"):
            parts.append(f"[{kind} omitted]")
    text = "\n".join(p for p in parts if p)
    structured = result.structured_content if isinstance(result.structured_content, dict) else None
    if structured is None and text:
        try:
            parsed = json.loads(text)
            structured = parsed if isinstance(parsed, dict) else None
        except ValueError:
            structured = None
    if structured is not None and len(json.dumps(structured, default=str)) > max_chars:
        structured = None
    truncated = len(text) > max_chars
    return ToolResult(structured=structured, text=text[:max_chars], truncated=truncated)


async def call_tool(
    client: Client, name: str, arguments: dict[str, Any], *, timeout_s: float, max_chars: int
) -> ToolResult:
    result = await client.call_tool(name, arguments, read_timeout_seconds=timeout_s)
    normalised = normalise(result, max_chars=max_chars)
    if result.is_error:
        raise ToolError(f"{name} failed: {normalised.text[:300] or 'no detail'}")
    return normalised


__all__ = [
    "MAX_DESCRIPTION",
    "MAX_TOOLS",
    "AuthFailed",
    "CallFailed",
    "McpError",
    "ServerInfo",
    "ServerUnreachable",
    "Target",
    "ToolError",
    "ToolResult",
    "call_tool",
    "classify",
    "http_client_factory",
    "list_tools",
    "normalise",
    "open_client",
    "server_info",
]
