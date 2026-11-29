"""The typed tool registry (SPEC-14, architecture sections 9 and 19): one decorator declares a
tool's name, description, schemas, risk, approval rule, timeout, retry policy, enabled clients
and version; the server-side `ToolContext` carries the client and case, never the model."""

from lanyard_tool_registry.context import CalendarDays, Calendars, ToolContext
from lanyard_tool_registry.errors import ToolError, ToolNotEnabled, ToolTimeout, ToolUnavailable
from lanyard_tool_registry.registry import ToolRegistry, approval_of, risk_of
from lanyard_tool_registry.spec import (
    FORBIDDEN_ARGUMENTS,
    LOCKED_TOOLS,
    READ_ONLY_RISKS,
    RetryPolicy,
    ToolFunc,
    ToolSpec,
)
from lanyard_tool_registry.sync import sync_tools, tool_overrides

__all__ = [
    "FORBIDDEN_ARGUMENTS",
    "LOCKED_TOOLS",
    "READ_ONLY_RISKS",
    "CalendarDays",
    "Calendars",
    "RetryPolicy",
    "ToolContext",
    "ToolError",
    "ToolFunc",
    "ToolNotEnabled",
    "ToolRegistry",
    "ToolSpec",
    "ToolTimeout",
    "ToolUnavailable",
    "approval_of",
    "risk_of",
    "sync_tools",
    "tool_overrides",
]
