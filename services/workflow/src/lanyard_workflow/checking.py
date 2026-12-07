"""What the Checking node runs (SPEC-14 commit 6): the agent, or the SPEC-09 stub in tests.

    summary = await checker.check(tenant, case_id, pass_number, covered_uploads)

Each pass ends with a `checking_finished` event (the `PassSummary`) that the gate reads. A pass
that already finished is not run again: a node that re-runs after a crash reuses the summary,
so the agent (and its cost) runs once per pass.

Outcomes the run itself cannot turn into a proposal (R14-6):

- `ModelUnavailable` (every model failed): the case stays in Checking as "model unavailable",
  the run is recorded, and `CaseParked` asks the lane consumer to try again on its delay queue.
  An alert fires once the case has waited longer than `AGENT_MODEL_UNAVAILABLE_ALERT_MINUTES`.
- A refusal, an invalid output after one repair, or a budget: a Needs review proposal with the
  reason code `MODEL_REFUSED`, `INVALID_OUTPUT` or `BUDGET`, citing the run.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from lanyard_agent_tools import CaseFacts, ToolServices
from lanyard_contracts.activity import ActivityStage, ActivityStepStatus
from lanyard_contracts.case import Reason, Route
from lanyard_contracts.proposal import ProposedRoute, VerifierMode
from py_common.db import Database
from py_common.telemetry import metrics as m
from sqlalchemy import text

from lanyard_workflow import activity, cases
from lanyard_workflow.agent.events import RUN_TRAIL, RunTrail
from lanyard_workflow.agent.facts import load_case_facts
from lanyard_workflow.agent.harness import AgentHarness, AgentRun, RunOutcome, run_id_for
from lanyard_workflow.agent.persist import (
    PassSummary,
    load_summary,
    persist_pass,
    record_run,
    summarise,
    write_summary,
)
from lanyard_workflow.agent.settings import AgentSettings
from lanyard_workflow.agent.verifier import Verifier, eligible, record_reasons
from lanyard_workflow.mcp import registry as mcp_registry
from lanyard_workflow.stub import files_of, stub_proposal

log = logging.getLogger(__name__)


class CaseParked(RuntimeError):  # noqa: N818 - reads as a state
    """No model could serve the run; the case waits in Checking and is retried later."""


class Checker(Protocol):
    async def check(
        self, tenant_id: str, case_id: str, pass_number: int, covered: list[str]
    ) -> PassSummary: ...


def triage_summary(pass_number: int) -> PassSummary:
    proposal = ProposedRoute(
        route=Route.NEEDS_REVIEW,
        items=[],
        reasons=[
            Reason(
                code="TRIAGE_PLACEMENT",
                text="This email could not be matched to one placement; choose the placement.",
                citations=["workflow.matching"],
            )
        ],
    )
    return PassSummary(
        pass_number=pass_number,
        outcome="triage",
        proposal=proposal,
        citations=["workflow.matching"],
    )


def nothing_to_check(pass_number: int) -> PassSummary:
    """A pass with no files, no links and no email text: the candidate is asked for documents."""
    proposal = ProposedRoute(
        route=Route.WAITING_ON_CANDIDATE,
        items=[],
        reasons=[
            Reason(
                code="NO_DOCUMENTS",
                text="No documents arrived yet; the candidate is asked to send them.",
                citations=["intake:no_files"],
            )
        ],
    )
    return PassSummary(
        pass_number=pass_number,
        outcome="no_documents",
        proposal=proposal,
        citations=["intake:no_files"],
    )


class StubChecker:
    """SPEC-09's stand-in: refused files, links and empty uploads ask the candidate; anything
    else goes to a person. Kept for tests and the graph export, never in a lane worker."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def check(
        self, tenant_id: str, case_id: str, pass_number: int, covered: list[str]
    ) -> PassSummary:
        async with self._db.transaction(tenant_id) as conn:
            existing = await load_summary(conn, case_id, pass_number)
            if existing is not None:
                return existing
            case = await cases.get_case(conn, case_id, lock=True)
            if case is None:
                raise LookupError(f"no case {case_id}")
            files = await files_of(conn, [uuid.UUID(u) for u in covered])
            documents = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM documents WHERE case_id = :case "
                        "AND deleted_at IS NULL"
                    ),
                    {"case": case_id},
                )
            ).scalar_one()
            files = dataclasses.replace(files, passed=int(documents))
            proposal = stub_proposal(files, triage=case.triage)
            summary = PassSummary(
                pass_number=pass_number,
                outcome="stub",
                proposal=proposal,
                citations=sorted({c for r in proposal.reasons for c in r.citations}),
            )
            await write_summary(conn, case, summary)
            return summary


