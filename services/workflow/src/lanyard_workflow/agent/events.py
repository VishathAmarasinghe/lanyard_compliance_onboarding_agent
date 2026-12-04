"""The case agent's saved run trail (SPEC-33, ADR-0052).

    trail = RunTrail(db, facts, run_id=..., settings=...)
    token = RUN_TRAIL.set(trail)
    await trail.start(pass_number)
    ... the harness runs; `RunEventsMiddleware` writes thoughts, notes and tool steps ...
    RUN_TRAIL.reset(token)

Every agent run in a checking pass writes its trail to `agent_run_events`, whether or not anyone
is watching and whatever the display setting: it is the case's record of how the agent worked,
and the only place its thoughts are kept.

- Each event is written on its own short transaction with `pg_notify('lanyard_agent_run_changed')`
  (IDs only), as the knowledge test agent's steps are, so the trail shows while the run goes on.
- A failed write is logged and counted, and the run carries on: the trail never changes the
  run's result.
- Thoughts, notes and plans are masked at the source (rule 12) and cleaned to plain text: no
  Markdown, no links (URLs lose their scheme). They are the agent's own words and may quote a
  document (rule 14).
- A tool step's label comes from a fixed template plus the tool's name and short arguments,
  never the tool's raw result.
- Outside a checking pass (evaluation, graph export) no trail is set and nothing is written.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
    ToolCallRequest,
)
from langchain.agents.middleware.types import ExtendedModelResponse
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.types import Command
from lanyard_agent_tools import CaseFacts, RunRecorder
from lanyard_contracts.agent_run import (
    AGENT_RUN_CHANGED_CHANNEL,
    AgentRunChanged,
    AgentRunEventKind,
    ChecklistState,
    EndPayload,
    GatePayload,
    ProposalPayload,
    StartPayload,
    ToolOutcome,
    TrailItem,
    TrailReason,
    VerifierEndPayload,
    VerifierItemPayload,
    VerifierStartPayload,
)
from lanyard_contracts.documents import CheckOutcome
from lanyard_contracts.proposal import ProposedRoute
from lanyard_tool_registry import ToolContext
from lanyard_workflow.agent.checklist import changed_states, checklist_states
from py_common.db import Database
from py_common.llm.content import message_parts
from py_common.masking import mask
from py_common.telemetry import metrics as m
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

log = logging.getLogger(__name__)

MAX_IDS = 20
QUERY_CHARS = 120

K = AgentRunEventKind

# ------------------------------------------------------------------------- plain text and labels

_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)\s]*)\)")
_SCHEME = re.compile(r"\b(?:https?|ftp|mailto|javascript|data):/{0,2}", re.IGNORECASE)
_MARKUP = re.compile(r"(\*\*|__|`{1,3}|~~)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6}|>+|[-*+]\s(?=\S))\s*", re.MULTILINE)
_HTML = re.compile(r"<[^>]{1,200}>")


def plain_text(value: str, limit: int) -> str:
    """Masked plain text: no Markdown, no HTML, no links (a URL keeps its words, loses its
    scheme), whitespace tidied, cut to `limit` characters."""
    out = _LINK.sub(lambda match: f"{match.group(1)} {match.group(2)}".strip(), value)
    out = _HTML.sub(" ", out)
    out = _MARKUP.sub("", out)
    out = _HEADING.sub("", out)
    out = _SCHEME.sub("", out)
    out = mask(out)
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


TOOL_LABELS: dict[str, str] = {
    "list_attachments": "Looking at the files",
    "get_client_rules": "Looking at the rules",
    "read_document": "Reading",
    "check_passport_mrz": "Checking MRZ",
    "validate_nic": "Checking the NIC",
    "check_dates": "Checking dates",
    "compare_names": "Comparing names",
    "compare_fields": "Comparing details",
    "check_university": "Checking the university",
    "search_policy": "Searching policy",
    "find_past_placement": "Looking up past placements",
    "resolve_client": "Matching the client",
    "resolve_institution": "Matching the university",
    "draft_email": "Drafting the request",
    "request_human_review": "Asking for review",
    "propose_route": "Proposing",
    "check_public_holiday": "Checking public holidays",
}


def _clip(value: str, limit: int = 200) -> str:
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def tool_label(name: str, args: dict[str, Any]) -> str:
    """A fixed template plus short, masked arguments; never the tool's result."""
    base = TOOL_LABELS.get(name) or f"Using {name.replace('_', ' ')}"
    if name == "search_policy":
        query = args.get("query")
        if isinstance(query, str) and query.strip():
            return _clip(f"{base}: {mask(query.strip())[:QUERY_CHARS]}")
    if name == "read_document":
        target = str(args.get("document_id") or "")
        return "Reading the email" if target.startswith("email:") else "Reading a document"
    return _clip(base)


