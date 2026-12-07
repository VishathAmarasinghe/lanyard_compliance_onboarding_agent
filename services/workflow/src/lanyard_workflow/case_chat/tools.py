"""The copilot's tools (SPEC-35 sections 3 and 4).

Every tool gets the case from the runtime context (`ToolRuntime[CopilotContext]`), which the
consumer builds from the stored turn: no tool takes a case ID, and nothing the model writes can
point a tool at another case (rule 14). Results go back to the model as tagged data; the tags
are what an answer cites (`chat.citations`).

Read tools: `get_case_overview`, `get_run_trail`, `get_document_values`, `search_policy`,
`get_rules_for_context`, `read_passage`, `what_if`.

Proposal tools (`propose_*`) write one `knowledge_chat_actions` row each and change nothing on
the case. Each validates the action against the case and the asker's role first
(`case_chat.actions`) and answers either "card shown" or the plain reason it cannot be
proposed. The person's Confirm, in the API, is the only way a card runs (rule 8, ASI09).
"""

# No `from __future__ import annotations` here: LangChain finds the injected `runtime`
# argument from each tool's evaluated type hints, which string annotations would hide.
import functools
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool
from lanyard_contracts.case_chat import (
    CaseAction,
    CaseChatStepKind,
    CaseCitation,
    CaseCitationKind,
    DecideMessageCard,
    DecideReasonCard,
    RtwCheckCard,
)
from lanyard_contracts.common import DocumentType
from lanyard_contracts.review import (
    ApprovalDecision,
    ApprovalVerdict,
    AskForMore,
    AssignPlacement,
    CorrectField,
    EmailEdit,
    FieldCorrection,
    ReasonVerdict,
    RejectCase,
    ReopenCase,
    RescanCase,
    RescanDocument,
    RescanMode,
    RunClientAction,
    SetDocumentType,
    Withdraw,
)
from py_common.db import Database
from py_common.masking import mask
from py_common.telemetry import set_io, tool_span
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text

from lanyard_workflow.agent.facts import load_requirements
from lanyard_workflow.case_chat import actions as rules
from lanyard_workflow.case_chat.case_data import CaseSnapshot, load_readings, load_trail
from lanyard_workflow.case_chat.store import CaseTurn, CaseTurnWriter, NewCard
from lanyard_workflow.case_chat.whatif import compare
from lanyard_workflow.chat.policy import PolicyScope, PolicyState, PolicyToolkit

TAG_LETTERS = "PRCDTQIW"
"""P policy passage, R rule, C check, D document value, T trail step, Q reason, I required item,
W what-if result."""


# ------------------------------------------------------------------------------------ state


@dataclass(frozen=True)
class Fact:
    """Something a tool showed the model under a tag: its text and how the person sees it."""

    text: str
    citation: CaseCitation


@dataclass
class CopilotState(PolicyState):
    """What one turn found: tagged facts (and the shared policy state), tool calls, cards."""

    facts: dict[str, Fact] = field(default_factory=dict)
    tool_calls: int = 0
    cards: list[uuid.UUID] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    keys: dict[str, str] = field(default_factory=dict)
    """A stable key per fact (for example `check:<id>`), so a fact shown twice keeps its tag."""

    def tag(self, letter: str, key: str, text_out: str, citation: CaseCitation) -> str:
        found = self.keys.get(key)
        if found is not None:
            return found
        count = sum(1 for t in self.facts if t.startswith(letter)) + 1
        tag = f"{letter}{count}"
        self.facts[tag] = Fact(text_out, citation)
        self.keys[key] = tag
        return tag

    def sources(self) -> dict[str, str]:
        return {**super().sources(), **{tag: f.text for tag, f in self.facts.items()}}


@dataclass(frozen=True)
class CopilotSettingsView:
    max_proposals: int
    action_ttl_s: int


@dataclass(frozen=True)
class CopilotContext:
    """The runtime context of one turn (LangChain `context_schema`): who asked, about which
    case, and the turn's state and writers. Built by the server from the stored turn."""

    turn: CaseTurn
    snapshot: CaseSnapshot
    state: CopilotState
    writer: CaseTurnWriter
    policy: PolicyToolkit
    db: Database
    settings: CopilotSettingsView
    clock: Callable[[], datetime]

    def case_scope(self) -> PolicyScope:
        snap = self.snapshot
        return PolicyScope(
            tenant_id=snap.tenant_id,
            client_id=snap.client_id,
            client_name=snap.client_name,
            country=snap.country,
            contract_type=snap.contract_type,
            as_of=snap.start_date or self.clock().date(),
            client_version=snap.rule_set_version,
            opened_at=snap.opened_at,
        )


Runtime = ToolRuntime[CopilotContext]


