"""Lane choice, fairness, the stub proposal and gate, and the graph export (no database)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date

from lanyard_contracts.case import CaseState, Lane, Priority, Reason, Route
from lanyard_contracts.proposal import ProposedRoute
from lanyard_workflow import export
from lanyard_workflow.lanes import MemorySemaphore, choose_lane, slot_key
from lanyard_workflow.stub import CaseFiles, stub_gate, stub_proposal

TODAY = date(2026, 11, 27)


def test_urgent_inside_the_window_and_roster_children_on_bulk() -> None:
    assert choose_lane(
        start_date=date(2026, 11, 30), urgent_window_days=3, roster_child=False, today=TODAY
    ) == (
        Priority.URGENT,
        Lane.URGENT,
    )
    assert choose_lane(
        start_date=date(2026, 12, 14), urgent_window_days=3, roster_child=False, today=TODAY
    ) == (
        Priority.NORMAL,
        Lane.NORMAL,
    )
    assert (
        choose_lane(
            start_date=date(2026, 11, 28), urgent_window_days=3, roster_child=True, today=TODAY
        )[1]
        is Lane.BULK
    )
    assert (
        choose_lane(start_date=None, urgent_window_days=3, roster_child=False, today=TODAY)[1]
        is Lane.NORMAL
    )


async def test_a_client_surge_never_blocks_another_client() -> None:
    """Cap 2, three workers, ten Orbit cases queued before one Lumio case: Lumio starts before
    the Orbit queue drains, because Orbit cases over the cap are deferred to the back."""
    semaphore = MemorySemaphore()
    queue: list[str] = [f"orbit-{i}" for i in range(10)] + ["lumio-0"]
    started: list[str] = []
    running = 0

    async def worker() -> None:
        nonlocal running
        while queue:
            case = queue.pop(0)
            client = case.split("-")[0]
            token = uuid.uuid4().hex
            if not await semaphore.acquire(
                slot_key("t", Lane.NORMAL, client), token, limit=2, lease_seconds=60
            ):
                queue.append(case)  # deferred round the delay queue
                await asyncio.sleep(0)
                continue
            started.append(case)
            running += 1
            await asyncio.sleep(0.01)
            running -= 1
            await semaphore.release(slot_key("t", Lane.NORMAL, client), token)

    await asyncio.gather(*(worker() for _ in range(3)))
    orbit_started_before_lumio = started.index("lumio-0")
    assert orbit_started_before_lumio <= 3, started
    assert sorted(started) == sorted([f"orbit-{i}" for i in range(10)] + ["lumio-0"])


def test_stub_routes_refusals_links_and_empty_emails_to_the_candidate() -> None:
    refused = CaseFiles(
        passed=1, refused=[(uuid.uuid4(), "payslip.pdf", "encrypted")], link_hosts=[]
    )
    assert stub_proposal(refused, triage=False).route is Route.WAITING_ON_CANDIDATE
    link = CaseFiles(passed=1, refused=[], link_hosts=["drive.google.com"])
    assert stub_proposal(link, triage=False).route is Route.WAITING_ON_CANDIDATE
    empty = CaseFiles(passed=0, refused=[], link_hosts=[])
    assert stub_proposal(empty, triage=False).reasons[0].code == "NO_DOCUMENTS"
    clean = CaseFiles(passed=2, refused=[], link_hosts=[])
    assert stub_proposal(clean, triage=False).route is Route.NEEDS_REVIEW
    assert stub_proposal(refused, triage=True).reasons[0].code == "TRIAGE_PLACEMENT"


def test_the_stub_gate_never_upgrades_a_route() -> None:
    ready = ProposedRoute(
        route=Route.READY, items=[], reasons=[Reason(code="ALL_GOOD", text="ok", citations=["x"])]
    )
    result = stub_gate(ready, CaseState.CHECKING)
    assert result.route is Route.NEEDS_REVIEW
    assert "gate_not_available" in result.conditions
    waiting = ProposedRoute(
        route=Route.WAITING_ON_CANDIDATE,
        items=[],
        reasons=[Reason(code="NEEDS_FILE", text="x", citations=["y"])],
    )
    assert stub_gate(waiting, CaseState.CHECKING).route is Route.WAITING_ON_CANDIDATE
    assert stub_gate(waiting, CaseState.RECEIVED).route is Route.NEEDS_REVIEW


def test_the_graph_export_exists_and_matches_the_code() -> None:
    assert export.main(["--check"]) == 0
    assert "gate -.-> needs_review" in (export.EXPORTS / "case-graph.mmd").read_text()
