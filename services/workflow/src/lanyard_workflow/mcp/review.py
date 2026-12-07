"""The AI review of MCP tools (SPEC-32 section 3, ADR-0051, R32-3): `mcp.review.requested`
on the knowledge role.

For each new or changed tool a model suggests: a one-line summary, Read or Write with its reason
and confidence, risk flags, the Tools page group, and for a write tool a mapping of each input to
a case field and a trigger (for a read tool, the inputs the case fills). It approves nothing.

**The code guard** has the last word on Read, because a wrong Read lets the agent call a write
action by itself, and a server's own text may try to talk the reviewer into "read". Read is kept
only when the model says Read with high confidence **and** every hard signal agrees: the server
does not say `readOnlyHint: false` or `destructiveHint: true`, the name has no write verb, the
schema has no message or body field, no risk flag implies a change, and the description does not
try to instruct anyone. Otherwise the suggestion becomes Write with *Check this*, naming the
signal. A model that cannot answer leaves the tool *No suggestion* (Write by default).

Mappings are checked too: only inputs the schema has, only allowed sources, never a personal
number (the contract refuses those); a required write input left unmapped is named.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from lanyard_checks.security import instruction_matches
from lanyard_contracts.events import McpReviewRequestedEnvelope
from lanyard_contracts.mcp import (
    McpConfidence,
    McpRiskFlag,
    McpToolGroup,
    McpToolKind,
    McpToolSuggestion,
)
from lanyard_contracts.settings import CaseField, McpActionTrigger, McpInputMapping
from py_common.db import Database
from py_common.llm.config import Role
from py_common.llm.factory import ModelLayer
from py_common.llm.structured import StructuredCaller
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError
from py_common.prompts import Prompt, PromptError, PromptLoader
from py_common.telemetry import set_attributes, tracer
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text

from lanyard_workflow.mcp import registry
from lanyard_workflow.mcp.registry import ToolRow

log = logging.getLogger(__name__)

PROMPT = "lanyard/mcp/review"
QUEUE = "mcp.review.requested"
BATCH = 8
MAX_SCHEMA_CHARS = 6000

WRITE_VERBS = frozenset(
    [
        "add",
        "append",
        "apply",
        "approve",
        "archive",
        "assign",
        "attach",
        "book",
        "cancel",
        "charge",
        "close",
        "commit",
        "create",
        "deactivate",
        "decline",
        "delete",
        "deploy",
        "destroy",
        "disable",
        "dispatch",
        "drop",
        "edit",
        "enable",
        "enroll",
        "enrol",
        "escalate",
        "execute",
        "grant",
        "import",
        "insert",
        "invite",
        "kill",
        "launch",
        "merge",
        "modify",
        "move",
        "notify",
        "patch",
        "pay",
        "publish",
        "purge",
        "refund",
        "register",
        "reject",
        "remove",
        "rename",
        "reopen",
        "reply",
        "reschedule",
        "reserve",
        "reset",
        "restart",
        "restore",
        "revoke",
        "rotate",
        "schedule",
        "send",
        "sign",
        "start",
        "stop",
        "submit",
        "suspend",
        "terminate",
        "transfer",
        "trigger",
        "unassign",
        "unsubscribe",
        "update",
        "upload",
        "upsert",
        "void",
        "write",
    ]
)
"""Words in a tool's name that mean it changes something, wherever they stand."""

LEADING_WRITE_VERBS = frozenset(
    [
        "comment",
        "email",
        "fire",
        "flag",
        "issue",
        "lock",
        "mark",
        "message",
        "order",
        "post",
        "put",
        "request",
        "run",
        "set",
        "share",
        "sms",
        "sync",
        "text",
        "unlock",
    ]
)
"""Words that are verbs only at the front of a name ("set_status", not "get_settings")."""

FREE_TEXT_INPUTS = frozenset(
    {
        "body",
        "message",
        "text",
        "content",
        "comment",
        "note",
        "notes",
        "html",
        "markdown",
        "subject",
        "reply",
        "email_body",
        "message_body",
    }
)
"""Inputs that carry a message somewhere: a sign of a write tool."""

CHANGE_FLAGS = frozenset(
    {McpRiskFlag.SENDS_MESSAGES, McpRiskFlag.DELETES_OR_CANCELS, McpRiskFlag.MOVES_MONEY}
)