def _ctx(runtime: Runtime) -> CopilotContext:
    context = runtime.context
    if not isinstance(context, CopilotContext):  # pragma: no cover - wiring error
        raise RuntimeError("the copilot's tools need a CopilotContext")
    context.state.tool_calls += 1
    return context


def _data(tag: str, payload: Any, footer: str) -> str:
    return (
        f'<{tag} type="untrusted-data">\n'
        + json.dumps(payload, ensure_ascii=False, indent=1, default=str)
        + f"\n</{tag}>\n{footer}"
    )


def _words(value: str | None) -> str:
    return (value or "").replace("_", " ")


# ------------------------------------------------------------------------------- read tools


class NoArguments(BaseModel):
    pass


async def get_case_overview(runtime: Runtime) -> str:
    ctx = _ctx(runtime)
    snap, state = ctx.snapshot, ctx.state
    reasons = []
    for index, reason in enumerate(snap.reasons):
        tag = state.tag(
            "Q",
            f"reason:{index}",
            f"{reason.code}: {reason.text}",
            CaseCitation(
                kind=CaseCitationKind.REASON,
                label=f"Reason {index + 1}: {reason.code}"[:200],
                detail=mask(reason.text)[:2000],
            ),
        )
        reasons.append(
            {
                "tag": tag,
                "number": index + 1,
                "reason_index": index,
                "code": reason.code,
                "text": mask(reason.text),
                "cites": list(reason.citations),
            }
        )
    items = []
    for item in snap.items:
        title = snap.item_titles.get(item.requirement_id, _words(item.requirement_id))
        tag = state.tag(
            "I",
            f"item:{item.requirement_id}",
            f"{title}: {item.status.value}",
            CaseCitation(
                kind=CaseCitationKind.RULE,
                label=f"Required item: {title}"[:200],
                detail=f"Status: {_words(item.status.value)}",
            ),
        )
        items.append(
            {
                "tag": tag,
                "requirement_id": item.requirement_id,
                "title": title,
                "status": item.status.value,
            }
        )
    overview = {
        "case": snap.case_id,
        "state": snap.state,
        "route": snap.final_route,
        "priority": snap.priority,
        "triage": snap.triage,
        "security_freeze": snap.security_flag,
        "closed_reason": snap.closed_reason,
        "placement": {
            "client": snap.client_name,
            "role": snap.role,
            "contract_type": snap.contract_type,
            "country": snap.country,
            "start_date": snap.start_date,
        },
        "rule_set_version": snap.rule_set_version,
        "agent_runs": snap.agent_runs,
        "reasons": reasons,
        "required_items": items,
        "documents": [
            {
                "document_id": str(d.document_id),
                "type": d.document_type,
                "file": d.filename,
                "pages": list(d.pages),
            }
            for d in snap.documents
        ],
        "pending_messages": [
            {
                "approval_id": str(m.approval_id),
                "type": m.action_type,
                "purpose": m.email_purpose,
                "to": m.recipient,
                "subject": m.subject,
                "summary": m.summary,
            }
            for m in snap.pending_messages
        ],
        "you_may_propose": rules.available(snap, ctx.turn.role),
        "client_actions": [
            {"action_id": a.action_id, "label": a.label, "runs_on": a.trigger}
            for a in snap.client_actions
        ],
    }
    await ctx.writer.step(
        CaseChatStepKind.CASE,
        f"Looked at the case: {rules.STATE_WORDS.get(snap.state, snap.state)}, "
        f"{len(reasons)} reason{'s' if len(reasons) != 1 else ''}, "
        f"{len(snap.documents)} document{'s' if len(snap.documents) != 1 else ''}",
    )
    return _data(
        "case",
        overview,
        "Cite a reason as [Q1] and a required item as [I1]. `you_may_propose` lists the action "
        "kinds the person may take now.",
    )


class TrailArgs(BaseModel):
    run: Literal["latest", "previous"] = Field(
        default="latest",
        description="latest: the newest agent run; previous: the one before it (to compare).",
    )


TRAIL_KINDS = {"plan", "thought", "note", "tool", "checklist", "proposal", "gate", "end"}
TRAIL_KINDS |= {"verifier_end", "verifier_item", "rejected", "repair"}