def _reading_label(recorder: RunRecorder, facts: CaseFacts, document_id: str) -> str | None:
    """`Reading passport`, from the reading's own document types (after the call), or from
    what an earlier pass read from the same file."""
    raw = document_id.removeprefix("email:")
    try:
        key = uuid.UUID(raw)
    except ValueError:
        return None
    reading = recorder.readings.get(key)
    if reading is not None:
        extractions = [d.extraction for d in reading.documents]
    else:
        extractions = list(facts.stored_extractions.get(key, ()))
        extractions += [
            e
            for d, f in recorder.document_file.items()
            if f == key
            for e in [recorder.extractions[d]]
            if d in recorder.extractions
        ]
    kinds = [str(e.data.document_type.value).replace("_", " ") for e in extractions]
    if not kinds:
        return None
    unique = list(dict.fromkeys(kinds))
    return _clip("Reading " + ", ".join(unique))


# ---------------------------------------------------------------------------------- the writer


@dataclass
class _Snapshot:
    chunks: frozenset[str]
    checks: frozenset[str]
    drafts: frozenset[str]
    no_rule: int
    rejections: int

    @classmethod
    def of(cls, recorder: RunRecorder | None) -> _Snapshot:
        if recorder is None:
            return cls(frozenset(), frozenset(), frozenset(), 0, 0)
        return cls(
            frozenset(recorder.chunks),
            frozenset(recorder.checks),
            frozenset(recorder.drafts),
            len(recorder.no_rule_found),
            len(recorder.rejections),
        )


