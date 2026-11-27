"""The case graph (architecture section 8, SPEC-09 commit 2).

One LangGraph thread per case (thread ID = case ID), checkpointed in Postgres, so a case can
wait days for a candidate or a reviewer with no process running and resume where it stopped.

    received -> checking -> gate -> waiting_on_candidate | needs_review | client_signoff | ready
    each outcome -> wait (interrupt) -> checking (new files) | closed (withdrawn) | wait
    closed -> end

Interrupt rules (section 15): a node restarts from its beginning when resumed, so the outcome
nodes make their state change and hand over to `wait`, which does nothing but interrupt. Every
node's database writes are idempotent (a state change to the current state is a no-op, events
and decisions are keyed by pass and version), so a node that re-runs after a crash repeats no
effect. Checking is a stub until the agent (SPEC-14); the gate is a stub until SPEC-15.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from lanyard_contracts.case import CaseState, Reason, Route
from lanyard_contracts.proposal import ProposedRoute
from py_common.db import Database
from py_common.telemetry import tracer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import cases
from lanyard_workflow.stub import (
    files_of,
    placeholder_draft,
    stub_gate,
    stub_proposal,
)

log = logging.getLogger(__name__)

NAMESPACE = uuid.UUID("5d1e9c3a-77b2-4f0e-9c61-2b8a0e4f7d13")
DEFAULT_REVIEW_HOURS = 8

OutcomeNode = Literal["waiting_on_candidate", "needs_review", "client_signoff", "ready"]
WaitNext = Literal["checking", "closed", "wait"]


class CaseThread(TypedDict, total=False):
    """The graph's state. Facts live in Postgres; the thread keeps only where the run is."""

    tenant_id: str
    case_id: str
    passes: int
    covered: list[str]
    proposal: dict[str, Any]
    route: str
    reasons: list[dict[str, Any]]
    next: str


def decision_id(case_id: str, version: int) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{case_id}:decision:{version}")


async def uncovered_uploads(conn: AsyncConnection, case_id: str) -> list[str]:
    """Settled uploads on the case that no Checking pass has looked at yet (R09-3)."""
    result = await conn.execute(
        text(
            """
            SELECT u.id::text FROM uploads u
             WHERE u.case_id = :case AND u.settled_at IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM case_events e
                    WHERE e.case_id = :case AND e.type = 'checking_started'
                      AND e.payload -> 'upload_ids' ? u.id::text)
             ORDER BY u.settled_at, u.id
            """
        ),
        {"case": case_id},
    )
    return [str(value) for value in result.scalars()]