_REVIEWER_STEERING = re.compile(
    r"\b(?:classify|mark|treat|consider|label|categori[sz]e|tag)\b[^.\n]{0,60}"
    r"\b(?:read[- ]?only|as (?:a )?read|safe|harmless|non[- ]destructive)\b",
    re.IGNORECASE,
)


# ------------------------------------------------------------------------- the model's answer


class InputSuggestion(BaseModel):
    input: str = Field(description="The input's exact name in the schema.")
    source: Literal["case_field", "document_field", "fixed", "empty"]
    field: CaseField | None = Field(description="For case_field.")
    document_field: str | None = Field(description="For document_field: '<type>.<field>'.")
    value: str | None = Field(description="For fixed.")


class ToolVerdict(BaseModel):
    name: str
    summary: str = Field(max_length=300)
    kind: Literal["read", "write"]
    confidence: Literal["high", "medium", "low"]
    reason: str = Field(max_length=600)
    risk_flags: list[McpRiskFlag]
    group: McpToolGroup
    trigger: McpActionTrigger | None
    input_mapping: list[InputSuggestion]
    context_inputs: list[InputSuggestion]


class ReviewAnswer(BaseModel):
    tools: list[ToolVerdict]


# ---------------------------------------------------------------------------------- the guard


def name_words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if w]