@dataclass
class RunTrail:
    """Writes one run's trail. Never raises into the run."""

    db: Database
    facts: CaseFacts
    run_id: uuid.UUID
    max_events: int = 400
    max_chars: int = 2000
    seq: int = 0
    model_calls: int = 0
    written: int = 0
    truncated: bool = False
    planned: bool = False
    checklist: dict[str, ChecklistState] = field(default_factory=dict)

    @property
    def tenant_id(self) -> str:
        return self.facts.tenant_id

    # ---------------------------------------------------------------------- low level

    async def _notify(self, conn: AsyncConnection, last_seq: int) -> None:
        payload = AgentRunChanged(
            tenant_id=self.tenant_id,
            run_id=self.run_id,
            case_id=self.facts.case_id,
            client_id=self.facts.client_id,
            last_seq=last_seq,
        ).model_dump_json()
        await conn.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": AGENT_RUN_CHANGED_CHANNEL, "payload": payload},
        )

    def _next_seq(self, *, essential: bool = False) -> int | None:
        """The next seq, or None past the cap (one truncation event is written then).
        `essential` events (proposal, gate, end) are always written."""
        if not essential and self.written >= self.max_events:
            return None
        seq, self.seq = self.seq, self.seq + 1
        self.written += 1
        return seq

    async def _insert(
        self, kind: AgentRunEventKind, *, essential: bool = False, **cols: Any
    ) -> int | None:
        seq = self._next_seq(essential=essential)
        if seq is None:
            if not self.truncated:
                self.truncated = True
                truncation = self.seq
                self.seq += 1
                await self._write(
                    truncation,
                    K.TRUNCATED,
                    {"label": f"More than {self.max_events} steps; the rest are not shown"},
                )
            return None
        await self._write(seq, kind, cols)
        return seq

    async def _write(self, seq: int, kind: AgentRunEventKind, cols: dict[str, Any]) -> None:
        payload = cols.get("payload")
        try:
            async with self.db.transaction(self.tenant_id) as conn:
                await conn.execute(
                    text(
                        """
                        INSERT INTO agent_run_events (
                            run_id, seq, tenant_id, case_id, client_id, kind, model_call_seq,
                            label, text, tool, outcome, duration_ms, ids, requirement_id, state,
                            payload)
                        VALUES (:run, :seq, :tenant, :case, :client, :kind, :mc, :label, :text,
                                :tool, :outcome, :duration, CAST(:ids AS jsonb), :rid, :state,
                                CAST(:payload AS jsonb))
                        ON CONFLICT (run_id, seq) DO NOTHING
                        """
                    ),
                    {
                        "run": self.run_id,
                        "seq": seq,
                        "tenant": self.tenant_id,
                        "case": self.facts.case_id,
                        "client": self.facts.client_id,
                        "kind": kind.value,
                        "mc": cols.get("model_call_seq"),
                        "label": _clip(cols["label"]) if cols.get("label") else None,
                        "text": cols.get("text"),
                        "tool": cols.get("tool"),
                        "outcome": cols.get("outcome"),
                        "duration": cols.get("duration_ms"),
                        "ids": json.dumps(list(cols.get("ids") or [])[:MAX_IDS]),
                        "rid": cols.get("requirement_id"),
                        "state": cols.get("state"),
                        "payload": json.dumps(payload) if payload is not None else None,
                    },
                )
                await self._notify(conn, seq)
        except Exception:
            self._failed(kind)

    async def _update(self, seq: int, **cols: Any) -> None:
        sets = ["updated_at = clock_timestamp()"]
        params: dict[str, Any] = {"run": self.run_id, "seq": seq}
        for name, value in cols.items():
            if name == "ids":
                sets.append("ids = CAST(:ids AS jsonb)")
                params["ids"] = json.dumps(list(value or [])[:MAX_IDS])
            else:
                sets.append(f"{name} = :{name}")
                params[name] = _clip(value) if name == "label" and value else value
        try:
            async with self.db.transaction(self.tenant_id) as conn:
                await conn.execute(
                    text(
                        f"UPDATE agent_run_events SET {', '.join(sets)} "  # noqa: S608 - fixed names
                        "WHERE run_id = :run AND seq = :seq"
                    ),
                    params,
                )
                await self._notify(conn, seq)
        except Exception:
            self._failed(K.TOOL)

    def _failed(self, kind: AgentRunEventKind) -> None:
        log.warning("agent run event not written", extra={"kind": kind.value}, exc_info=True)
        m.agent_run_events_failed.add(1, {"kind": kind.value})

    # ---------------------------------------------------------------------- run events

    async def start(self, pass_number: int) -> None:
        """A re-run of the same pass (same run ID) replaces the earlier trail."""
        try:
            async with self.db.transaction(self.tenant_id) as conn:
                await conn.execute(
                    text("DELETE FROM agent_run_events WHERE run_id = :run"),
                    {"run": self.run_id},
                )
        except Exception:
            self._failed(K.START)
        payload = StartPayload(
            pass_number=max(1, pass_number),
            case_version=max(1, self.facts.case_version),
            required_items=[r.requirement_id for r in self.facts.requirements],
        )
        await self._insert(
            K.START,
            essential=True,
            label=f"Pass {max(1, pass_number)}",
            payload=payload.model_dump(mode="json"),
        )
        # Every required item, with its title and its state from earlier passes' readings, so
        # the checklist shows titles from the start and later writes are only the changes.
        try:
            initial = checklist_states(RunRecorder(), self.facts)
        except Exception:
            log.warning("checklist not worked out", exc_info=True)
            initial = {}
        for req in self.facts.requirements:
            state = initial.get(req.requirement_id, ChecklistState.NOT_STARTED)
            self.checklist[req.requirement_id] = state
            await self._insert(
                K.CHECKLIST,
                label=req.requirement.title,
                requirement_id=req.requirement_id,
                state=state.value,
            )

    def next_model_call(self) -> int:
        seq = self.model_calls
        self.model_calls += 1
        return seq

    async def model_response(self, message: AIMessage, model_call_seq: int) -> None:
        parts = message_parts(message)
        note = parts.visible_text
        if note:
            kind = K.NOTE if self.planned else K.PLAN
            self.planned = True
            await self._insert(
                kind,
                model_call_seq=model_call_seq,
                label="Plan" if kind is K.PLAN else "Note",
                text=plain_text(note, self.max_chars),
            )
        if parts.reasoning_text:
            await self._insert(
                K.THOUGHT,
                model_call_seq=model_call_seq,
                label="Thought",
                text=plain_text(parts.reasoning_text, self.max_chars),
            )

    async def tool_started(
        self, name: str, args: dict[str, Any], model_call_seq: int
    ) -> int | None:
        return await self._insert(
            K.TOOL,
            model_call_seq=model_call_seq,
            label=tool_label(name, args),
            tool=name,
            outcome=ToolOutcome.RUNNING.value,
        )

    async def tool_finished(
        self,
        seq: int | None,
        *,
        name: str,
        args: dict[str, Any],
        recorder: RunRecorder | None,
        before: _Snapshot,
        failed: bool,
        duration_ms: int,
    ) -> None:
        after = _Snapshot.of(recorder)
        ids = sorted(after.chunks - before.chunks) + sorted(after.checks - before.checks)
        ids += sorted(after.drafts - before.drafts)
        outcome = ToolOutcome.OK
        if failed:
            outcome = ToolOutcome.FAILED
        elif after.no_rule > before.no_rule:
            outcome = ToolOutcome.NO_RULE_FOUND
        elif recorder is not None and any(
            recorder.checks[c].outcome is CheckOutcome.FAIL for c in after.checks - before.checks
        ):
            outcome = ToolOutcome.WARNING
        if seq is not None:
            cols: dict[str, Any] = {
                "outcome": outcome.value,
                "duration_ms": max(0, duration_ms),
                "ids": ids,
            }
            if name == "read_document" and recorder is not None:
                label = _reading_label(recorder, self.facts, str(args.get("document_id") or ""))
                if label:
                    cols["label"] = label
            await self._update(seq, **cols)
        if recorder is not None and after.rejections > before.rejections:
            await self.rejected(recorder.rejections[-1])
        if recorder is not None:
            await self.update_checklist(recorder)

    async def update_checklist(self, recorder: RunRecorder) -> None:
        try:
            states = checklist_states(recorder, self.facts)
        except Exception:
            log.warning("checklist not worked out", exc_info=True)
            return
        moved = changed_states(self.checklist, states)
        self.checklist.update(moved)
        for requirement_id, state in moved.items():
            title = next(
                (
                    r.requirement.title
                    for r in self.facts.requirements
                    if r.requirement_id == requirement_id
                ),
                requirement_id,
            )
            await self._insert(
                K.CHECKLIST, label=title, requirement_id=requirement_id, state=state.value
            )

    async def rejected(self, problems: list[str]) -> None:
        await self._insert(
            K.REJECTED,
            label="The proposal was sent back to fix",
            payload={"problems": [_clip(mask(p), 500) for p in problems[:10]]},
        )

    async def repair(self, message: str) -> None:
        await self._insert(
            K.REPAIR,
            label="Asked the agent to fix its proposal",
            text=plain_text(message, self.max_chars),
        )

    async def proposal(self, proposal: ProposedRoute, drafts: int) -> None:
        payload = ProposalPayload(
            route=proposal.route,
            items=[
                TrailItem(requirement_id=i.requirement_id, status=i.status) for i in proposal.items
            ],
            reasons=[
                TrailReason(
                    code=r.code,
                    text=_clip(mask(r.text), 2000),
                    citations=[c[:200] for c in r.citations][:20],
                )
                for r in proposal.reasons
            ],
            drafts=drafts,
        )
        await self._insert(
            K.PROPOSAL,
            essential=True,
            label="Proposal",
            payload=payload.model_dump(mode="json"),
        )

    async def end(
        self,
        *,
        outcome: str,
        model_calls: int,
        tool_calls: int,
        cost_usd: Decimal,
        duration_ms: int,
        degraded: bool,
        fallback_used: bool,
        budget_hit: str | None,
        repairs: int,
    ) -> None:
        payload = EndPayload(
            outcome=outcome,  # type: ignore[arg-type]
            model_calls=model_calls,
            tool_calls=tool_calls,
            cost_usd=str(cost_usd.quantize(Decimal("0.000001"))),
            duration_ms=max(0, duration_ms),
            degraded=degraded,
            fallback_used=fallback_used,
            budget_hit=_clip(budget_hit) if budget_hit else None,
            repairs=repairs,
        )
        await self._insert(
            K.END, essential=True, label="Run ended", payload=payload.model_dump(mode="json")
        )

    # ----------------------------------------------------------------- the second check

    async def verifier_start(self, payload: VerifierStartPayload) -> None:
        """The second check before Ready begins (SPEC-34), after the agent's own `end`."""
        await self._insert(
            K.VERIFIER_START, label="Second check", payload=payload.model_dump(mode="json")
        )

    async def verifier_thought(self, reasoning: str) -> None:
        """The verifier's reasoning summary: the model's own words, masked plain text."""
        text_ = plain_text(reasoning, self.max_chars)
        if text_:
            await self._insert(K.VERIFIER_THOUGHT, label="Second check: thought", text=text_)

    async def verifier_item(self, payload: VerifierItemPayload) -> None:
        if payload.problem:
            payload = payload.model_copy(
                update={"problem": plain_text(payload.problem, min(self.max_chars, 2000))}
            )
        await self._insert(
            K.VERIFIER_ITEM,
            label="Objection" if payload.objection else "No objection",
            requirement_id=payload.requirement_id,
            ids=payload.citations,
            payload=payload.model_dump(mode="json"),
        )

    async def verifier_end(self, payload: VerifierEndPayload) -> None:
        await self._insert(
            K.VERIFIER_END,
            essential=True,
            label="Second check ended",
            payload=payload.model_dump(mode="json"),
        )