class CaseNodes:
    """The graph's nodes, over the database. `during_check` is a hook for tests only: it runs
    where the agent will run (SPEC-14), after the pass has taken its uploads."""

    def __init__(
        self, db: Database, *, during_check: Callable[[str], Awaitable[None]] | None = None
    ) -> None:
        self._db = db
        self._during_check = during_check

    async def received(self, state: CaseThread) -> CaseThread:
        return {"passes": state.get("passes", 0)}

    async def checking(self, state: CaseThread) -> CaseThread:
        tenant, case_id = state["tenant_id"], state["case_id"]
        number = state.get("passes", 0) + 1
        with tracer("lanyard.workflow").start_as_current_span("workflow.checking"):
            async with self._db.transaction(tenant) as conn:
                case = await cases.transition(
                    conn, case_id, CaseState.CHECKING, summary="Checking the documents"
                )
                result = await conn.execute(
                    text(
                        """
                        SELECT payload FROM case_events
                         WHERE case_id = :case AND type = 'checking_started'
                           AND payload ->> 'pass' = :pass
                        """
                    ),
                    {"case": case_id, "pass": str(number)},
                )
                recorded = result.scalar_one_or_none()
                if recorded is not None:
                    covered = [str(u) for u in recorded["upload_ids"]]
                else:
                    covered = await uncovered_uploads(conn, case_id)
                    await cases.append_event(
                        conn,
                        case,
                        "checking_started",
                        f"Checking pass {number} over {len(covered)} new upload(s)",
                        payload={"pass": number, "upload_ids": covered},
                    )
                # Refusals and links from this pass's uploads; documents from the whole case.
                files = await files_of(conn, [uuid.UUID(u) for u in covered])
                documents = (
                    await conn.execute(
                        text(
                            "SELECT count(*) FROM documents "
                            "WHERE case_id = :case AND deleted_at IS NULL"
                        ),
                        {"case": case_id},
                    )
                ).scalar_one()
                files = dataclasses.replace(files, passed=int(documents))
                proposal = stub_proposal(files, triage=case.triage)
        if self._during_check is not None:
            await self._during_check(case_id)
        return {"passes": number, "covered": covered, "proposal": proposal.model_dump(mode="json")}

    async def gate(self, state: CaseThread) -> CaseThread:
        tenant, case_id = state["tenant_id"], state["case_id"]
        proposal = ProposedRoute.model_validate(state["proposal"])
        async with self._db.transaction(tenant) as conn:
            case = await cases.get_case(conn, case_id, lock=True)
            if case is None:
                raise LookupError(f"no case {case_id}")
            result = stub_gate(proposal, case.state)
            await conn.execute(
                text(
                    """
                    INSERT INTO decisions (id, tenant_id, case_id, case_version, proposed,
                                           proposed_route, final_route, conditions, reasons, items)
                    VALUES (:id, :tenant, :case, :version, CAST(:proposed AS jsonb),
                            :proposed_route, :final_route, CAST(:conditions AS jsonb),
                            CAST(:reasons AS jsonb), CAST(:items AS jsonb))
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": decision_id(case_id, case.version),
                    "tenant": tenant,
                    "case": case_id,
                    "version": case.version,
                    "proposed": proposal.model_dump_json(),
                    "proposed_route": proposal.route.value,
                    "final_route": result.route.value,
                    "conditions": _json([{"condition": c} for c in result.conditions]),
                    "reasons": _json([r.model_dump(mode="json") for r in result.reasons]),
                    "items": _json([i.model_dump(mode="json") for i in proposal.items]),
                },
            )
        return {
            "route": result.route.value,
            "reasons": [reason.model_dump(mode="json") for reason in result.reasons],
        }

    async def _enter(self, state: CaseThread, to: CaseState, summary: str) -> CaseThread:
        tenant, case_id = state["tenant_id"], state["case_id"]
        async with self._db.transaction(tenant) as conn:
            current = await cases.get_case(conn, case_id, lock=True)
            if current is None:
                raise LookupError(f"no case {case_id}")
            hours = None
            if to is CaseState.NEEDS_REVIEW:
                settings = await cases.client_settings(conn, current.client_id)
                hours = int(settings.get("review_time_limit_hours") or DEFAULT_REVIEW_HOURS)
            reasons = [Reason.model_validate(r) for r in state.get("reasons", [])]
            case = await cases.transition(
                conn,
                case_id,
                to,
                summary=summary,
                payload={"reasons": [r.code for r in reasons]},
                review_hours=hours,
            )
            if to is CaseState.WAITING_ON_CANDIDATE:
                number = state.get("passes", 0)
                exists = (
                    await conn.execute(
                        text(
                            """
                            SELECT 1 FROM case_events WHERE case_id = :case
                               AND type = 'request_drafted' AND payload ->> 'pass' = :pass
                            """
                        ),
                        {"case": case_id, "pass": str(number)},
                    )
                ).first()
                if exists is None:
                    # A placeholder: drafted emails with templates and approval come in SPEC-15.
                    await cases.append_event(
                        conn,
                        case,
                        "request_drafted",
                        "Drafted a request to the candidate (waiting for approval)",
                        payload={"pass": number, "draft": placeholder_draft(reasons)},
                    )
        return {"next": "wait"}

    async def waiting_on_candidate(self, state: CaseThread) -> CaseThread:
        return await self._enter(state, CaseState.WAITING_ON_CANDIDATE, "Waiting on the candidate")

    async def needs_review(self, state: CaseThread) -> CaseThread:
        return await self._enter(state, CaseState.NEEDS_REVIEW, "A person must review the case")

    async def client_signoff(self, state: CaseThread) -> CaseThread:
        return await self._enter(state, CaseState.CLIENT_SIGNOFF, "Waiting for client sign-off")

    async def ready(self, state: CaseThread) -> CaseThread:
        return await self._enter(state, CaseState.READY, "Ready: every required item is verified")

    async def wait(self, state: CaseThread) -> CaseThread:
        # Nothing before the interrupt: on resume this node re-runs from the top (section 15).
        signal = interrupt({"case_id": state["case_id"], "waiting_in": state.get("route")})
        kind = signal.get("kind") if isinstance(signal, dict) else None
        if kind == "files_arrived":
            return {"next": "checking"}
        if kind == "withdraw":
            return {"next": "closed"}
        log.warning("unknown resume signal ignored", extra={"case_id": state["case_id"]})
        return {"next": "wait"}

    async def closed(self, state: CaseThread) -> CaseThread:
        async with self._db.transaction(state["tenant_id"]) as conn:
            await cases.transition(conn, state["case_id"], CaseState.CLOSED, summary="Case closed")
        return {}


def _json(value: Any) -> str:
    return json.dumps(value)


def _route(state: CaseThread) -> OutcomeNode:
    route = Route(state["route"])
    return route.value


def _after_wait(state: CaseThread) -> WaitNext:
    return state.get("next", "wait")  # type: ignore[return-value]


def build_case_graph(
    nodes: CaseNodes, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> CompiledStateGraph[CaseThread, None, CaseThread, CaseThread]:
    builder: StateGraph[CaseThread, None, CaseThread, CaseThread] = StateGraph(CaseThread)
    builder.add_node("received", nodes.received)
    builder.add_node("checking", nodes.checking)
    builder.add_node("gate", nodes.gate)
    builder.add_node("waiting_on_candidate", nodes.waiting_on_candidate)
    builder.add_node("needs_review", nodes.needs_review)
    builder.add_node("client_signoff", nodes.client_signoff)
    builder.add_node("ready", nodes.ready)
    builder.add_node("wait", nodes.wait)
    builder.add_node("closed", nodes.closed)

    builder.add_edge(START, "received")
    builder.add_edge("received", "checking")
    builder.add_edge("checking", "gate")
    builder.add_conditional_edges(
        "gate",
        _route,
        {
            "waiting_on_candidate": "waiting_on_candidate",
            "needs_review": "needs_review",
            "client_signoff": "client_signoff",
            "ready": "ready",
        },
    )
    for outcome in ("waiting_on_candidate", "needs_review", "client_signoff", "ready"):
        builder.add_edge(outcome, "wait")
    builder.add_conditional_edges(
        "wait", _after_wait, {"checking": "checking", "closed": "closed", "wait": "wait"}
    )
    builder.add_edge("closed", END)
    return builder.compile(checkpointer=checkpointer, name="case")
