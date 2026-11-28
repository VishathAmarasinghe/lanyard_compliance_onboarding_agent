"""One MCP server over streamable HTTP (MCP Python SDK v2, `mcp.Client`).

Every call is bounded by a timeout. A failure to reach the server at all (refused, DNS, connect
timeout) is `ServerUnreachable`: nothing reached the server, so it is safe to retry. Anything
after the request was sent is `CallFailed`, whose outcome may be unknown.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

MAX_TOOLS = 200
MAX_DESCRIPTION = 10_000


class McpError(RuntimeError):
    """A problem talking to an MCP server."""


class ServerUnreachable(McpError):  # noqa: N818 - reads as a state
    """The server could not be reached; nothing was sent."""


class CallFailed(McpError):  # noqa: N818 - reads as a state
    """The request may have reached the server; its outcome is unknown."""


class ToolError(McpError):
    """The server answered that the tool call failed (`is_error`)."""


@dataclass(frozen=True)
class DiscoveredTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool | None

    @property
    def description_sha256(self) -> str:
        return description_sha256(self.description)

    def accepts(self, argument: str) -> bool:
        properties = self.input_schema.get("properties")
        return isinstance(properties, dict) and argument in properties


@dataclass(frozen=True)
class ToolResult:
    """A tool's answer: data only, never instructions (rule 14)."""

    structured: dict[str, Any] | None
    text: str
    raw: dict[str, Any] = field(default_factory=dict)


def description_sha256(description: str) -> str:
    """The pin: SHA-256 of the description text exactly as the server sent it."""
    return hashlib.sha256(description.encode("utf-8")).hexdigest()


def _unreachable(error: BaseException) -> bool:
    if isinstance(error, httpx2.ConnectError | httpx2.ConnectTimeout):
        return True
    if isinstance(error, BaseExceptionGroup):
        return all(_unreachable(e) for e in error.exceptions)
    cause = error.__cause__ or error.__context__
    return cause is not None and cause is not error and _unreachable(cause)


@asynccontextmanager
async def open_client(url: str, token: str | None, *, timeout_s: float) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    timeout = httpx2.Timeout(timeout_s, connect=min(timeout_s, 5.0))
    try:
        async with (
            httpx2.AsyncClient(headers=headers, timeout=timeout) as http,
            Client(
                streamable_http_client(url, http_client=http),
                read_timeout_seconds=timeout_s,
                cache=None,
            ) as client,
        ):
            yield client
    except McpError:
        raise
    except BaseException as error:
        if isinstance(error, KeyboardInterrupt | SystemExit | GeneratorExit):
            raise
        if _unreachable(error):
            raise ServerUnreachable(f"{type(error).__name__}: the server did not answer") from None
        raise CallFailed(f"{type(error).__name__} talking to the MCP server") from None


async def list_tools(client: Client) -> list[DiscoveredTool]:
    found: list[DiscoveredTool] = []
    cursor: str | None = None
    for _page in range(20):
        result = await client.list_tools(cursor=cursor)
        for tool in result.tools:
            hint = tool.annotations.read_only_hint if tool.annotations else None
            found.append(
                DiscoveredTool(
                    name=tool.name,
                    description=(tool.description or "")[:MAX_DESCRIPTION],
                    input_schema=dict(tool.input_schema or {}),
                    read_only=hint,
                )
            )
            if len(found) >= MAX_TOOLS:
                return found
        cursor = result.next_cursor
        if not cursor:
            break
    return found


async def call_tool(
    client: Client, name: str, arguments: dict[str, Any], *, timeout_s: float
) -> ToolResult:
    result = await client.call_tool(name, arguments, read_timeout_seconds=timeout_s)
    texts = [getattr(block, "text", "") for block in result.content]
    text = "\n".join(t for t in texts if t)[:20_000]
    structured = result.structured_content if isinstance(result.structured_content, dict) else None
    if structured is None and text:
        try:
            parsed = json.loads(text)
            structured = parsed if isinstance(parsed, dict) else None
        except ValueError:
            structured = None
    if result.is_error:
        raise ToolError(f"{name} failed: {text[:300] or 'no detail'}")
    return ToolResult(structured=structured, text=text, raw={"is_error": result.is_error})