def system_proposal(run: AgentRun) -> ProposedRoute:
    texts = {
        RunOutcome.BUDGET: (
            "BUDGET",
            f"The check reached its budget ({run.budget_hit}) before it finished; a person "
            "reviews the case.",
        ),
        RunOutcome.MODEL_REFUSED: (
            "MODEL_REFUSED",
            "The model declined to check this case; a person reviews it.",
        ),
        RunOutcome.INVALID_OUTPUT: (
            "INVALID_OUTPUT",
            "The check did not end with a valid proposal, even when asked again; a person "
            "reviews the case.",
        ),
    }
    code, text_ = texts.get(run.outcome, ("INVALID_OUTPUT", "The check did not finish."))
    return ProposedRoute(
        route=Route.NEEDS_REVIEW,
        items=[],
        reasons=[Reason(code=code, text=text_, citations=[run.citation])],
    )


async def tool_switches(conn: Any, client_id: str) -> dict[str, bool]:
    """The admin's per-client tool switches (`tool_enablement`, SPEC-20 tools page), read at the
    start of every pass: switching a tool off (always-on ones included) takes effect on the
    next pass. Row security keeps it to this tenant."""
    rows = (
        await conn.execute(
            text(
                "SELECT tool_name, enabled FROM tool_enablement "
                "WHERE client_id = :client AND tool_name IS NOT NULL"
            ),
            {"client": client_id},
        )
    ).all()
    return {str(name): bool(enabled) for name, enabled in rows}