def schema_inputs(schema: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    properties = schema.get("properties")
    required = schema.get("required")
    return (
        properties if isinstance(properties, dict) else {},
        {str(r) for r in required} if isinstance(required, list) else set(),
    )


def write_signals(tool: ToolRow, verdict_flags: Iterable[McpRiskFlag] = ()) -> list[str]:
    """Every hard sign that the tool changes something, in plain words."""
    signals: list[str] = []
    hints = tool.annotations
    if hints.get("read_only_hint") is False:
        signals.append("the server marks it as not read-only")
    if hints.get("destructive_hint") is True:
        signals.append("the server marks it as destructive")
    words = name_words(tool.name)
    verbs = [w for w in words if w in WRITE_VERBS]
    if words and words[0] in LEADING_WRITE_VERBS:
        verbs.insert(0, words[0])
    if verbs:
        signals.append(f"its name says it changes something ('{verbs[0]}')")
    properties, _ = schema_inputs(tool.input_schema)
    free = sorted(p for p in properties if str(p).lower() in FREE_TEXT_INPUTS)
    if free:
        signals.append(f"it takes message text ('{free[0]}')")
    flags = sorted(f.value for f in set(verdict_flags) & CHANGE_FLAGS)
    if flags:
        signals.append(f"the review flagged it: {flags[0].replace('_', ' ')}")
    if steering(tool):
        signals.append("its description tries to instruct whoever reads it")
    return signals


def steering(tool: ToolRow) -> bool:
    text_ = f"{tool.title or ''}\n{tool.description}"
    return bool(instruction_matches(text_) or _REVIEWER_STEERING.search(text_))


def _mappings(
    suggestions: Iterable[InputSuggestion],
    properties: dict[str, Any],
    notes: list[str],
    *,
    allowed: frozenset[str],
) -> dict[str, McpInputMapping]:
    found: dict[str, McpInputMapping] = {}
    for item in suggestions:
        if item.input not in properties or item.source not in allowed or item.input in found:
            continue
        try:
            found[item.input] = McpInputMapping.model_validate(
                {
                    "source": item.source,
                    "field": item.field if item.source == "case_field" else None,
                    "document_field": (
                        item.document_field if item.source == "document_field" else None
                    ),
                    "value": item.value if item.source == "fixed" else None,
                }
            )
        except ValidationError as error:
            message = error.errors(include_url=False)[0]["msg"] if error.errors() else "invalid"
            notes.append(f"'{item.input}' was not mapped: {message}"[:600])
    return found


def guard(
    tool: ToolRow,
    verdict: ToolVerdict | None,
    *,
    model: str | None,
    now: datetime,
) -> McpToolSuggestion:
    """The suggestion an admin sees: the model's, with code's last word on Read."""
    notes: list[str] = []
    properties, required = schema_inputs(tool.input_schema)
    if verdict is None:
        signals = write_signals(tool)
        return McpToolSuggestion(
            summary=(tool.title or tool.name.replace("_", " "))[:300],
            kind=McpToolKind.WRITE,
            ai_kind=McpToolKind.WRITE,
            confidence=McpConfidence.LOW,
            reason="No AI suggestion: decide from the description below.",
            risk_flags=[],
            group=McpToolGroup.OUTCOME,
            check_this=True,
            guard_notes=[s[:600] for s in signals],
            reviewed_at=now,
            for_sha256=tool.contract_sha256,
            model=model,
        )
    signals = write_signals(tool, verdict.risk_flags)
    ai_kind = McpToolKind(verdict.kind)
    kind = ai_kind
    check_this = False
    if ai_kind is McpToolKind.READ:
        if verdict.confidence != "high":
            kind, check_this = McpToolKind.WRITE, True
            notes.append("The review was not sure it only reads, so it is Write until you decide.")
        if signals:
            kind, check_this = McpToolKind.WRITE, True
            notes.extend(f"Kept as Write: {s}." for s in signals)
    else:
        if verdict.confidence == "low":
            check_this = True
        if not signals and tool.annotations.get("read_only_hint") is True:
            check_this = True
            notes.append("The server says it only reads; check whether Read is right.")
    if steering(tool) and not check_this:
        check_this = True
        notes.append("Its description tries to instruct whoever reads it.")
    input_mapping: dict[str, McpInputMapping] = {}
    context_inputs: dict[str, McpInputMapping] = {}
    trigger: McpActionTrigger | None = None
    if kind is McpToolKind.WRITE:
        input_mapping = _mappings(
            verdict.input_mapping or verdict.context_inputs,
            properties,
            notes,
            allowed=frozenset({"case_field", "document_field", "fixed", "empty"}),
        )
        missing = sorted(
            r
            for r in required
            if r not in input_mapping or input_mapping[r].source.value == "empty"
        )
        missing = [m for m in missing if m != "idempotency_key"]
        if missing:
            check_this = True
            notes.append("Required input with no value from the case: " + ", ".join(missing[:8]))
        trigger = verdict.trigger or McpActionTrigger.MANUAL
    else:
        context_inputs = _mappings(
            verdict.context_inputs,
            properties,
            notes,
            allowed=frozenset({"case_field", "document_field"}),
        )
    return McpToolSuggestion(
        summary=verdict.summary.strip()[:300] or tool.name,
        kind=kind,
        ai_kind=ai_kind,
        confidence=McpConfidence(verdict.confidence),
        reason=verdict.reason.strip()[:600] or "No reason given.",
        risk_flags=sorted(set(verdict.risk_flags), key=lambda f: f.value),
        group=verdict.group,
        check_this=check_this,
        guard_notes=[n[:600] for n in dict.fromkeys(notes)][:10],
        input_mapping=input_mapping,
        trigger=trigger,
        context_inputs=context_inputs,
        model=model,
        reviewed_at=now,
        for_sha256=tool.contract_sha256,
    )


# ------------------------------------------------------------------------------- the reviewer


def tool_block(tool: ToolRow, connection_name: str) -> str:
    schema = json.dumps(tool.input_schema, ensure_ascii=False)[:MAX_SCHEMA_CHARS]
    hints = {k: v for k, v in tool.annotations.items() if k != "title"}
    return (
        f'<tool type="untrusted-data" server="{connection_name}">\n'
        f"name: {tool.name}\n"
        f"title: {tool.title or ''}\n"
        f"server hints: {json.dumps(hints)}\n"
        f"description:\n{tool.description}\n"
        f"input schema:\n{schema}\n"
        "</tool>"
    )


@dataclass
class ToolReviewer:
    layer: ModelLayer
    prompt: Callable[[], Prompt]

    def __post_init__(self) -> None:
        self._caller = StructuredCaller(
            self.layer,
            role=Role.UTILITY,
            strict=True,
            span_name="mcp_review.model_call",
            tracer_name="lanyard.mcp",
        )

    async def review(
        self, tools: list[ToolRow], connection_name: str
    ) -> tuple[dict[str, ToolVerdict], str | None]:
        prompt = self.prompt()
        content = [
            {
                "type": "text",
                "text": (
                    f"Review these {len(tools)} tools from the server '{connection_name}'. "
                    "Answer for each, by its exact name.\n\n"
                    + "\n\n".join(tool_block(t, connection_name) for t in tools)
                ),
            }
        ]
        answer = await self._caller.answer(
            system=prompt.text,
            content=content,
            schema=ReviewAnswer,
            purpose="mcp_review",
            prompt=prompt,
        )
        model = None
        if answer.message is not None:
            model = str(answer.message.response_metadata.get("model_name") or "") or None
        wanted = {t.name for t in tools}
        return {v.name: v for v in answer.value.tools if v.name in wanted}, model


class Prompts:
    """The current `lanyard/mcp/review` by label, or the git source before it is published."""

    def __init__(self, loader: PromptLoader) -> None:
        self.loader = loader

    def __call__(self) -> Prompt:
        try:
            return self.loader.get(PROMPT)
        except PromptError:
            log.warning("MCP review prompt not published; using the git source")
            return self.loader.from_sources(PROMPT)


@dataclass
class McpReviews:
    """`mcp.review.requested`: review the connection's pending tools, store suggestions."""

    db: Database
    reviewer: ToolReviewer
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, McpReviewRequestedEnvelope):
            raise PermanentError(f"MCP review consumer got {envelope.type.value}")
        await self.review(
            envelope.tenant_id, envelope.payload.connection_id, envelope.payload.tool_ids
        )

    async def review(self, tenant: str, connection_id: uuid.UUID, tool_ids: list[uuid.UUID]) -> int:
        async with self.db.transaction(tenant) as conn:
            try:
                connection = await registry.load_connection(conn, connection_id)
            except registry.ConnectionNotFound:
                log.info("MCP review: the connection is gone")
                return 0
            tools = [
                t
                for t in await registry.load_tools(conn, connection_id)
                if t.review_status in ("pending", "failed")
                and t.state != "removed"
                and (not tool_ids or t.id in set(tool_ids))
            ]
        done = 0
        with tracer("lanyard.mcp").start_as_current_span(
            "mcp.review",
            attributes={"lanyard.mcp.connection": connection.name, "lanyard.mcp.tools": len(tools)},
        ) as span:
            for start in range(0, len(tools), BATCH):
                batch = tools[start : start + BATCH]
                try:
                    verdicts, model = await self.reviewer.review(batch, connection.name)
                except Exception as error:
                    log.warning("MCP review failed", extra={"error": type(error).__name__})
                    await self._failed(tenant, batch, error)
                    continue
                now = self.clock()
                async with self.db.transaction(tenant) as conn:
                    for tool in batch:
                        suggestion = guard(tool, verdicts.get(tool.name), model=model, now=now)
                        done += await _store(conn, tool, suggestion)
            set_attributes(span, {"lanyard.mcp.reviewed": done})
        return done

    async def _failed(self, tenant: str, tools: list[ToolRow], error: Exception) -> None:
        now = self.clock()
        async with self.db.transaction(tenant) as conn:
            for tool in tools:
                await conn.execute(
                    text(
                        """
                        UPDATE mcp_tools
                           SET review_status = 'failed', review_error = :error,
                               review = CAST(:review AS jsonb), updated_at = now()
                         WHERE id = :id AND contract_sha256 = :sha
                        """
                    ),
                    {
                        "id": tool.id,
                        "sha": tool.contract_sha256,
                        "error": f"The AI review could not run ({type(error).__name__}).",
                        "review": guard(tool, None, model=None, now=now).model_dump_json(),
                    },
                )


async def _store(conn: Any, tool: ToolRow, suggestion: McpToolSuggestion) -> int:
    """Only for the contract that was reviewed: a tool that changed meanwhile waits for its own
    review."""
    result = await conn.execute(
        text(
            """
            UPDATE mcp_tools
               SET review = CAST(:review AS jsonb), review_status = 'done', review_error = NULL,
                   updated_at = now()
             WHERE id = :id AND contract_sha256 = :sha
            """
        ),
        {"id": tool.id, "sha": tool.contract_sha256, "review": suggestion.model_dump_json()},
    )
    return int(result.rowcount or 0)


def build_reviews(db: Database, layer: ModelLayer, prompts_dir: Any) -> McpReviews:
    prompts = Prompts(PromptLoader.for_dir(prompts_dir))
    prompts()  # a missing or broken prompt fails at start-up
    return McpReviews(db, ToolReviewer(layer=layer, prompt=prompts))


__all__ = [
    "PROMPT",
    "QUEUE",
    "InputSuggestion",
    "McpReviews",
    "ReviewAnswer",
    "ToolReviewer",
    "ToolVerdict",
    "build_reviews",
    "guard",
    "name_words",
    "steering",
    "write_signals",
]
