"""Errors a tool raises. Each becomes a tool message the model can act on (ToolErrorMiddleware),
never a crash of the run; transient ones are retried first for read-only tools."""

from __future__ import annotations


class ToolError(Exception):
    """A problem the model can fix or report: an unknown document ID, a bad argument."""


class ToolTimeout(ToolError):  # noqa: N818 - reads as a state
    """The tool did not answer within its timeout."""


class ToolUnavailable(ToolError):  # noqa: N818 - reads as a state
    """A service behind the tool is down (Qdrant, the model server, object storage)."""


class ToolNotEnabled(ToolError):  # noqa: N818 - reads as a refusal
    """The tool is not enabled for this client."""