async def get_run_trail(runtime: Runtime, run: str = "latest") -> str:
    ctx = _ctx(runtime)
    async with ctx.db.transaction(ctx.turn.tenant_id) as conn:
        trail = await load_trail(conn, ctx.snapshot.case_id, previous=run == "previous")
    if trail is None:
        await ctx.writer.step(CaseChatStepKind.TRAIL, f"No {run} agent run on this case")
        return f"There is no {run} agent run on this case."
    steps = []
    for step in trail.steps:
        if step.kind not in TRAIL_KINDS:
            continue
        summary = step.label or step.text or step.tool or step.kind
        if step.kind == "gate" and step.payload:
            summary = f"Gate: {step.payload.get('final_route') or step.payload.get('route')}"
        if step.kind == "end" and step.payload:
            summary = f"Run ended: {step.payload.get('outcome') or step.outcome or ''}"
        body = " · ".join(
            part
            for part in (
                summary,
                step.text if step.text and step.text != summary else None,
                f"outcome {step.outcome}" if step.outcome else None,
                f"item {step.requirement_id} {step.state}" if step.requirement_id else None,
            )
            if part
        )
        body = mask(body)[:600]
        tag = ctx.state.tag(
            "T",
            f"trail:{trail.run_id}:{step.seq}",
            body,
            CaseCitation(
                kind=CaseCitationKind.TRAIL,
                label=f"Agent step {step.seq}: {summary}"[:200],
                detail=body[:2000],
                run_id=trail.run_id,
                seq=step.seq,
            ),
        )
        steps.append({"tag": tag, "seq": step.seq, "kind": step.kind, "text": body})
    await ctx.writer.step(
        CaseChatStepKind.TRAIL,
        f"Read the {run} agent run's trail: {len(steps)} steps",
    )
    return _data(
        "trail",
        {"run": run, "started_at": trail.started_at, "steps": steps},
        "Cite a step as [T1]. Thoughts were masked when written.",
    )


class ValuesArgs(BaseModel):
    document_id: str | None = Field(
        default=None,
        description="One document's ID from get_case_overview; leave empty for every document.",
    )


async def get_document_values(runtime: Runtime, document_id: str | None = None) -> str:
    ctx = _ctx(runtime)
    if document_id is not None and ctx.snapshot.document(document_id) is None:
        return "That document is not on this case; use a document_id from get_case_overview."
    async with ctx.db.transaction(ctx.turn.tenant_id) as conn:
        readings = await load_readings(conn, ctx.snapshot, document_id)
    out = []
    for reading in readings:
        doc = reading.document
        fields = []
        for summary in reading.summary.fields:
            value = summary.value if summary.value is not None else None
            shown = "(hidden: personal)" if summary.sensitive else value
            line = (
                f"{doc.filename} {_words(summary.name)}: "
                f"{shown if shown is not None else summary.status} "
                f"(confidence {summary.confidence})"
            )
            quote = reading.quotes.get(summary.name)
            tag = ctx.state.tag(
                "D",
                f"value:{doc.document_id}:{summary.name}",
                line + (f' quote "{quote}"' if quote else ""),
                CaseCitation(
                    kind=CaseCitationKind.DOCUMENT,
                    label=f"{_words(doc.document_type).capitalize()}: {_words(summary.name)}"[:200],
                    detail=mask(str(shown if shown is not None else summary.status))[:2000],
                    document_id=doc.document_id,
                ),
            )
            checks = []
            for check in summary.checks:
                ctag = ctx.state.tag(
                    "C",
                    f"check:{check.check_id}",
                    f"{check.check} {check.outcome}: {check.detail or ''}",
                    CaseCitation(
                        kind=CaseCitationKind.CHECK,
                        label=f"Check {check.check}: {check.outcome}"[:200],
                        detail=check.detail[:2000] if check.detail else None,
                        document_id=doc.document_id,
                    ),
                )
                checks.append(
                    {
                        "tag": ctag,
                        "check": check.check,
                        "outcome": check.outcome,
                        "detail": check.detail,
                    }
                )
            fields.append(
                {
                    "tag": tag,
                    "field": summary.name,
                    "status": summary.status,
                    "value": shown,
                    "confidence": summary.confidence,
                    "evidence_quote": quote,
                    "checks": checks,
                }
            )
        out.append(
            {
                "document_id": str(doc.document_id),
                "type": doc.document_type,
                "file": doc.filename,
                "identities_detected": reading.summary.identities_detected,
                "security_flags": reading.summary.security_flags,
                "fields": fields,
            }
        )
    await ctx.writer.step(
        CaseChatStepKind.VALUES,
        f"Read the extracted values of {len(out)} document{'s' if len(out) != 1 else ''}",
    )
    if not out:
        return "Nothing has been read from this case's documents yet."
    return _data(
        "readings",
        out,
        "Cite a value as [D1] and a check as [C1]. Personal values are hidden on purpose.",
    )


class SearchArgs(BaseModel):
    query: str = Field(
        min_length=3,
        max_length=500,
        description="One short question about one item, by its title, abbreviations written out.",
    )
    client: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Leave empty to search this case's policies (its client, country, contract type "
            "and date). Give another client's name only when the person asks about that client."
        ),
    )


