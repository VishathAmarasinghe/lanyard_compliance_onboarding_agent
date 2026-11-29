"""The case graph (architecture sections 8 and 15; SPEC-09, SPEC-14, SPEC-15, SPEC-16, SPEC-18).

One LangGraph thread per case (thread ID = case ID), checkpointed in Postgres, so a case can
wait days for a candidate or a reviewer with no process running and resume where it stopped.

    received -> checking -> gate -> waiting_on_candidate | needs_review | client_signoff | ready
    needs_review -> review (interrupt with the review packet)
    client_signoff -> sign-off link and request to HR -> wait
    waiting_on_candidate | ready | closed -> wait (interrupt)
    review | wait  -- resumed with a signal -->
        files_arrived -> checking        decision -> decide        timer -> timer
        signoff -> signed                withdraw -> closed
    decide | timer | signed -> checking | regate | an outcome | closed | back to waiting
    regate -> the gate again over the last pass (after a right-to-work check or a correction)

- `checking` runs the agent for the pass (`lanyard_workflow.checking`); the run's proposal and
  evidence are stored as the pass summary, and the thread keeps only the pass number.
- `gate` is the policy gate: in one transaction it decides the route, records the decision,
  moves the case and writes the actions to the outbox (`lanyard_workflow.gate.apply`).
- `decide` applies a person's decision (`review.apply`), `timer` a fired timer
  (`scheduler.timers`), `signed` the client's sign-off (`review.signoff`); each moves the case
  and writes its actions in one transaction, keyed so that a re-run repeats nothing.
- A closed case also waits, so an admin can reopen it; new files never wake it.

Interrupt rules (section 15): a node restarts from its beginning when resumed, so nothing with
an effect runs before an interrupt; no broad `try/except` wraps one; each node has at most one.
Signals and the thread state hold IDs only, never personal data.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Hashable
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from lanyard_contracts.activity import ActivityStage, ActivityStepStatus
from lanyard_contracts.case import CaseState, Route
from py_common.db import Database
from py_common.telemetry import genai, tracer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import activity, cases
from lanyard_workflow.checking import Checker, StubChecker
from lanyard_workflow.gate.apply import apply_gate
from lanyard_workflow.review.apply import apply_review
from lanyard_workflow.review.packet import review_packet
from lanyard_workflow.review.signoff import apply_signoff, ensure_signoff_request
from lanyard_workflow.scheduler.timers import handle_timer

log = logging.getLogger(__name__)

DEFAULT_REVIEW_HOURS = 8
COORDINATOR_CHANNEL = "#lanyard-coordinators"

OutcomeNode = Literal["waiting_on_candidate", "needs_review", "client_signoff", "ready"]


def default_signoff_secret() -> str:
    from lanyard_workflow.review.tokens import signoff_secret

    return signoff_secret()


class CaseThread(TypedDict, total=False):
    """The graph's state. Facts live in Postgres; the thread keeps only where the run is
    (IDs and the pass number, never personal data)."""

    tenant_id: str
    case_id: str
    passes: int
    covered: list[str]
    route: str
    next: str
    at: str
    """The state the case waits in (`wait`), so a closed case ignores new files."""
    signal: dict[str, str]
    """The resume signal being handled: IDs only (a review, a timer job, a sign-off token)."""


async def uncovered_uploads(conn: AsyncConnection, case_id: str) -> list[str]:
    """Settled uploads on the case that no Checking pass has looked at yet (R09-3), and
    documents another case moved here for this person (SPEC-30, `documents_moved_in`): each move
    counts as one new upload until a pass covers its `move_id`."""
    result = await conn.execute(
        text(
            """
            SELECT id FROM (
                SELECT u.id::text AS id, u.settled_at AS at FROM uploads u
                 WHERE u.case_id = :case AND u.settled_at IS NOT NULL
                UNION ALL
                SELECT m.payload ->> 'move_id', m.created_at FROM case_events m
                 WHERE m.case_id = :case AND m.type = 'documents_moved_in'
            ) pending
             WHERE NOT EXISTS (
                   SELECT 1 FROM case_events e
                    WHERE e.case_id = :case AND e.type = 'checking_started'
                      AND e.payload -> 'upload_ids' ? pending.id)
             ORDER BY at, id
            """
        ),
        {"case": case_id},
    )
    return [str(value) for value in result.scalars()]


ROUTE_WORDS: dict[Route, str] = {
    Route.READY: "ready",
    Route.WAITING_ON_CANDIDATE: "ask the candidate",
    Route.NEEDS_REVIEW: "a person reviews",
    Route.CLIENT_SIGNOFF: "the client signs off",
}


def pass_detail(summary: Any) -> str:
    """The agent step's result on the activity board: counts and the proposal, no content."""
    if summary.error:
        return "The agent stopped early; the gate decides from what it found"
    route = ROUTE_WORDS.get(Route(summary.proposal.route), str(summary.proposal.route))
    tools = len(summary.tool_sequence or summary.tools_called)
    parts = [f"Proposed: {route}"]
    if tools:
        parts.append(f"{tools} tool call{'s' if tools != 1 else ''}")
    if summary.degraded:
        parts.append("degraded")
    return " · ".join(parts)