class AgentChecker:
    """Runs the agent harness for one pass and persists what it produced."""

    def __init__(
        self,
        db: Database,
        harness: AgentHarness,
        services: Callable[[CaseFacts], ToolServices],
        *,
        settings: AgentSettings | None = None,
        clock: Callable[[], datetime] | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        self._db = db
        self._harness = harness
        self._services = services
        self._settings = settings or harness.settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._verifier = verifier

    async def check(
        self, tenant_id: str, case_id: str, pass_number: int, covered: list[str]
    ) -> PassSummary:
        async with self._db.transaction(tenant_id) as conn:
            existing = await load_summary(conn, case_id, pass_number)
            if existing is not None:
                return existing
            case = await cases.get_case(conn, case_id, lock=True)
            if case is None:
                raise LookupError(f"no case {case_id}")
            if case.triage or case.client_id is None:
                summary = triage_summary(pass_number)
                await write_summary(conn, case, summary)
                return summary
            facts = await load_case_facts(conn, case_id, covered)
            overrides = await tool_switches(conn, case.client_id)
            # The client's approved outside read tools, read at the start of every pass like
            # the switches (SPEC-32): a tool switched off or changed is gone on the next pass.
            outside = (
                await mcp_registry.enabled_tools(conn, case.client_id, kind="read")
                if getattr(self._harness, "gateway", None) is not None
                else []
            )
            if not (facts.documents or facts.refused_files or facts.links or facts.email_body):
                # Nothing to read (a roster row's first pass, an empty email): no model call.
                # The gate asks the candidate from the client's template (SPEC-19 R19-2).
                summary = nothing_to_check(pass_number)
                await write_summary(conn, case, summary)
                return summary

        # The agent's tool calls appear on the activity board while it runs (SPEC-29).
        live = activity.LIVE_STEPS.set(activity.LiveSteps(self._db, tenant_id, case_id))
        # The run's trail is saved whether or not anyone is watching (SPEC-33).
        run_id = run_id_for(facts.case_id, facts.case_version, 1)
        trail = RunTrail(
            self._db,
            facts,
            run_id,
            max_events=self._settings.run_events_max,
            max_chars=self._settings.thought_max_chars,
        )
        await trail.start(pass_number)
        trail_token = RUN_TRAIL.set(trail)
        try:
            run = await self._harness.run(
                facts,
                self._services(facts),
                run_id=run_id,
                clock=self._clock,
                tool_overrides=overrides or None,
                outside_tools=outside,
            )
        finally:
            RUN_TRAIL.reset(trail_token)
            activity.LIVE_STEPS.reset(live)

        if run.outcome is RunOutcome.MODEL_UNAVAILABLE:
            await self._park(tenant_id, facts, run, pass_number)
            raise CaseParked(f"no model available for {case_id}: {run.error}")

        proposal = run.proposal if run.proposal is not None else system_proposal(run)
        summary = summarise(run, facts, pass_number, proposal)
        if run.proposal is None:
            summary.citations = sorted({*summary.citations, run.citation})
        if self._verifier is not None and eligible(run):
            # The second check before Ready (SPEC-34): a step of the pass, never of the agent.
            # Its record is part of the summary, so a redelivered pass reuses it.
            if self._verifier.mode is VerifierMode.OFF:
                summary.verifier = await self._verifier.off(trail)
            else:
                summary.verifier = await self._verifier.check(
                    run, facts, trail=trail, today=self._clock().date().isoformat()
                )
                summary.forced_reasons = [
                    *summary.forced_reasons,
                    *record_reasons(summary.verifier, run),
                ]
        async with self._db.transaction(tenant_id) as conn:
            again = await load_summary(conn, case_id, pass_number)
            if again is not None:  # another worker finished the same pass first
                return again
            await persist_pass(conn, facts, run, summary)
            await activity.trace_card(conn, case_id, run.trace_id)
        return summary

    async def _park(
        self, tenant_id: str, facts: CaseFacts, run: AgentRun, pass_number: int
    ) -> None:
        async with self._db.transaction(tenant_id) as conn:
            case = await cases.get_case(conn, facts.case_id, lock=True)
            if case is None:
                return
            await record_run(conn, facts, run)
            await activity.case_finish_stage(
                conn,
                facts.case_id,
                ActivityStage.AGENT,
                status=ActivityStepStatus.WARNING,
                detail="No model is available; the case waits and tries again",
            )
            first = (
                await conn.execute(
                    text(
                        """
                        SELECT min(created_at) FROM case_events
                         WHERE case_id = :case AND type = 'model_unavailable'
                           AND payload ->> 'pass' = :pass
                        """
                    ),
                    {"case": facts.case_id, "pass": str(pass_number)},
                )
            ).scalar_one_or_none()
            if first is None:
                await cases.append_event(
                    conn,
                    case,
                    "model_unavailable",
                    "No model is available; the case waits in Checking and is retried",
                    payload={"pass": pass_number, "run_id": str(run.run_id)},
                )
                return
            waited = self._clock() - first
            limit = timedelta(minutes=self._settings.model_unavailable_alert_minutes)
            alerted = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM case_events WHERE case_id = :case "
                        "AND type = 'model_unavailable_alert' AND payload ->> 'pass' = :pass"
                    ),
                    {"case": facts.case_id, "pass": str(pass_number)},
                )
            ).first()
            if waited > limit and alerted is None:
                log.error(
                    "case parked as model unavailable for too long",
                    extra={"alert": "model_unavailable", "case_id": facts.case_id},
                )
                # The Grafana alert "case parked as model unavailable" fires on this (R21-5).
                m.model_unavailable_alerts.add(1, {"client_id": facts.client_id})
                await cases.append_event(
                    conn,
                    case,
                    "model_unavailable_alert",
                    f"Still no model after {int(waited.total_seconds() // 60)} minutes; "
                    "engineering is alerted",
                    payload={"pass": pass_number},
                )
