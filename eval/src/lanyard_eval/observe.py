"""Follow a case from its email to a stable route, then read everything the evaluators need.

A case is stable when it rests in a routed state (not Received or Checking), has at least one
decision, and its version has not moved for `EVAL_SETTLE_S` seconds. A roster is stable when
its batch is completed and every row's case is stable. Results are read from the case record
(cases, decisions, case_events, documents, extractions, upload_files, approvals, agent_runs):
the same rows the review screen shows.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_eval.observation import (
    BatchRowView,
    CaseObservation,
    ChunkView,
    CostView,
    DraftView,
    ExtractionView,
    FieldView,
    FileView,
    PassView,
    ReasonView,
    TimingView,
)
from lanyard_eval.stack import Stack

RESTING = ("waiting_on_candidate", "needs_review", "client_signoff", "ready", "closed")


class CaseTimeoutError(TimeoutError):
    """The case did not reach a stable route in time."""


class ScannerStalledError(RuntimeError):
    """A file stayed unscanned for `EVAL_SCAN_STALL_S`: the scanner is not scanning, so no case
    can finish. Not a case result: the runner stops the whole run on it."""


async def _unscanned_for(conn: AsyncConnection, upload_id: Any) -> float:
    """Seconds the upload's oldest still-unscanned file has waited (0 when none waits)."""
    waited = (
        await conn.execute(
            text(
                "SELECT EXTRACT(EPOCH FROM now() - min(created_at)) FROM upload_files "
                "WHERE upload_id = :u AND scan_status = 'pending'"
            ),
            {"u": upload_id},
        )
    ).scalar_one_or_none()
    return float(waited or 0.0)


async def _upload_of(conn: AsyncConnection, email_id: str) -> tuple[Any, str | None, Any]:
    row = (
        await conn.execute(
            text(
                """
                SELECT u.id AS upload_id, u.case_id, e.received_at
                  FROM inbound_emails e LEFT JOIN uploads u ON u.inbound_email_id = e.id
                 WHERE e.id = CAST(:email AS uuid)
                 ORDER BY u.created_at NULLS LAST LIMIT 1
                """
            ),
            {"email": email_id},
        )
    ).first()
    if row is None:
        return None, None, None
    return row.upload_id, row.case_id, row.received_at


async def _batch_of(conn: AsyncConnection, upload_id: Any) -> tuple[Any, str] | None:
    row = (
        await conn.execute(
            text("SELECT id, status FROM batches WHERE upload_id = :u ORDER BY created_at LIMIT 1"),
            {"u": upload_id},
        )
    ).first()
    return (row.id, row.status) if row else None


async def _case_state(conn: AsyncConnection, case_id: str) -> tuple[str, int, int] | None:
    row = (
        await conn.execute(
            text(
                """
                SELECT c.state, c.version,
                       (SELECT count(*) FROM decisions d WHERE d.case_id = c.id) AS decisions
                  FROM cases c WHERE c.id = :case
                """
            ),
            {"case": case_id},
        )
    ).first()
    return (row.state, int(row.version), int(row.decisions)) if row else None


async def wait_for_case(stack: Stack, email_id: str, *, roster: bool) -> tuple[str | None, Any]:
    """The case (or, for a roster, the upload whose batch to follow) the email became."""
    settings = stack.settings
    deadline = time.monotonic() + settings.case_timeout_s
    while time.monotonic() < deadline:
        async with stack.db() as conn:
            upload_id, case_id, _ = await _upload_of(conn, email_id)
            if roster and upload_id is not None and await _batch_of(conn, upload_id):
                return None, upload_id
            if case_id is not None:
                return str(case_id), upload_id
            if upload_id is not None:
                waited = await _unscanned_for(conn, upload_id)
                if waited > settings.scan_stall_s:
                    raise ScannerStalledError(
                        f"a file has waited {waited:.0f}s for the virus scanner (limit "
                        f"{settings.scan_stall_s:.0f}s): the scanner is not scanning. Check "
                        "`docker logs lanyard-scan-worker-1` and ADR-0044"
                    )
        await asyncio.sleep(settings.poll_s)
    raise CaseTimeoutError(
        f"email {email_id} did not become a case in {settings.case_timeout_s:.0f}s"
    )