async def _client_scope(ctx: CopilotContext, name: str) -> PolicyScope | None:
    """Another client's policy scope, if the asker may see that client; None otherwise (the
    answer never tells whether a hidden client exists)."""
    async with ctx.db.transaction(ctx.turn.tenant_id) as conn:
        row = (
            await conn.execute(
                text(
                    """
                    SELECT c.id, c.name, c.country FROM clients c
                      JOIN users u ON u.id = :user AND u.active
                     WHERE (lower(c.name) = lower(:name) OR lower(c.id) = lower(:name))
                       AND (u.role IN ('admin', 'compliance_lead')
                            OR EXISTS (SELECT 1 FROM user_client_assignments a
                                        WHERE a.user_id = u.id AND a.client_id = c.id))
                     LIMIT 1
                    """
                ),
                {"user": ctx.turn.user_id, "name": name.strip()},
            )
        ).first()
    if row is None:
        return None
    return PolicyScope(
        tenant_id=ctx.turn.tenant_id,
        client_id=row.id,
        client_name=row.name,
        country=row.country,
        contract_type=None,
        as_of=ctx.clock().date(),
    )


async def _policy_step(ctx: CopilotContext, kind: str, label: str, detail: str | None) -> None:
    await ctx.writer.step(CaseChatStepKind(kind), label, detail)


async def search_policy(runtime: Runtime, query: str, client: str | None = None) -> str:
    ctx = _ctx(runtime)
    scope = ctx.case_scope()
    if client and client.strip().lower() not in {
        (ctx.snapshot.client_name or "").lower(),
        (ctx.snapshot.client_id or "").lower(),
    }:
        found = await _client_scope(ctx, client)
        if found is None:
            await ctx.writer.step(CaseChatStepKind.SEARCH, "No client by that name to search")
            return "No client by that name. Search this case's policies instead, or ask again."
        scope = found

    async def step(kind: str, label: str, detail: str | None) -> None:
        await _policy_step(ctx, kind, label, detail)

    return await ctx.policy.search(scope, ctx.state, step, query)


class RulesArgs(BaseModel):
    client: str | None = Field(
        default=None,
        max_length=200,
        description="Leave empty for this case's rules; another client's name only when asked.",
    )


async def get_rules_for_context(runtime: Runtime, client: str | None = None) -> str:
    ctx = _ctx(runtime)
    scope = ctx.case_scope()
    if client and client.strip().lower() not in {
        (ctx.snapshot.client_name or "").lower(),
        (ctx.snapshot.client_id or "").lower(),
    }:
        found = await _client_scope(ctx, client)
        if found is None:
            return "No client by that name."
        scope = found

    async def step(kind: str, label: str, detail: str | None) -> None:
        await _policy_step(ctx, kind, label, detail)

    return await ctx.policy.rules(scope, ctx.state, step)


class ReadArgs(BaseModel):
    tag: str = Field(pattern=r"^P\d{1,3}$", description="The tag of a passage you found, e.g. P2.")


async def read_passage(runtime: Runtime, tag: str) -> str:
    ctx = _ctx(runtime)

    async def step(kind: str, label: str, detail: str | None) -> None:
        await _policy_step(ctx, kind, label, detail)

    return await ctx.policy.read(ctx.case_scope(), ctx.state, step, tag)


class WhatIfArgs(BaseModel):
    start_date: date | None = Field(
        default=None, description="A different start date, for example 2027-01-15."
    )
    contract_type: Literal["contractor", "fixed_term", "permanent"] | None = Field(
        default=None, description="A different contract type."
    )


