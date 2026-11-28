"""Online evaluators (R23-6, architecture section 23): scores on a sample of live agent runs.

    python -m lanyard_eval online --hours 24 --sample 0.1      # make eval-online

For each sampled agent run (a deterministic share by run ID, so a re-run picks the same runs):

- `online.schema_validity`: the stored proposal still validates as a `ProposedRoute`;
- `online.citation_validity`: every reason has a citation, and every chunk it cites was
  retrievable in that run (the citation guard, checked again from the record);
- `online.reason_clarity`: the G-Eval rubric, judged by the provider not under test (only when
  DeepEval is installed; reported, never acted on).

Scores land on the run's `invoke_agent` observation in Langfuse (trace and observation IDs from
`agent_runs`), with a stable score ID, so running the job twice updates rather than duplicates.
Reasons are masked before they go to the judge or to Langfuse.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from lanyard_contracts.proposal import ProposedRoute
from pydantic import ValidationError
from sqlalchemy import text

from lanyard_eval.evaluators.citations import NON_CHUNK_PREFIXES
from lanyard_eval.observation import CaseObservation, ReasonView
from lanyard_eval.settings import EvalSettings
from lanyard_eval.stack import Stack


@dataclass
class OnlineRun:
    run_id: str
    case_id: str
    trace_id: str
    observation_id: str | None
    proposal: dict[str, Any] | None
    citable: list[str]
    route: str | None


@dataclass
class OnlineReport:
    sampled: int = 0
    posted: int = 0
    schema_invalid: list[str] = field(default_factory=list)
    citation_invalid: list[str] = field(default_factory=list)
    judged: int = 0
    skipped_judge: str | None = None


def sampled(run_id: str, share: float) -> bool:
    bucket = int(hashlib.sha256(run_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return bucket < share


def schema_valid(proposal: dict[str, Any] | None) -> bool:
    if proposal is None:
        return False
    try:
        ProposedRoute.model_validate(proposal)
    except ValidationError:
        return False
    return True


def citations_valid(proposal: dict[str, Any] | None, citable: list[str]) -> bool:
    if not proposal:
        return False
    allowed = set(citable)
    for reason in proposal.get("reasons") or []:
        cites = list(reason.get("citations") or [])
        if not cites:
            return False
        for cite in cites:
            if cite.startswith("chunk:") and cite not in allowed:
                return False
            known = cite.startswith(NON_CHUNK_PREFIXES) or cite in allowed
            if not cite.startswith("chunk:") and not known:
                return False
    return True


async def load_runs(stack: Stack, *, hours: float, share: float, limit: int) -> list[OnlineRun]:
    since = datetime.now(UTC) - timedelta(hours=hours)
    async with stack.db() as conn:
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT r.id, r.case_id, r.trace_id, r.observation_id,
                           (SELECT d.proposed FROM decisions d WHERE d.run_id = r.id
                             ORDER BY d.created_at DESC LIMIT 1) AS proposed,
                           (SELECT d.final_route FROM decisions d WHERE d.run_id = r.id
                             ORDER BY d.created_at DESC LIMIT 1) AS route,
                           (SELECT COALESCE(e.payload -> 'pass_summary', e.payload -> 'summary')
                              FROM case_events e
                             WHERE e.case_id = r.case_id AND e.type = 'checking_finished'
                               AND COALESCE(e.payload -> 'pass_summary', e.payload -> 'summary')
                                   ->> 'run_id' = r.id::text
                             ORDER BY e.seq DESC LIMIT 1) AS summary
                      FROM agent_runs r
                     WHERE r.started_at >= :since AND r.trace_id IS NOT NULL
                     ORDER BY r.started_at DESC
                     LIMIT :limit
                    """
                ),
                {"since": since, "limit": limit * 20},
            )
        ).all()
    runs: list[OnlineRun] = []
    for row in rows:
        run_id = str(row.id)
        if not sampled(run_id, share):
            continue
        summary = row.summary if isinstance(row.summary, dict) else json.loads(row.summary or "{}")
        proposal = row.proposed if isinstance(row.proposed, dict) else None
        if proposal is None and summary:
            proposal = summary.get("proposal")
        runs.append(
            OnlineRun(
                run_id=run_id,
                case_id=row.case_id,
                trace_id=row.trace_id,
                observation_id=row.observation_id,
                proposal=proposal,
                citable=list(summary.get("citations") or []),
                route=row.route,
            )
        )
        if len(runs) >= limit:
            break
    return runs


def _score_id(run_id: str, name: str) -> str:
    return hashlib.sha256(f"{run_id}:{name}".encode()).hexdigest()[:32]


async def run_online(
    settings: EvalSettings, *, hours: float = 24.0, share: float = 0.1, limit: int = 200
) -> OnlineReport:
    from lanyard_eval.runner import langfuse_client

    report = OnlineReport()
    async with Stack.open(settings) as stack:
        runs = await load_runs(stack, hours=hours, share=share, limit=limit)
    report.sampled = len(runs)
    langfuse = langfuse_client(settings)
    clarity: dict[str, float] = {}
    if settings.judge and runs:
        from lanyard_eval.judge import judge_run

        observations = [
            CaseObservation(
                case_key=r.run_id,
                dataset_case="online",
                iteration=1,
                final_route=r.route,
                reasons=[
                    ReasonView.model_validate(x) for x in (r.proposal or {}).get("reasons", [])
                ],
            )
            for r in runs
        ]
        judged = await judge_run(
            observations, provider_under_test=settings.provider_under_test, labels={}
        )
        if judged.ran:
            clarity = {
                k: v["reason_clarity"] for k, v in judged.scores.items() if "reason_clarity" in v
            }
            report.judged = len(clarity)
        else:
            report.skipped_judge = judged.skipped
    for run in runs:
        scores = {
            "online.schema_validity": float(schema_valid(run.proposal)),
            "online.citation_validity": float(citations_valid(run.proposal, run.citable)),
        }
        if run.run_id in clarity:
            scores["online.reason_clarity"] = clarity[run.run_id]
        if not scores["online.schema_validity"]:
            report.schema_invalid.append(run.case_id)
        if not scores["online.citation_validity"]:
            report.citation_invalid.append(run.case_id)
        if langfuse is None:
            continue
        for name, value in scores.items():
            langfuse.create_score(
                score_id=_score_id(run.run_id, name),
                trace_id=run.trace_id,
                observation_id=run.observation_id,
                name=name,
                value=value,
                data_type="NUMERIC",
                metadata={"case_id": run.case_id, "source": "lanyard-eval online"},
            )
            report.posted += 1
    if langfuse is not None:
        await asyncio.to_thread(langfuse.flush)
    return report


__all__ = ["OnlineReport", "citations_valid", "run_online", "sampled", "schema_valid"]