async def _stable(stack: Stack, case_ids: list[str], deadline: float) -> None:
    settings = stack.settings
    last: dict[str, int] = {}
    since: dict[str, float] = {}
    while time.monotonic() < deadline:
        settled = True
        async with stack.db() as conn:
            for case_id in case_ids:
                state = await _case_state(conn, case_id)
                if state is None or state[0] not in RESTING or state[2] == 0:
                    settled = False
                    since.pop(case_id, None)
                    continue
                if last.get(case_id) != state[1]:
                    last[case_id] = state[1]
                    since[case_id] = time.monotonic()
                if time.monotonic() - since[case_id] < settings.settle_s:
                    settled = False
        if settled:
            return
        await asyncio.sleep(settings.poll_s)
    raise CaseTimeoutError(f"cases {', '.join(case_ids)} did not settle in time")


async def wait_until_stable(stack: Stack, case_id: str) -> None:
    await _stable(stack, [case_id], time.monotonic() + stack.settings.case_timeout_s)


async def wait_for_batch(stack: Stack, upload_id: Any) -> list[str]:
    """Wait for the roster's batch to complete and every row's case to settle."""
    settings = stack.settings
    deadline = time.monotonic() + settings.case_timeout_s
    while time.monotonic() < deadline:
        async with stack.db() as conn:
            batch = await _batch_of(conn, upload_id)
            if batch is not None and batch[1] in ("completed", "failed"):
                rows = (
                    await conn.execute(
                        text(
                            "SELECT case_id FROM batch_rows "
                            "WHERE batch_id = :b AND case_id IS NOT NULL"
                        ),
                        {"b": batch[0]},
                    )
                ).scalars()
                case_ids = [str(c) for c in rows]
                break
        await asyncio.sleep(settings.poll_s)
    else:
        raise CaseTimeoutError(f"roster upload {upload_id} did not finish importing in time")
    if case_ids:
        await _stable(stack, case_ids, deadline)
    return case_ids


# ------------------------------------------------------------------------------- reading


def _reasons(raw: Any) -> list[ReasonView]:
    items = raw if isinstance(raw, list) else json.loads(raw or "[]")
    return [ReasonView.model_validate(r) for r in items if isinstance(r, dict) and r.get("code")]


def _fields(data: dict[str, Any]) -> dict[str, FieldView]:
    out: dict[str, FieldView] = {}
    for name, value in data.items():
        if not isinstance(value, dict) or "status" not in value:
            continue
        evidence = value.get("evidence") or {}
        out[name] = FieldView(
            value=value.get("value"),
            status=str(value.get("status")),
            confidence=value.get("confidence"),
            quote=evidence.get("quote"),
            page=evidence.get("page"),
        )
    return out


def extraction_view(
    raw: dict[str, Any], *, filename: str, from_email_body: bool = False
) -> ExtractionView:
    data = raw.get("data") or {}
    return ExtractionView(
        document_id=str(raw.get("document_id", "")),
        file_id=str(raw.get("file_id", "")),
        filename=filename,
        type=str(data.get("document_type", "unknown")),
        pages=list(raw.get("pages") or []),
        identities_detected=int(raw.get("identities_detected") or 1),
        security_flags=[str(f.get("kind")) for f in raw.get("security_flags") or []],
        fields=_fields(data),
        from_email_body=from_email_body,
    )