async def what_if(
    runtime: Runtime, start_date: date | None = None, contract_type: str | None = None
) -> str:
    ctx = _ctx(runtime)
    snap = ctx.snapshot
    if (start_date is None) == (contract_type is None):
        return "Change exactly one input: start_date or contract_type."
    if snap.client_id is None:
        return "This case has no client yet (triage), so its checks cannot be re-run."
    today = ctx.clock().date()
    async with ctx.db.transaction(ctx.turn.tenant_id) as conn:
        readings = await load_readings(conn, snap)
        as_of = snap.opened_at.date()
        now_reqs, _ = await load_requirements(
            conn,
            snap.client_id,
            snap.country or "",
            snap.contract_type,
            as_of,
            client_version=snap.rule_set_version,
            opened_at=snap.opened_at,
        )
        then_reqs = now_reqs
        if contract_type is not None:
            then_reqs, _ = await load_requirements(
                conn,
                snap.client_id,
                snap.country or "",
                contract_type,
                as_of,
                client_version=snap.rule_set_version,
                opened_at=snap.opened_at,
            )
    results = compare(
        readings,
        today=today,
        start_now=snap.start_date,
        start_then=start_date or snap.start_date,
        requirements_now=now_reqs,
        requirements_then=then_reqs,
    )
    change = (
        f"start date {start_date.isoformat()}"
        if start_date
        else f"contract type {_words(contract_type)}"
    )
    rows = []
    for item in results:
        before = item.today.outcome.value if item.today else "not run"
        after = item.hypothetical.outcome.value if item.hypothetical else "not run"
        detail = item.hypothetical.detail if item.hypothetical else None
        line = f"If the {change}: {item.document} {item.check} {before} -> {after}. {detail or ''}"
        tag = ctx.state.tag(
            "W",
            f"whatif:{change}:{item.document}:{item.check}",
            line,
            CaseCitation(
                kind=CaseCitationKind.WHAT_IF,
                label=f"Hypothetical ({change}): {item.check}"[:200],
                detail=mask(line)[:2000],
            ),
        )
        rows.append(
            {
                "tag": tag,
                "document": item.document,
                "check": item.check,
                "today": before,
                "hypothetical": after,
                "changed": item.changed,
                "detail": detail,
            }
        )
    changed = sum(1 for r in rows if r["changed"])
    await ctx.writer.step(
        CaseChatStepKind.WHAT_IF,
        f"Re-ran the date checks with the {change}: {changed} of {len(rows)} change",
        "Hypothetical: nothing on the case changed.",
    )
    if not rows:
        return "No date check applies to this case's readings."
    return _data(
        "what_if",
        {"hypothetical": True, "change": change, "results": rows},
        'This is hypothetical: start your answer with "If" and cite the results as [W1].',
    )


# --------------------------------------------------------------------------- proposal tools


class ProposalBase(BaseModel):
    summary: str = Field(
        min_length=3, max_length=160, description="One short line for the card, in plain words."
    )
    cites: list[str] = Field(
        default_factory=list,
        max_length=6,
        description="Tags of what led to it, for example ['Q2', 'C3'].",
    )


async def _propose(ctx: CopilotContext, action: CaseAction, summary: str, cites: list[str]) -> str:
    """Validate one action and store it as a card. Nothing on the case changes."""
    state = ctx.state
    if len(state.cards) >= ctx.settings.max_proposals:
        state.refused.append("limit")
        return (
            f"Not proposed: at most {ctx.settings.max_proposals} cards per question. Mention the "
            "rest in your answer instead."
        )
    fields_by_document: dict[str, set[str]] | None = None
    if isinstance(action, CorrectField):
        async with ctx.db.transaction(ctx.turn.tenant_id) as conn:
            readings = await load_readings(conn, ctx.snapshot, str(action.correction.document_id))
        fields_by_document = {
            str(r.document.document_id): {f.name for f in r.summary.fields} for r in readings
        }
    verdict = rules.check_action(
        ctx.snapshot, ctx.turn.role, action, fields_by_document=fields_by_document
    )
    if not verdict.allowed:
        state.refused.append(action.kind)
        await ctx.writer.step(
            CaseChatStepKind.PROPOSE, f"Could not propose {_words(action.kind)}", verdict.why
        )
        return f"Not proposed: {verdict.why} Tell the person why in your answer."
    card = NewCard(
        kind=action.kind,
        action=json.loads(action.model_dump_json()),
        summary=mask(summary)[:200],
        effects=tuple(e[:200] for e in verdict.effects[:8]),
        citations=tuple(t for t in cites if t in state.sources()),
        case_version=ctx.snapshot.version,
    )
    action_id = await ctx.writer.add_card(card, ttl_s=ctx.settings.action_ttl_s, now=ctx.clock())
    state.cards.append(action_id)
    await ctx.writer.step(CaseChatStepKind.PROPOSE, f"Proposed: {card.summary}")
    return (
        "Card shown to the person; it does nothing until they confirm it. Effects: "
        + " ".join(card.effects)
        + " In your answer, say in one sentence what the card does; do not claim it is done."
    )


def _invalid(error: ValidationError) -> str:
    errors = error.errors(include_url=False, include_input=False)
    message = errors[0]["msg"] if errors else "the action is not valid"
    return f"Not proposed: {message}."


class RescanCaseArgs(ProposalBase):
    mode: RescanMode = Field(
        description="recheck: keep the readings and run the checks again; reread: read every "
        "document again first."
    )
    reason: str = Field(min_length=3, max_length=500, description="Why, for the audit log.")


async def propose_rescan_case(
    runtime: Runtime, summary: str, mode: RescanMode, reason: str, cites: list[str] | None = None
) -> str:
    ctx = _ctx(runtime)
    return await _propose(ctx, RescanCase(mode=mode, reason=reason), summary, cites or [])


class RescanDocumentArgs(ProposalBase):
    document_id: str = Field(description="The document's ID from get_case_overview.")
    reason: str = Field(min_length=3, max_length=500, description="Why, for the audit log.")