async def decided_steps(conn: AsyncConnection, case_id: str, route: Route) -> None:
    """The gate's decision and the actions it planned, on the case's activity cards."""
    await activity.case_step(
        conn,
        case_id,
        ActivityStage.DECIDED,
        "Policy gate decided",
        detail=f"Route: {ROUTE_WORDS.get(route, route.value)}",
    )
    planned = (
        await conn.execute(
            text(
                """
                SELECT payload ->> 'summary' FROM case_events
                 WHERE case_id = :case AND type = 'actions_planned' AND created_at = now()
                 ORDER BY seq DESC LIMIT 1
                """
            ),
            {"case": case_id},
        )
    ).scalar_one_or_none()
    if planned:
        await activity.case_step(
            conn, case_id, ActivityStage.ACTIONS, "Actions planned", detail=str(planned)
        )


class CaseNodes:
    """The graph's nodes, over the database. `checker` is the agent in a lane worker and the
    SPEC-09 stub by default; `during_check` is a hook for tests, run after the pass took its
    uploads."""

    def __init__(
        self,
        db: Database,
        *,
        checker: Checker | None = None,
        clock: Callable[[], datetime] | None = None,
        coordinator_channel: str = COORDINATOR_CHANNEL,
        during_check: Callable[[str], Awaitable[None]] | None = None,
        signoff_secret: Callable[[], str] | None = None,
    ) -> None:
        self._db = db
        self._checker = checker or StubChecker(db)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._coordinator_channel = coordinator_channel
        self._during_check = during_check
        self._signoff_secret = signoff_secret or default_signoff_secret

    async def received(self, state: CaseThread) -> CaseThread:
        return {"passes": state.get("passes", 0)}

    async def checking(self, state: CaseThread) -> CaseThread:
        tenant, case_id = state["tenant_id"], state["case_id"]
        number = state.get("passes", 0) + 1
        with tracer("lanyard.workflow").start_as_current_span(
            "workflow.checking", attributes=genai.LANGFUSE_STEP
        ):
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
                    await activity.case_step(
                        conn,
                        case_id,
                        ActivityStage.AGENT,
                        f"Agent checking (pass {number})",
                        status=ActivityStepStatus.RUNNING,
                        detail=f"{len(covered)} new upload{'s' if len(covered) != 1 else ''}",
                    )
            summary = await self._checker.check(tenant, case_id, number, covered)
            async with self._db.transaction(tenant) as conn:
                await activity.case_finish_stage(
                    conn,
                    case_id,
                    ActivityStage.AGENT,
                    status=ActivityStepStatus.WARNING
                    if summary.degraded or summary.error
                    else ActivityStepStatus.DONE,
                    detail=pass_detail(summary),
                )
        if self._during_check is not None:
            await self._during_check(case_id)
        return {"passes": number, "covered": covered}

    async def gate(self, state: CaseThread) -> CaseThread:
        tenant, case_id = state["tenant_id"], state["case_id"]
        number = state.get("passes", 0)
        async with self._db.transaction(tenant) as conn:  # `policy_gate` span: apply_gate
            route = await apply_gate(
                conn,
                case_id,
                number,
                now=self._clock,
                coordinator_channel=self._coordinator_channel,
            )
            await decided_steps(conn, case_id, route)
        return {"route": route.value}

    async def _enter(self, state: CaseThread, to: CaseState, summary: str) -> CaseThread:
        """The gate already moved the case; this only makes sure (a no-op when it is there)."""
        tenant, case_id = state["tenant_id"], state["case_id"]
        async with self._db.transaction(tenant) as conn:
            current = await cases.get_case(conn, case_id, lock=True)
            if current is None:
                raise LookupError(f"no case {case_id}")
            if current.state is not to:
                hours = None
                if to is CaseState.NEEDS_REVIEW:
                    settings = await cases.client_settings(conn, current.client_id)
                    hours = int(settings.get("review_time_limit_hours") or DEFAULT_REVIEW_HOURS)
                await cases.transition(conn, case_id, to, summary=summary, review_hours=hours)
        return {}

    async def waiting_on_candidate(self, state: CaseThread) -> CaseThread:
        await self._enter(state, CaseState.WAITING_ON_CANDIDATE, "Waiting on the candidate")
        return {"next": "wait", "at": CaseState.WAITING_ON_CANDIDATE.value}

    async def needs_review(self, state: CaseThread) -> CaseThread:
        await self._enter(state, CaseState.NEEDS_REVIEW, "A person must review the case")
        return {"next": "review", "at": CaseState.NEEDS_REVIEW.value}

    async def client_signoff(self, state: CaseThread) -> CaseThread:
        """Waiting for the client: the sign-off link and the request to HR, once per entry."""
        tenant, case_id = state["tenant_id"], state["case_id"]
        await self._enter(state, CaseState.CLIENT_SIGNOFF, "Waiting for client sign-off")
        async with self._db.transaction(tenant) as conn:
            await ensure_signoff_request(
                conn,
                case_id,
                now=self._clock(),
                coordinator_channel=self._coordinator_channel,
                secret=self._signoff_secret(),
            )
        return {"next": "wait", "at": CaseState.CLIENT_SIGNOFF.value}

    async def ready(self, state: CaseThread) -> CaseThread:
        await self._enter(state, CaseState.READY, "Ready: every required item is verified")
        return {"next": "wait", "at": CaseState.READY.value}

    def _dispatch(self, state: CaseThread, signal: object, here: str) -> CaseThread:
        """Where a resumed case goes. Signals carry IDs only; the facts are in Postgres."""
        kind = signal.get("kind") if isinstance(signal, dict) else None
        closed = state.get("at") == CaseState.CLOSED.value
        if kind == "files_arrived" and not closed:
            return {"next": "checking", "signal": {}}
        if kind == "decision" and isinstance(signal, dict) and signal.get("review_id"):
            return {"next": "decide", "signal": {"review_id": str(signal["review_id"])}}
        if kind == "timer" and isinstance(signal, dict) and signal.get("job_id") and not closed:
            return {"next": "timer", "signal": {"job_id": str(signal["job_id"])}}
        if kind == "signoff" and isinstance(signal, dict) and signal.get("token_id"):
            return {"next": "signed", "signal": {"token_id": str(signal["token_id"])}}
        if kind == "withdraw" and not closed:
            return {"next": "closed", "signal": {}}
        log.warning("resume signal ignored", extra={"case_id": state["case_id"], "kind": str(kind)})
        return {"next": here}

    async def review(self, state: CaseThread) -> CaseThread:
        """The case pauses for a person with its review packet (SPEC-16 commit 1).

        Nothing with an effect runs before the interrupt: on resume the node starts again from
        the top (section 15). Loading the packet only reads."""
        async with self._db.transaction(state["tenant_id"]) as conn:
            packet = await review_packet(conn, state["case_id"])
        signal = interrupt({"waiting_in": CaseState.NEEDS_REVIEW.value, "packet": packet})
        return self._dispatch(state, signal, "review")

    async def wait(self, state: CaseThread) -> CaseThread:
        # Nothing before the interrupt: on resume this node re-runs from the top (section 15).
        signal = interrupt({"case_id": state["case_id"], "waiting_in": state.get("at")})
        return self._dispatch(state, signal, "wait")

    async def _where(self, state: CaseThread, next_node: str) -> str:
        """`stay` resolves to the node for the case's current state."""
        if next_node != "stay":
            return next_node
        async with self._db.transaction(state["tenant_id"]) as conn:
            case = await cases.get_case(conn, state["case_id"])
        if case is None:
            raise LookupError(f"no case {state['case_id']}")
        return STATE_NODES.get(case.state, "wait")

    async def decide(self, state: CaseThread) -> CaseThread:
        """Apply a person's decision (SPEC-16 commit 2); its row was recorded before resume."""
        review_id = uuid.UUID(state.get("signal", {})["review_id"])
        with tracer("lanyard.workflow").start_as_current_span(
            "workflow.review", attributes=genai.LANGFUSE_STEP
        ):
            async with self._db.transaction(state["tenant_id"]) as conn:
                next_node = await apply_review(
                    conn,
                    state["case_id"],
                    review_id,
                    now=self._clock(),
                    coordinator_channel=self._coordinator_channel,
                )
        return {"next": await self._where(state, next_node)}

    async def regate(self, state: CaseThread) -> CaseThread:
        """A fresh gate pass over the last Checking pass, after a person recorded a fact (a
        right-to-work check, a corrected value): no document is read again (R16-1, R16-2)."""
        review_id = state.get("signal", {})["review_id"]
        number = state.get("passes", 0)
        async with self._db.transaction(state["tenant_id"]) as conn:
            route = await apply_gate(
                conn,
                state["case_id"],
                number,
                now=self._clock,
                coordinator_channel=self._coordinator_channel,
                attempt=f"review:{review_id}",
            )
            await decided_steps(conn, state["case_id"], route)
        return {"route": route.value, "next": route.value}

    async def timer(self, state: CaseThread) -> CaseThread:
        """A timer fired (SPEC-18): remind, escalate, expire or close."""
        job_id = uuid.UUID(state.get("signal", {})["job_id"])
        with tracer("lanyard.workflow").start_as_current_span("workflow.timer"):
            async with self._db.transaction(state["tenant_id"]) as conn:
                next_node = await handle_timer(
                    conn,
                    state["case_id"],
                    job_id,
                    now=self._clock(),
                    coordinator_channel=self._coordinator_channel,
                )
        return {"next": await self._where(state, next_node)}

    async def signed(self, state: CaseThread) -> CaseThread:
        """The client's HR approved or rejected through the sign-off link (R18-6)."""
        token_id = uuid.UUID(state.get("signal", {})["token_id"])
        async with self._db.transaction(state["tenant_id"]) as conn:
            next_node = await apply_signoff(
                conn,
                state["case_id"],
                token_id,
                now=self._clock(),
                coordinator_channel=self._coordinator_channel,
            )
        return {"next": await self._where(state, next_node)}

    async def closed(self, state: CaseThread) -> CaseThread:
        async with self._db.transaction(state["tenant_id"]) as conn:
            await cases.transition(conn, state["case_id"], CaseState.CLOSED, summary="Case closed")
        # A closed case still waits: an admin may reopen it (architecture section 8).
        return {"next": "wait", "at": CaseState.CLOSED.value}