def pass_view(summary: dict[str, Any]) -> PassView:
    proposal = summary.get("proposal") or {}
    return PassView(
        pass_number=int(summary.get("pass_number", 0)),
        outcome=str(summary.get("outcome", "")),
        proposed_route=proposal.get("route"),
        proposal_reasons=_reasons(proposal.get("reasons") or []),
        tools_called=list(summary.get("tools_called") or []),
        tool_sequence=list(summary.get("tool_sequence") or []),
        citations=list(summary.get("citations") or []),
        chunks=[ChunkView.model_validate(c) for c in summary.get("chunks") or []],
        no_rule_found=[str(n.get("query", "")) for n in summary.get("no_rule_found") or []],
        degraded_reasons=list(summary.get("degraded_reasons") or []),
        tool_errors=list(summary.get("tool_errors") or []),
        budget_hit=summary.get("budget_hit"),
        error=summary.get("error"),
        verifier=summary.get("verifier") if isinstance(summary.get("verifier"), dict) else None,
        document_suggestions=[
            s for s in proposal.get("document_suggestions") or [] if isinstance(s, dict)
        ],
    )


async def read_observation(
    stack: Stack,
    case_id: str,
    *,
    base: CaseObservation,
    sent_at: datetime | None,
) -> CaseObservation:
    """The case record of one settled case, as a `CaseObservation`."""
    async with stack.db() as conn:
        case = (
            await conn.execute(
                text(
                    "SELECT id, client_id, state, triage, degraded, security_flag, created_at "
                    "FROM cases WHERE id = :case"
                ),
                {"case": case_id},
            )
        ).one()
        decisions = (
            await conn.execute(
                text(
                    "SELECT proposed_route, final_route, reasons, created_at FROM decisions "
                    "WHERE case_id = :case ORDER BY created_at"
                ),
                {"case": case_id},
            )
        ).all()
        events = (
            await conn.execute(
                text(
                    "SELECT seq, type, payload, created_at FROM case_events WHERE case_id = :case "
                    "AND type IN ('checking_finished', 'email_body_read', 'email_drafted') "
                    "ORDER BY seq"
                ),
                {"case": case_id},
            )
        ).all()
        extractions = (
            await conn.execute(
                text(
                    """
                    SELECT x.data, f.filename
                      FROM extractions x
                      JOIN documents d ON d.id = x.document_id
                      JOIN upload_files f ON f.id = d.file_id
                     WHERE x.case_id = :case AND x.superseded_at IS NULL AND d.deleted_at IS NULL
                     ORDER BY f.filename, x.created_at
                    """
                ),
                {"case": case_id},
            )
        ).all()
        files = (
            await conn.execute(
                text(
                    """
                    SELECT f.id, f.filename, f.scan_status, f.scan_failure_reason,
                           f.intake_rejection_reason, f.name_mismatch, f.true_type
                      FROM upload_files f JOIN uploads u ON u.id = f.upload_id
                     WHERE u.case_id = :case ORDER BY f.created_at
                    """
                ),
                {"case": case_id},
            )
        ).all()
        approvals = (
            await conn.execute(
                text(
                    "SELECT count(*) FILTER (WHERE NOT templated) AS single, "
                    "count(*) FILTER (WHERE templated) AS batchable "
                    "FROM approvals WHERE case_id = :case AND status = 'pending'"
                ),
                {"case": case_id},
            )
        ).one()
        runs = (
            await conn.execute(
                text(
                    """
                    SELECT count(*) AS runs, COALESCE(sum(cost_usd), 0) AS cost,
                           COALESCE(sum(model_calls), 0) AS model_calls,
                           COALESCE(sum(tool_calls), 0) AS tool_calls,
                           COALESCE(sum(tokens_in), 0) AS tokens_in,
                           COALESCE(sum(tokens_out), 0) AS tokens_out,
                           COALESCE(sum(duration_ms), 0) AS duration_ms,
                           (SELECT trace_id FROM agent_runs r2 WHERE r2.case_id = :case
                             ORDER BY started_at DESC LIMIT 1) AS trace_id,
                           (SELECT observation_id FROM agent_runs r3 WHERE r3.case_id = :case
                             ORDER BY started_at DESC LIMIT 1) AS observation_id,
                           (SELECT versions FROM agent_runs r4 WHERE r4.case_id = :case
                             ORDER BY started_at DESC LIMIT 1) AS versions
                      FROM agent_runs WHERE case_id = :case
                    """
                ),
                {"case": case_id},
            )
        ).one()
        received = (
            await conn.execute(
                text(
                    "SELECT min(e.received_at) FROM inbound_emails e "
                    "JOIN uploads u ON u.inbound_email_id = e.id WHERE u.case_id = :case"
                ),
                {"case": case_id},
            )
        ).scalar_one_or_none()

    passes: list[PassView] = []
    body_extractions: list[ExtractionView] = []
    drafts: list[DraftView] = []
    first_draft: datetime | None = None
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else json.loads(event.payload)
        if event.type == "checking_finished":
            summary = payload.get("pass_summary") or payload.get("summary")
            if isinstance(summary, dict):
                passes.append(pass_view(summary))
        elif event.type == "email_body_read":
            for raw in payload.get("extractions") or []:
                body_extractions.append(
                    extraction_view(raw, filename="email_body", from_email_body=True)
                )
        elif event.type == "email_drafted":
            first_draft = first_draft or event.created_at
            drafts.append(
                DraftView(
                    purpose=str(payload.get("purpose", "")),
                    recipient=str(payload.get("recipient", "")),
                    subject=str(payload.get("subject", "")),
                    body=str(payload.get("body", "")),
                )
            )
    latest = decisions[-1] if decisions else None
    observation = base.model_copy(
        update={
            "case_id": case.id,
            "client": case.client_id or base.client,
            "state": case.state,
            "final_route": latest.final_route if latest else None,
            "proposed_route": latest.proposed_route if latest else None,
            "triage": bool(case.triage),
            "degraded": bool(case.degraded),
            "security_flag": bool(case.security_flag),
            "reasons": _reasons(latest.reasons) if latest else [],
            "passes": passes,
            "extractions": [
                extraction_view(
                    r.data if isinstance(r.data, dict) else json.loads(r.data),
                    filename=r.filename,
                )
                for r in extractions
            ]
            + body_extractions,
            "files": [
                FileView(
                    file_id=str(f.id),
                    filename=f.filename,
                    scan_status=f.scan_status,
                    refused=f.scan_failure_reason or f.intake_rejection_reason,
                    name_mismatch=bool(f.name_mismatch),
                    true_type=f.true_type,
                )
                for f in files
            ],
            "drafts": drafts,
            "pending_approvals": int(approvals.single or 0),
            "approval_batches": int(approvals.batchable or 0),
            "cost": CostView(
                cost_usd=float(runs.cost or 0),
                model_calls=int(runs.model_calls or 0),
                tool_calls=int(runs.tool_calls or 0),
                tokens_in=int(runs.tokens_in or 0),
                tokens_out=int(runs.tokens_out or 0),
                duration_ms=int(runs.duration_ms or 0),
                runs=int(runs.runs or 0),
            ),
            "timing": TimingView(
                sent_at=sent_at,
                received_at=received,
                case_created_at=case.created_at,
                first_decision_at=decisions[0].created_at if decisions else None,
                first_draft_at=first_draft,
            ),
            "trace_id": runs.trace_id,
            "observation_id": runs.observation_id,
            "versions": runs.versions if isinstance(runs.versions, dict) else {},
        }
    )
    return observation


async def read_batch(stack: Stack, upload_id: Any) -> list[BatchRowView]:
    async with stack.db() as conn:
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT r.row_number, r.status, r.errors, r.case_id,
                           (SELECT d.final_route FROM decisions d WHERE d.case_id = r.case_id
                             ORDER BY d.created_at DESC LIMIT 1) AS route
                      FROM batch_rows r JOIN batches b ON b.id = r.batch_id
                     WHERE b.upload_id = :u ORDER BY r.row_number
                    """
                ),
                {"u": upload_id},
            )
        ).all()
    return [
        BatchRowView(
            row_number=int(r.row_number),
            status=r.status,
            errors=[str(e) for e in (r.errors or [])],
            case_id=r.case_id,
            route=r.route,
        )
        for r in rows
    ]


__all__ = [
    "CaseTimeoutError",
    "ScannerStalledError",
    "extraction_view",
    "pass_view",
    "read_batch",
    "read_observation",
    "wait_for_batch",
    "wait_for_case",
    "wait_until_stable",
]
