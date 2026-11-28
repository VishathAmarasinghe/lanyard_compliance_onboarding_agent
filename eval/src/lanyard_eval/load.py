"""The load test (R23-7, architecture section 24, scope P5 "Could"): a burst of synthetic
placements, the drain time per lane, our own overhead, and an urgent case finishing while the
bulk lane is full.

    make eval-load            # LOAD_PLACEMENTS=200 LOAD_URGENT=10 LOAD_ROSTER_ROWS=100

Run it against a stack with `WORKFLOW_AGENT=false`: the checker is then the scripted stand-in
(`StubChecker`), so no model is called and every second measured is Lanyard's own (intake, scan,
workflow, gate, outbox). The stack has no fake-model mode; the stub is the deterministic agent
the workflow ships with (SPEC-23 decisions log).

Steps: create the placements (most normal, a few starting within the urgent window), queue a
large roster from Orbit's contact first so the bulk lane fills, send every placement's email
through Locust against the signed webhook, then watch the database until every case settles and
write `eval/reports/load.md`.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import text

from lanyard_eval.dataset import CaseSpec, EmailSpec, Expected, PlacementSpec
from lanyard_eval.fixtures import create_fixture
from lanyard_eval.settings import EVAL_DIR, REPORTS, EvalSettings
from lanyard_eval.stack import OutboundFile, Stack, build_email

LOCUSTFILE = EVAL_DIR / "load" / "locustfile.py"
PLAN = REPORTS / "load" / "plan.json"


@dataclass
class LoadPlan:
    tag: str
    started_at: str
    emails: list[dict[str, Any]] = field(default_factory=list)


def _working_days_ahead(days: int) -> date:
    day = date.today()
    added = 0
    while added < days:
        day += timedelta(days=1)
        if day.weekday() < 5:
            added += 1
    return day


def _case(index: int, *, urgent: bool) -> CaseSpec:
    start = _working_days_ahead(2) if urgent else _working_days_ahead(30 + index % 20)
    return CaseSpec(
        id=f"load-{'u' if urgent else 'n'}{index:03d}",
        category="clean",
        description="load test placement",
        candidate="nadeesha",
        placement=PlacementSpec.model_validate(
            {
                "client": "lumio",
                "role": "Software Engineer",
                "contract_type": "contractor",
                "country": "LK",
                "location": "Colombo",
                "start_date": start,
            }
        ),
        email=EmailSpec(),
        expected=Expected.model_validate({"route": "needs_review"}),
    )


async def prepare(
    settings: EvalSettings, *, placements: int, urgent: int, roster_rows: int, tag: str
) -> LoadPlan:
    """Fixtures for every placement and the raw emails Locust will send (base64 in the plan)."""
    import base64

    from data.samples.generator.adversarial import roster_with_formula
    from lanyard_eval.settings import SAMPLES

    nic = OutboundFile("nic.pdf", (SAMPLES / "clean-01" / "nic.pdf").read_bytes())
    plan = LoadPlan(tag=tag, started_at=datetime.now(UTC).isoformat())
    async with Stack.open(settings) as stack:
        if roster_rows:
            name, data = roster_with_formula(run_tag=f"load{tag}", rows=roster_rows)
            raw, _ = build_email(
                sender=settings.orbit_contact,
                recipient=settings.mailbox,
                subject="Orbit joiners (load test)",
                body="Please onboard the contractors in the attached roster.",
                files=[OutboundFile(name, data)],
            )
            plan.emails.append({"kind": "roster", "raw": base64.b64encode(raw).decode("ascii")})
        for index in range(placements):
            is_urgent = index < urgent
            case = _case(index, urgent=is_urgent)
            fixture = await create_fixture(stack, case, run_tag=tag, iteration=1, variant="load")
            raw, _ = build_email(
                sender=fixture.sender,
                recipient=settings.mailbox,
                subject="My onboarding documents",
                body="Hello, my NIC is attached.",
                files=[nic],
            )
            plan.emails.append(
                {
                    "kind": "urgent" if is_urgent else "normal",
                    "placement_id": str(fixture.placement_id),
                    "raw": base64.b64encode(raw).decode("ascii"),
                }
            )
    PLAN.parent.mkdir(parents=True, exist_ok=True)
    PLAN.write_text(json.dumps(plan.__dict__), encoding="utf-8")
    return plan


def run_locust(*, users: int, spawn_rate: int, max_minutes: int) -> int:
    """Locust, headless, from the layered environment (eval/requirements-load.txt)."""
    command = [
        sys.executable,
        "-m",
        "locust",
        "-f",
        str(LOCUSTFILE),
        "--headless",
        "-u",
        str(users),
        "-r",
        str(spawn_rate),
        "--run-time",
        f"{max_minutes}m",
        "--host",
        EvalSettings().api_url,
        "--only-summary",
    ]
    env = {**os.environ, "LANYARD_LOAD_PLAN": str(PLAN)}
    return subprocess.run(command, env=env, check=False).returncode  # noqa: S603


async def drain(settings: EvalSettings, plan: LoadPlan, *, timeout_s: float) -> dict[str, Any]:
    """Wait until every case of the run is routed; measure per lane."""
    deadline = time.monotonic() + timeout_s
    pattern = f"EVAL-{plan.tag.upper()}-%"
    async with Stack.open(settings) as stack:
        rows: list[Any] = []
        while time.monotonic() < deadline:
            async with stack.db() as conn:
                rows = list(
                    (
                        await conn.execute(
                            text(
                                """
                                SELECT c.id, c.lane, c.state, c.created_at,
                                       (SELECT min(d.created_at) FROM decisions d
                                         WHERE d.case_id = c.id) AS decided_at,
                                       (SELECT min(e.received_at) FROM inbound_emails e
                                          JOIN uploads u ON u.inbound_email_id = e.id
                                         WHERE u.case_id = c.id) AS received_at,
                                       (SELECT COALESCE(sum(r.duration_ms), 0) FROM agent_runs r
                                         WHERE r.case_id = c.id) AS agent_ms
                                  FROM cases c
                                  LEFT JOIN placements p ON p.id = c.placement_id
                                 WHERE p.external_ref LIKE :p
                                    OR c.id IN (SELECT r.case_id FROM batch_rows r
                                                  JOIN batches b ON b.id = r.batch_id
                                                  JOIN uploads u ON u.id = b.upload_id
                                                 WHERE u.created_at >= :since)
                                """
                            ),
                            {"p": pattern, "since": datetime.fromisoformat(plan.started_at)},
                        )
                    ).all()
                )
            expected = sum(1 for e in plan.emails if e["kind"] != "roster")
            settled = [r for r in rows if r.decided_at is not None]
            if len(settled) >= expected and all(r.decided_at for r in rows):
                break
            await asyncio.sleep(settings.poll_s)
    return summarise_lanes(rows, started_at=datetime.fromisoformat(plan.started_at))


def summarise_lanes(rows: list[Any], *, started_at: datetime) -> dict[str, Any]:
    lanes: dict[str, Any] = {}
    for lane in ("urgent", "normal", "bulk"):
        mine = [r for r in rows if r.lane == lane]
        done = [r for r in mine if r.decided_at is not None]
        latencies = [(r.decided_at - (r.received_at or r.created_at)).total_seconds() for r in done]
        overhead = [
            max(0.0, lat - float(r.agent_ms or 0) / 1000.0)
            for r, lat in zip(done, latencies, strict=True)
        ]
        lanes[lane] = {
            "cases": len(mine),
            "settled": len(done),
            "drain_s": (
                (max(r.decided_at for r in done) - started_at).total_seconds() if done else None
            ),
            "p50_s": statistics.median(latencies) if latencies else None,
            "p95_s": (sorted(latencies)[int(0.95 * (len(latencies) - 1))] if latencies else None),
            "overhead_p50_s": statistics.median(overhead) if overhead else None,
            "last_decided_at": max(r.decided_at for r in done).isoformat() if done else None,
        }
    urgent_done = lanes["urgent"]["last_decided_at"]
    bulk_done = lanes["bulk"]["last_decided_at"]
    lanes["urgent_before_bulk_drained"] = bool(
        urgent_done and bulk_done and urgent_done < bulk_done
    )
    return lanes


def markdown(result: dict[str, Any], *, placements: int, roster_rows: int, locust_rc: int) -> str:
    def s(value: Any) -> str:
        return "n/a" if value is None else f"{value:.1f} s"

    lines = [
        "# Load test (SPEC-23 R23-7)",
        "",
        f"{placements} placements by email plus a {roster_rows}-row roster, sent through the "
        "signed webhook by Locust against a stack with `WORKFLOW_AGENT=false` (no model calls: "
        f"every second is Lanyard's own). Locust exit code {locust_rc}.",
        "",
        "| Lane | Cases | Settled | Drain time | p50 email to route | p95 | Our overhead p50 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for lane in ("urgent", "normal", "bulk"):
        row = result[lane]
        lines.append(
            f"| {lane} | {row['cases']} | {row['settled']} | {s(row['drain_s'])} | "
            f"{s(row['p50_s'])} | {s(row['p95_s'])} | {s(row['overhead_p50_s'])} |"
        )
    verdict = "yes" if result["urgent_before_bulk_drained"] else "NO"
    lines += ["", f"An urgent case finished while the bulk lane was still draining: {verdict}."]
    return "\n".join(lines) + "\n"


def main_load(
    *, placements: int, urgent: int, roster_rows: int, users: int, timeout_s: float
) -> int:
    settings = EvalSettings()
    tag = f"ld{int(time.time()) % 100000:05d}"
    plan = asyncio.run(
        prepare(settings, placements=placements, urgent=urgent, roster_rows=roster_rows, tag=tag)
    )
    rc = run_locust(
        users=users, spawn_rate=max(1, users // 2), max_minutes=max(5, placements // 20)
    )
    result = asyncio.run(drain(settings, plan, timeout_s=timeout_s))
    report = markdown(result, placements=placements, roster_rows=roster_rows, locust_rc=rc)
    path = REPORTS / "load.md"
    path.write_text(report, encoding="utf-8")
    (REPORTS / "load" / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(report)
    return 0 if result["urgent"]["settled"] == result["urgent"]["cases"] else 1


__all__ = ["LoadPlan", "drain", "main_load", "markdown", "prepare", "summarise_lanes"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(
        main_load(
            placements=int(os.environ.get("LOAD_PLACEMENTS", "200")),
            urgent=int(os.environ.get("LOAD_URGENT", "10")),
            roster_rows=int(os.environ.get("LOAD_ROSTER_ROWS", "100")),
            users=int(os.environ.get("LOAD_USERS", "20")),
            timeout_s=float(os.environ.get("LOAD_TIMEOUT_S", "3600")),
        )
    )