STATE_NODES: dict[CaseState, str] = {
    CaseState.WAITING_ON_CANDIDATE: "waiting_on_candidate",
    CaseState.NEEDS_REVIEW: "needs_review",
    CaseState.CLIENT_SIGNOFF: "client_signoff",
    CaseState.READY: "ready",
    CaseState.CLOSED: "closed",
}

AFTER = [
    "checking",
    "regate",
    "waiting_on_candidate",
    "needs_review",
    "client_signoff",
    "ready",
    "closed",
    "review",
    "wait",
    "decide",
    "timer",
    "signed",
]


def _route(state: CaseThread) -> OutcomeNode:
    route = Route(state["route"])
    return route.value


def _next(state: CaseThread) -> str:
    return state.get("next", "wait")


def build_case_graph(
    nodes: CaseNodes, checkpointer: BaseCheckpointSaver[Any] | None = None
) -> CompiledStateGraph[CaseThread, None, CaseThread, CaseThread]:
    builder: StateGraph[CaseThread, None, CaseThread, CaseThread] = StateGraph(CaseThread)
    builder.add_node("received", nodes.received)
    builder.add_node("checking", nodes.checking)
    builder.add_node("gate", nodes.gate)
    builder.add_node("regate", nodes.regate)
    builder.add_node("waiting_on_candidate", nodes.waiting_on_candidate)
    builder.add_node("needs_review", nodes.needs_review)
    builder.add_node("client_signoff", nodes.client_signoff)
    builder.add_node("ready", nodes.ready)
    builder.add_node("review", nodes.review)
    builder.add_node("wait", nodes.wait)
    builder.add_node("decide", nodes.decide)
    builder.add_node("timer", nodes.timer)
    builder.add_node("signed", nodes.signed)
    builder.add_node("closed", nodes.closed)

    outcomes: dict[Hashable, str] = {
        "waiting_on_candidate": "waiting_on_candidate",
        "needs_review": "needs_review",
        "client_signoff": "client_signoff",
        "ready": "ready",
    }
    builder.add_edge(START, "received")
    builder.add_edge("received", "checking")
    builder.add_edge("checking", "gate")
    builder.add_conditional_edges("gate", _route, outcomes)
    builder.add_conditional_edges("regate", _route, outcomes)
    builder.add_conditional_edges("waiting_on_candidate", _next, {"wait": "wait"})
    builder.add_conditional_edges("ready", _next, {"wait": "wait"})
    builder.add_conditional_edges("client_signoff", _next, {"wait": "wait"})
    builder.add_conditional_edges("needs_review", _next, {"review": "review"})
    builder.add_conditional_edges("closed", _next, {"wait": "wait"})
    targets: dict[Hashable, str] = {name: name for name in AFTER}
    for source in ("review", "wait", "decide", "timer", "signed"):
        builder.add_conditional_edges(source, _next, targets)
    return builder.compile(checkpointer=checkpointer, name="case")