async def propose_rescan_document(
    runtime: Runtime, summary: str, document_id: str, reason: str, cites: list[str] | None = None
) -> str:
    ctx = _ctx(runtime)
    try:
        action = RescanDocument(document_id=uuid.UUID(document_id), reason=reason)
    except (ValueError, ValidationError):
        return "Not proposed: use a document_id from get_case_overview."
    return await _propose(ctx, action, summary, cites or [])


class SetTypeArgs(ProposalBase):
    document_id: str = Field(description="The unknown document's ID from get_case_overview.")
    document_type: DocumentType = Field(description="What the document is.")


async def propose_set_document_type(
    runtime: Runtime,
    summary: str,
    document_id: str,
    document_type: DocumentType,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        action = SetDocumentType(document_id=uuid.UUID(document_id), document_type=document_type)
    except ValidationError as error:
        return _invalid(error)
    except ValueError:
        return "Not proposed: use a document_id from get_case_overview."
    return await _propose(ctx, action, summary, cites or [])


class CorrectionArgs(ProposalBase):
    document_id: str = Field(description="The document's ID from get_case_overview.")
    field_path: str = Field(
        max_length=200, description="The field's name from get_document_values, e.g. expiry_date."
    )
    new_value: str = Field(
        min_length=1, max_length=500, description="The value as the person stated it."
    )
    reason: str = Field(min_length=3, max_length=500, description="Why, for the audit log.")


async def propose_correction(
    runtime: Runtime,
    summary: str,
    document_id: str,
    field_path: str,
    new_value: str,
    reason: str,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        action = CorrectField(
            correction=FieldCorrection(
                document_id=uuid.UUID(document_id),
                field_path=field_path,
                new_value=new_value,
                reason=reason,
            )
        )
    except ValidationError as error:
        return _invalid(error)
    except ValueError:
        return "Not proposed: use a document_id from get_case_overview."
    return await _propose(ctx, action, summary, cites or [])


class ReasonDecisionArgs(ProposalBase):
    reason_index: int = Field(ge=0, description="The reason's reason_index from the overview.")
    reason_code: str = Field(description="The reason's code, e.g. POLICE_CLEARANCE_TOO_OLD.")
    decision: ReasonVerdict = Field(description="approve, edit or reject.")
    reject_reason_code: str | None = Field(
        default=None,
        description="Required to reject: DOC_NOT_ACCEPTED, DOC_EXPIRED, DOC_ILLEGIBLE, "
        "NAME_MISMATCH, DOB_MISMATCH, WRONG_PERSON, SUSPECTED_TAMPERING or OTHER.",
    )
    note: str | None = Field(default=None, max_length=1000, description="Required to edit.")


async def propose_reason_decision(
    runtime: Runtime,
    summary: str,
    reason_index: int,
    reason_code: str,
    decision: ReasonVerdict,
    reject_reason_code: str | None = None,
    note: str | None = None,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        action = DecideReasonCard(
            reason_code=reason_code,
            reason_index=reason_index,
            decision=decision,
            reject_reason_code=reject_reason_code,
            note=note,
        )
    except ValidationError as error:
        return _invalid(error)
    return await _propose(ctx, action, summary, cites or [])


class AskForMoreArgs(ProposalBase):
    requirement_ids: list[str] = Field(
        min_length=1, max_length=10, description="requirement_id values from required_items."
    )
    note: str | None = Field(default=None, max_length=1000, description="Points for the draft.")


async def propose_ask_for_more(
    runtime: Runtime,
    summary: str,
    requirement_ids: list[str],
    note: str | None = None,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        action = AskForMore(requirement_ids=requirement_ids, note=note)
    except ValidationError as error:
        return _invalid(error)
    return await _propose(ctx, action, summary, cites or [])


class OutcomeArgs(ProposalBase):
    outcome: Literal["withdraw", "reject"] = Field(
        description="withdraw: the candidate withdrew; reject: the case is rejected."
    )
    reason_code: str | None = Field(
        default=None, description="Required to reject, e.g. WRONG_PERSON."
    )
    note: str | None = Field(default=None, max_length=1000)


async def propose_case_outcome(
    runtime: Runtime,
    summary: str,
    outcome: str,
    reason_code: str | None = None,
    note: str | None = None,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        action: CaseAction
        if outcome == "reject":
            if not reason_code:
                return "Not proposed: a rejection needs a reason_code."
            action = RejectCase(reason_code=reason_code, note=note)
        else:
            action = Withdraw(note=note)
    except ValidationError as error:
        return _invalid(error)
    return await _propose(ctx, action, summary, cites or [])


class AssignArgs(ProposalBase):
    placement_id: str = Field(description="The placement's ID, as the person gave it.")


async def propose_assign_placement(
    runtime: Runtime, summary: str, placement_id: str, cites: list[str] | None = None
) -> str:
    ctx = _ctx(runtime)
    try:
        action = AssignPlacement(placement_id=uuid.UUID(placement_id))
    except ValueError:
        return "Not proposed: the placement ID is not valid."
    return await _propose(ctx, action, summary, cites or [])


class MessageArgs(ProposalBase):
    approval_id: str = Field(description="A pending message's approval_id from the overview.")
    decision: ApprovalVerdict = Field(description="approve, edit or reject.")
    subject: str | None = Field(default=None, max_length=998, description="Edit only.")
    body_text: str | None = Field(default=None, max_length=50_000, description="Edit only.")
    reject_reason_code: str | None = Field(default=None, description="Required to reject.")
    note: str | None = Field(default=None, max_length=1000)


async def propose_message_decision(
    runtime: Runtime,
    summary: str,
    approval_id: str,
    decision: ApprovalVerdict,
    subject: str | None = None,
    body_text: str | None = None,
    reject_reason_code: str | None = None,
    note: str | None = None,
    cites: list[str] | None = None,
) -> str:
    ctx = _ctx(runtime)
    try:
        edited = (
            EmailEdit(subject=subject or "", body_text=body_text or "")
            if decision is ApprovalVerdict.EDIT
            else None
        )
        action = DecideMessageCard(
            approval_id=uuid.UUID(approval_id),
            decision=ApprovalDecision(
                decision=decision,
                edited_email=edited,
                reject_reason_code=reject_reason_code
                if decision is ApprovalVerdict.REJECT
                else None,
                note=note,
            ),
        )
    except ValidationError as error:
        return _invalid(error)
    except ValueError:
        return "Not proposed: use an approval_id from get_case_overview."
    return await _propose(ctx, action, summary, cites or [])


async def propose_rtw_check(runtime: Runtime, summary: str, cites: list[str] | None = None) -> str:
    ctx = _ctx(runtime)
    return await _propose(ctx, RtwCheckCard(), summary, cites or [])


class ReopenArgs(ProposalBase):
    reason: str = Field(min_length=3, max_length=500, description="Why, for the audit log.")


async def propose_reopen(
    runtime: Runtime, summary: str, reason: str, cites: list[str] | None = None
) -> str:
    ctx = _ctx(runtime)
    return await _propose(ctx, ReopenCase(reason=reason), summary, cites or [])


class ClientActionArgs(ProposalBase):
    action_id: str = Field(
        min_length=1,
        max_length=63,
        description="One of client_actions[].action_id from get_case_overview.",
    )


async def propose_client_action(
    runtime: Runtime, summary: str, action_id: str, cites: list[str] | None = None
) -> str:
    ctx = _ctx(runtime)
    try:
        action = RunClientAction(action_id=action_id)
    except ValidationError as error:
        return _invalid(error)
    return await _propose(ctx, action, summary, cites or [])


# ------------------------------------------------------------------------------- the list

_PROPOSE_NOTE = (
    " Only when the person asked for this in their message. It shows a card; nothing happens "
    "until the person confirms it."
)

_TOOLS: tuple[tuple[Any, str, type[BaseModel], str], ...] = (
    (
        get_case_overview,
        "get_case_overview",
        NoArguments,
        "Get this case: state, route, placement, the review reasons (with reason_index), the "
        "required items with their status, documents (with document_id), pending messages and "
        "which actions the person may take now. Call it first.",
    ),
    (
        get_run_trail,
        "get_run_trail",
        TrailArgs,
        "Get what the agent did on its run: its notes, each tool step and outcome, the checklist, "
        "its proposal, the gate's verdict and the second check. Use 'previous' to compare runs.",
    ),
    (
        get_document_values,
        "get_document_values",
        ValuesArgs,
        "Get what was read from one document (or all): each field's value, status, confidence, "
        "evidence quote and the code checks on it. Personal values stay hidden.",
    ),
    (
        search_policy,
        "search_policy",
        SearchArgs,
        "Search the policy documents for one question. By default this case's policies; another "
        "client's only when the person names that client. Returns passages tagged P1, P2….",
    ),
    (
        get_rules_for_context,
        "get_rules_for_context",
        RulesArgs,
        "Get the structured rule checklist (country, agency and client layers) in force for this "
        "case, or for another client the person names. Lines are tagged R1, R2….",
    ),
    (
        read_passage,
        "read_passage",
        ReadArgs,
        "Read a passage you found (by its tag) with the passages around it.",
    ),
    (
        what_if,
        "what_if",
        WhatIfArgs,
        "Re-run this case's date checks with ONE changed input (start_date or contract_type) and "
        "compare with today's. Hypothetical: nothing on the case changes.",
    ),
    (
        propose_rescan_case,
        "propose_rescan_case",
        RescanCaseArgs,
        "Propose checking the whole case again: recheck keeps the readings, reread reads every "
        "document again." + _PROPOSE_NOTE,
    ),
    (
        propose_rescan_document,
        "propose_rescan_document",
        RescanDocumentArgs,
        "Propose reading one document again with its current type." + _PROPOSE_NOTE,
    ),
    (
        propose_set_document_type,
        "propose_set_document_type",
        SetTypeArgs,
        "Propose naming an unknown document's type, so it is read again with it." + _PROPOSE_NOTE,
    ),
    (
        propose_correction,
        "propose_correction",
        CorrectionArgs,
        "Propose correcting one extracted value to what the person said it is." + _PROPOSE_NOTE,
    ),
    (
        propose_reason_decision,
        "propose_reason_decision",
        ReasonDecisionArgs,
        "Suggest a decision (approve, edit or reject) on ONE review reason. It only fills that "
        "reason on the review form; the person decides and submits." + _PROPOSE_NOTE,
    ),
    (
        propose_ask_for_more,
        "propose_ask_for_more",
        AskForMoreArgs,
        "Propose asking the candidate for required items (a drafted email that waits for "
        "approval)." + _PROPOSE_NOTE,
    ),
    (
        propose_case_outcome,
        "propose_case_outcome",
        OutcomeArgs,
        "Propose closing the case: withdrawn, or rejected with a reason code." + _PROPOSE_NOTE,
    ),
    (
        propose_assign_placement,
        "propose_assign_placement",
        AssignArgs,
        "Propose the placement for a triage case." + _PROPOSE_NOTE,
    ),
    (
        propose_message_decision,
        "propose_message_decision",
        MessageArgs,
        "Propose approving, editing or rejecting ONE pending message of this case." + _PROPOSE_NOTE,
    ),
    (
        propose_rtw_check,
        "propose_rtw_check",
        ProposalBase,
        "Propose recording the official UK right-to-work check; the person types the method, "
        "reference and result themselves." + _PROPOSE_NOTE,
    ),
    (
        propose_reopen,
        "propose_reopen",
        ReopenArgs,
        "Propose reopening a closed case (admins only)." + _PROPOSE_NOTE,
    ),
    (
        propose_client_action,
        "propose_client_action",
        ClientActionArgs,
        "Propose running one of the client's hand-off actions on this case now (for example "
        "re-sending a ticket after the client's system was down). Its inputs come from the "
        "case, never from you." + _PROPOSE_NOTE,
    ),
)

READ_TOOLS = frozenset(name for _, name, _, _ in _TOOLS if not name.startswith("propose_"))
PROPOSAL_TOOLS = frozenset(name for _, name, _, _ in _TOOLS if name.startswith("propose_"))


def _traced(fn: Callable[..., Awaitable[str]], name: str) -> Callable[..., Awaitable[str]]:
    """Each call as an `execute_tool` span with its arguments and result (masked), so the
    turn's Langfuse trace shows every tool's input and output. `functools.wraps` keeps the
    signature and hints, so LangChain still injects `runtime`."""

    @functools.wraps(fn)
    async def call(*args: Any, **kwargs: Any) -> str:
        runtime = kwargs.get("runtime")
        context = getattr(runtime, "context", None)
        client = context.snapshot.client_id if isinstance(context, CopilotContext) else None
        arguments = {k: v for k, v in kwargs.items() if k != "runtime"}
        with tool_span(name, version="copilot", arguments=arguments, client_id=client) as span:
            result = await fn(*args, **kwargs)
            set_io(span, output=mask(result)[:20_000])
            return result

    return call


def copilot_tools() -> list[BaseTool]:
    """Every tool, built once; the case and the turn come from the runtime context.

    A tool with no arguments gets no explicit `args_schema`: in langchain-core 1.8, an empty
    schema drops the injected `runtime` argument when the tool is called, while the schema
    inferred from the signature keeps it (and still hides it from the model)."""
    tools: list[BaseTool] = []
    for raw, name, schema, description in _TOOLS:
        fn = _traced(raw, name)
        if schema.model_fields:
            tool = StructuredTool.from_function(
                coroutine=fn, name=name, description=description, args_schema=schema
            )
        else:
            tool = StructuredTool.from_function(coroutine=fn, name=name, description=description)
        tools.append(tool)
    return tools


__all__ = [
    "PROPOSAL_TOOLS",
    "READ_TOOLS",
    "TAG_LETTERS",
    "CopilotContext",
    "CopilotSettingsView",
    "CopilotState",
    "Fact",
    "copilot_tools",
]
