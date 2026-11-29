"""What the registry knows about each tool (architecture sections 9 and 19).

Every tool is declared once with its name, description (a prompt, versioned with the tool),
input and output schemas (Pydantic), risk level, approval rule, timeout, retry policy, the
clients it is enabled for, and a version. The agent never sees a client or case argument: the
harness passes the server-side `ToolContext` to every call.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from lanyard_contracts.api import ToolRisk
from lanyard_contracts.settings import ApprovalMode
from pydantic import BaseModel

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

# Argument names a tool schema may never expose: the client and the case come from the server.
FORBIDDEN_ARGUMENTS = frozenset(
    {"client", "client_id", "tenant", "tenant_id", "case", "case_id", "collection", "scope"}
)

READ_ONLY_RISKS = frozenset({ToolRisk.READ, ToolRisk.CODE_CHECK})


@dataclass(frozen=True)
class RetryPolicy:
    """Retries for transient failures. Only read-only tools are ever retried (section 9)."""

    max_retries: int = 0
    initial_delay_s: float = 0.5
    backoff_factor: float = 2.0
    max_delay_s: float = 5.0

    def __post_init__(self) -> None:
        if not 0 <= self.max_retries <= 5:
            raise ValueError("max_retries must be 0 to 5")


LOCKED_TOOLS = frozenset(
    {
        "list_attachments",
        "read_document",
        "get_client_rules",
        "search_policy",
        "request_human_review",
        "propose_route",
    }
)
"""Tools the agent cannot work without (SPEC-30 build 3): always on, and admin has no switch."""

ToolFunc = Callable[[Any, Any], Awaitable[BaseModel]]
"""`async def tool(args: InputModel, ctx: ToolContext) -> OutputModel`."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    func: ToolFunc
    risk: ToolRisk
    approval: ApprovalMode
    timeout_s: float
    version: str
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    enabled_for: frozenset[str] | None = None
    """Clients the tool may ever run for; None means every client (code-level cap)."""
    always_on: bool = True
    """False for tools a client switches on in its settings (`enabled_tools`) or in admin."""
    terminal: bool = False
    """Ends the run (`propose_route`)."""

    def __post_init__(self) -> None:
        if not _NAME.match(self.name):
            raise ValueError(f"tool name {self.name!r} must be lower snake case")
        if not _VERSION.match(self.version):
            raise ValueError(f"{self.name}: version {self.version!r} must be semantic (1.2.3)")
        if not 0 < self.timeout_s <= 600:
            raise ValueError(f"{self.name}: timeout must be between 0 and 600 seconds")
        if len(self.description.strip()) < 40:
            raise ValueError(f"{self.name}: the description is a prompt; say when to use it")
        if self.risk is ToolRisk.WRITE:
            # The agent never calls write tools (rule 8). Outbound actions are proposed by name
            # and run by the workflow after the gate; MCP write tools are guarded in SPEC-19.
            raise ValueError(f"{self.name}: write tools are not agent tools")
        if self.retry.max_retries and self.risk not in READ_ONLY_RISKS:
            raise ValueError(f"{self.name}: only read-only tools may retry")
        exposed = set(self.input_model.model_json_schema().get("properties", {}))
        leaked = exposed & FORBIDDEN_ARGUMENTS
        if leaked:
            raise ValueError(
                f"{self.name}: {', '.join(sorted(leaked))} comes from the server-side context, "
                "never from the model"
            )

    @property
    def read_only(self) -> bool:
        return self.risk in READ_ONLY_RISKS

    @property
    def locked(self) -> bool:
        """No switch: a terminal tool or one the agent cannot work without."""
        return self.terminal or self.name in LOCKED_TOOLS

    def enabled_for_client(self, client_id: str, switched_on: Iterable[str]) -> bool:
        if self.enabled_for is not None and client_id not in self.enabled_for:
            return False
        return self.always_on or self.name in set(switched_on)

    def effective_state(
        self,
        client_id: str,
        switched_on: Iterable[str],
        overrides: Mapping[str, bool] | None = None,
    ) -> tuple[bool, str]:
        """Whether the tool is on for this client and why (`always_on`, `client_settings`,
        `override`). The one rule behind `ToolRegistry.enabled` and the admin screen; the API
        mirrors it in `apps/api/src/admin/tool-state.ts` (keep both in step)."""
        capped = self.enabled_for is not None and client_id not in self.enabled_for
        if not self.locked and overrides and self.name in overrides:
            return (bool(overrides[self.name]) and not capped, "override")
        if self.always_on or self.locked:
            return (not capped, "always_on")
        return (not capped and self.name in set(switched_on), "client_settings")