RUN_TRAIL: ContextVar[RunTrail | None] = ContextVar("lanyard_agent_run_trail", default=None)


async def write_gate_event(
    conn: AsyncConnection, *, run_id: uuid.UUID | None, payload: GatePayload
) -> None:
    """The gate's verdict, in the gate's own transaction (it commits with the decision)."""
    if run_id is None:
        return
    row = (
        await conn.execute(
            text(
                "SELECT tenant_id, case_id, client_id, max(seq) AS last FROM agent_run_events "
                "WHERE run_id = :run GROUP BY tenant_id, case_id, client_id"
            ),
            {"run": run_id},
        )
    ).first()
    if row is None:  # the run kept no trail (before SPEC-33, or the stub checker)
        return
    seq = int(row.last) + 1
    await conn.execute(
        text(
            """
            INSERT INTO agent_run_events (run_id, seq, tenant_id, case_id, client_id, kind,
                                          label, payload)
            VALUES (:run, :seq, :tenant, :case, :client, 'gate', 'Gate', CAST(:payload AS jsonb))
            ON CONFLICT (run_id, seq) DO NOTHING
            """
        ),
        {
            "run": run_id,
            "seq": seq,
            "tenant": row.tenant_id,
            "case": row.case_id,
            "client": row.client_id,
            "payload": payload.model_dump_json(),
        },
    )
    message = AgentRunChanged(
        tenant_id=row.tenant_id,
        run_id=run_id,
        case_id=row.case_id,
        client_id=row.client_id,
        last_seq=seq,
    ).model_dump_json()
    await conn.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {"channel": AGENT_RUN_CHANGED_CHANNEL, "payload": message},
    )


