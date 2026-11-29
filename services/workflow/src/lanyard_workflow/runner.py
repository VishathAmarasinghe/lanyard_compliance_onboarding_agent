"""Run a case's graph under its per-case lock (architecture section 8, SPEC-09 R09-3).

One run per case: a transaction-scoped advisory lock on the case allows a single runner. A lane
message that cannot take the lock returns at once, because its upload is already recorded and
the runner holding the lock picks it up: after each run, the holder checks for uploads no
Checking pass has covered and makes exactly one more pass for all of them. After releasing the
lock it checks once more, so an upload that settled in the moment before the release is never
left behind.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from lanyard_contracts.activity import ActivityKind, ActivityStage
from py_common.db import Database
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError, StaleMessage
from py_common.telemetry import workflow_span
from sqlalchemy import text

from lanyard_workflow import activity, cases
from lanyard_workflow.graph import CaseThread, uncovered_uploads

log = logging.getLogger(__name__)

FILES_ARRIVED = {"kind": "files_arrived"}


class CaseBusy(RuntimeError):  # noqa: N818 - reads as a state
    """Another runner holds the case right now; the message is retried after a delay."""


class CaseRunner:
    def __init__(self, db: Database, graph: CompiledStateGraph[Any, Any, Any, Any]) -> None:
        self._db = db
        self._graph = graph

    @staticmethod
    def _config(case_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": case_id}}

    async def _invoke(self, tenant: str, case_id: str, step: str, value: Any) -> None:
        """One graph run, as an `invoke_workflow` span; transitions are events on it."""
        with workflow_span(step, case_id=case_id, tenant_id=tenant):
            await self._graph.ainvoke(value, self._config(case_id))

    async def _uncovered(self, tenant: str, case_id: str) -> list[str]:
        async with self._db.transaction(tenant) as conn:
            return await uncovered_uploads(conn, case_id)

    async def _settle(self, tenant: str, case_id: str) -> None:
        """The run paused: the case's cards on the activity board are done (SPEC-29)."""
        try:
            async with self._db.transaction(tenant) as conn:
                waiting = await uncovered_uploads(conn, case_id)
                await activity.settle_case(conn, case_id, waiting_uploads=waiting)
        except Exception:
            log.warning("activity cards not settled", exc_info=True, extra={"case_id": case_id})

    async def _open_resume_card(self, tenant: str, case_id: str, signal: dict[str, str]) -> None:
        """A resumed run (a decision, a timer, a sign-off, a withdrawal) gets its own card."""
        kind = str(signal.get("kind", "signal"))
        try:
            async with self._db.transaction(tenant) as conn:
                client = (
                    await conn.execute(
                        text("SELECT client_id FROM cases WHERE id = :id"), {"id": case_id}
                    )
                ).scalar_one_or_none()
                if kind == "timer":
                    timer = (
                        await conn.execute(
                            text("SELECT kind FROM scheduled_jobs WHERE id = CAST(:id AS uuid)"),
                            {"id": signal.get("job_id")},
                        )
                    ).scalar_one_or_none()
                    title = activity.TIMER_TITLES.get(str(timer), "Timer")
                    card = await activity.open_card(
                        conn, tenant, ActivityKind.TIMER, title, case_id=case_id, client_id=client
                    )
                    await activity.add_step(
                        conn, card, ActivityStage.TIMER, "Timer fired", detail=title
                    )
                    return
                title = activity.RESUME_TITLES.get(kind, "Case resumed")
                card = await activity.open_card(
                    conn, tenant, ActivityKind.RECHECK, title, case_id=case_id, client_id=client
                )
                stage = ActivityStage.SIGNOFF if kind == "signoff" else ActivityStage.REVIEW
                await activity.add_step(conn, card, stage, f"{title} received")
        except Exception:
            log.warning("activity card not opened", exc_info=True, extra={"case_id": case_id})

    async def _step(self, tenant: str, case_id: str) -> bool:
        """Advance the thread once; False when there is nothing to do."""
        config = self._config(case_id)
        snapshot = await self._graph.aget_state(config)
        if not snapshot.values:
            start: CaseThread = {"tenant_id": tenant, "case_id": case_id, "passes": 0}
            await self._invoke(tenant, case_id, "start", start)
            return True
        if snapshot.next and not snapshot.interrupts:
            # A run that stopped mid-way (a crash): continue from the last checkpoint.
            await self._invoke(tenant, case_id, "continue", None)
            return True
        if (
            snapshot.interrupts
            and snapshot.values.get("at") != "closed"
            and await self._uncovered(tenant, case_id)
        ):
            await self._invoke(tenant, case_id, "files_arrived", Command(resume=FILES_ARRIVED))
            return True
        return False

    async def deliver(self, tenant: str, case_id: str, signal: dict[str, str]) -> bool:
        """Resume the case's paused thread with `signal` (a person's decision, a timer, a
        sign-off), then carry on with any new files. Raises `CaseBusy` while another runner
        holds the case, so the message is retried; False when the thread is not paused."""
        config = self._config(case_id)
        async with self._db.transaction(tenant) as lock:
            held = (
                await lock.execute(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                    {"key": f"lanyard:case:{tenant}:{case_id}"},
                )
            ).scalar_one()
            if not held:
                raise CaseBusy("the case is running elsewhere")
            snapshot = await self._graph.aget_state(config)
            if snapshot.values and snapshot.next and not snapshot.interrupts:
                await self._invoke(tenant, case_id, "continue", None)  # finish a crashed run
                snapshot = await self._graph.aget_state(config)
            if not snapshot.interrupts:
                log.warning("case thread is not paused; signal not delivered")
                return False
            await self._open_resume_card(tenant, case_id, signal)
            await self._invoke(
                tenant, case_id, str(signal.get("kind", "signal")), Command(resume=signal)
            )
            while await self._step(tenant, case_id):
                pass
        if await self._uncovered(tenant, case_id):
            await self.run(tenant, case_id)
        else:
            await self._settle(tenant, case_id)
        return True

    async def run(self, tenant: str, case_id: str) -> int:
        """Run the case until it waits with nothing new; returns the steps taken here."""
        steps = 0
        while True:
            async with self._db.transaction(tenant) as lock:
                held = (
                    await lock.execute(
                        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {"key": f"lanyard:case:{tenant}:{case_id}"},
                    )
                ).scalar_one()
                if not held:
                    log.info("case is running elsewhere; its run will pick this up")
                    return steps
                while await self._step(tenant, case_id):
                    steps += 1
            if not await self._uncovered(tenant, case_id):
                await self._settle(tenant, case_id)
                return steps


async def handle_case_message(runner: CaseRunner, context: MessageContext) -> None:
    """A lane message: drop it if stale, otherwise run the case."""
    envelope = context.envelope
    if envelope.case_id is None:
        raise PermanentError("a lane message must name its case")
    case = await cases.get_case(context.connection, envelope.case_id)
    if case is None:
        raise PermanentError(f"no case {envelope.case_id}")
    expected = envelope.expected_case_version
    if expected is not None and expected < case.version:
        raise StaleMessage(f"expected version {expected}, the case is at {case.version}")
    await runner.run(envelope.tenant_id, envelope.case_id)