# ---------------------------------------------------------------------------------- middleware


def _ai_message(response: Any) -> AIMessage | None:
    if isinstance(response, AIMessage):
        return response
    if isinstance(response, ExtendedModelResponse):
        response = response.model_response
    if isinstance(response, ModelResponse):
        for message in reversed(response.result):
            if isinstance(message, AIMessage):
                return message
    return None


def _recorder(runtime: Any) -> RunRecorder | None:
    ctx = getattr(runtime, "context", None)
    if isinstance(ctx, ToolContext) and isinstance(ctx.run, RunRecorder):
        return ctx.run
    return None


class RunEventsMiddleware(AgentMiddleware[AgentState[Any], Any, Any]):
    """Writes the run's thoughts, notes and tool steps to its trail (SPEC-33). Sits just inside
    `ActivityStepsMiddleware`, so retries and fallbacks count as one model call or one step. A
    no-op outside a checking pass (no `RUN_TRAIL`)."""

    def __init__(self) -> None:
        super().__init__()
        self.tools = []
        self._last_call = 0

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[Any]],
    ) -> Any:
        trail = RUN_TRAIL.get()
        if trail is None:
            return await handler(request)
        response = await handler(request)
        call = trail.next_model_call()
        self._last_call = call
        message = _ai_message(response)
        if message is not None:
            try:
                await trail.model_response(message, call)
            except Exception:
                trail._failed(K.THOUGHT)
        return response

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        trail = RUN_TRAIL.get()
        if trail is None:
            return await handler(request)
        name = str(request.tool_call["name"])
        args = dict(request.tool_call.get("args") or {})
        recorder = _recorder(request.runtime)
        before = _Snapshot.of(recorder)
        seq = await trail.tool_started(name, args, self._last_call)
        started = time.monotonic()
        try:
            result = await handler(request)
        except BaseException:
            await trail.tool_finished(
                seq,
                name=name,
                args=args,
                recorder=recorder,
                before=before,
                failed=True,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            raise
        failed = isinstance(result, ToolMessage) and result.status == "error"
        await trail.tool_finished(
            seq,
            name=name,
            args=args,
            recorder=recorder,
            before=before,
            failed=failed,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return result


__all__ = [
    "RUN_TRAIL",
    "RunEventsMiddleware",
    "RunTrail",
    "plain_text",
    "tool_label",
    "write_gate_event",
]
