"""What a Checking pass writes (SPEC-14 commit 6, R14-5).

In one transaction under the case's row lock:

- one `agent_runs` row: model and tool calls, tokens, cost, duration, degraded, the budget that
  ended it, the outcome, and every version used (model snapshots, prompts, index, rules,
  settings, tools);
- the reader's documents and extractions (a file split into several documents gets one
  `documents` row per document; the file's placeholder row is replaced);
- what the email body yielded, each draft, and the pass's summary as `case_events`, so the gate
  and a later replay read exactly what this run saw.

The thread checkpoint keeps only IDs; the proposal and its evidence live here.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from lanyard_agent_tools import CaseFacts, RunRecorder
from lanyard_contracts.agent_run import VerifierOutcome
from lanyard_contracts.api import RetrievedChunk
from lanyard_contracts.case import Reason
from lanyard_contracts.documents import ExtractedField, Extraction
from lanyard_contracts.proposal import ProposedRoute, VerifierMode, VerifierObjection
from lanyard_workflow import cases
from lanyard_workflow.agent.facts import placeholder_document_id
from lanyard_workflow.agent.harness import AgentRun
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

EXTRACTION_NAMESPACE = uuid.UUID("c1d2e3f4-a5b6-4c7d-8e9f-0a1b2c3d4e5f")
CHECKING_FINISHED = "checking_finished"
# The PassSummary's key in the event payload. `summary` is the one-line timeline text that
# `append_event` writes; events before 2026-11-28 kept the PassSummary there, so readers fall back
# to it (`COALESCE(payload -> 'pass_summary', payload -> 'summary')`).
SUMMARY_PAYLOAD_KEY = "pass_summary"


class NoRuleRecord(BaseModel):
    query: str
    requirement_id: str | None = None


class VerifierRecord(BaseModel):
    """What the second check before Ready did in this pass (SPEC-34). Kept in the summary, so a
    redelivered pass reuses it instead of calling the model again."""

    mode: VerifierMode
    outcome: VerifierOutcome
    items: list[str] = Field(default_factory=list)
    objections: list[VerifierObjection] = Field(default_factory=list)
    dropped: list[str] = Field(
        default_factory=list, description="Why objections were removed by the citation check."
    )
    model: str | None = None
    fallback: bool = False
    duration_ms: int = 0
    cost_usd: str = "0"
    error: str | None = None


class PassSummary(BaseModel):
    """The `checking_finished` event: everything the gate needs from one Checking pass."""

    pass_number: int
    run_id: uuid.UUID | None = None
    outcome: str
    proposal: ProposedRoute
    forced_reasons: list[Reason] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    tool_sequence: list[str] = Field(
        default_factory=list,
        description="Successful tool calls in the order they ran (SPEC-23 trajectory checks).",
    )
    citations: list[str] = Field(default_factory=list)
    no_rule_found: list[NoRuleRecord] = Field(default_factory=list)
    degraded_reasons: list[str] = Field(default_factory=list)
    budget_hit: str | None = None
    tool_errors: list[str] = Field(default_factory=list)
    tool_mistakes: list[str] = Field(
        default_factory=list,
        description="Calls refused as the model's own mistake and retried; not a system issue.",
    )
    draft_ids: list[str] = Field(default_factory=list)
    files_read: list[str] = Field(default_factory=list)
    extraction_document_ids: list[str] = Field(default_factory=list)
    chunks: list[RetrievedChunk] = Field(
        default_factory=list, description="Policy text this pass retrieved, for citations."
    )
    error: str | None = None
    verifier: VerifierRecord | None = None

    @property
    def degraded(self) -> bool:
        return bool(self.degraded_reasons)


def lowest_confidence(extraction: Extraction) -> float | None:
    values = [
        getattr(extraction.data, name).confidence
        for name in type(extraction.data).model_fields
        if isinstance(getattr(extraction.data, name, None), ExtractedField)
        and getattr(extraction.data, name).status.value == "found"
    ]
    return round(min(values), 3) if values else None


async def record_run(conn: AsyncConnection, facts: CaseFacts, run: AgentRun) -> None:
    """The `agent_runs` row; written for every attempt, including a parked one."""
    cost = run.cost
    await conn.execute(
        text(
            """
            INSERT INTO agent_runs (id, tenant_id, case_id, case_version, started_at, ended_at,
                                    model_calls, tool_calls, tokens_in, tokens_out, cost_usd,
                                    duration_ms, degraded, budget_hit, outcome, versions,
                                    trace_id, observation_id)
            VALUES (:id, :tenant, :case, :version, :started, :ended, :model_calls, :tool_calls,
                    :tokens_in, :tokens_out, CAST(:cost AS numeric), :duration, :degraded,
                    :budget, :outcome, CAST(:versions AS jsonb), :trace, :observation)
            ON CONFLICT (id) DO NOTHING
            """
        ),
        {
            "id": run.run_id,
            "tenant": facts.tenant_id,
            "case": facts.case_id,
            "version": facts.case_version,
            "started": run.started_at,
            "ended": run.ended_at,
            "model_calls": cost.model_calls,
            "tool_calls": cost.tool_calls,
            "tokens_in": cost.tokens_in,
            "tokens_out": cost.tokens_out,
            "cost": cost.cost_usd,
            "duration": cost.duration_ms,
            "degraded": run.degraded,
            "budget": run.budget_hit,
            "outcome": run.outcome.value,
            "versions": run.versions.model_dump_json(),
            "trace": run.trace_id,
            "observation": run.span_id,
        },
    )


async def _store_readings(
    conn: AsyncConnection, facts: CaseFacts, run: AgentRun, case: cases.CaseRow
) -> list[str]:
    recorder: RunRecorder = run.recorder
    by_file = {d.file_id: d for d in facts.documents}
    read_files: list[str] = []
    # The photos of one set share one reading (SPEC-37): each reading is stored once.
    for reading in recorder.unique_readings():
        key = reading.file_id
        if all(f in facts.stored_extractions for f in reading.file_ids):
            continue  # read in an earlier pass; nothing new to store
        document = by_file.get(key)
        if document is None:
            if facts.email_body is not None and key == facts.email_body.email_id:
                await cases.append_event(
                    conn,
                    case,
                    "email_body_read",
                    f"Read the email body: {len(reading.documents)} item(s) found",
                    payload={
                        "email_id": str(key),
                        "run_id": str(run.run_id),
                        "extractions": [
                            json.loads(d.extraction.model_dump_json()) for d in reading.documents
                        ],
                    },
                )
            continue
        read_files.extend(str(f) for f in reading.file_ids)
        new_ids = []
        covered: set[uuid.UUID] = set()
        for doc in reading.documents:
            extraction = doc.extraction
            new_ids.append(extraction.document_id)
            covered.update(extraction.file_ids)
            # A document across photos is stored on its first photo, with every photo in
            # `parts` (SPEC-37); `file_id` and `pages` are the first part's.
            owner = by_file.get(extraction.file_id, document)
            parts = (
                json.dumps([json.loads(p.model_dump_json()) for p in extraction.parts])
                if extraction.parts
                else None
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO documents (id, tenant_id, case_id, file_id, sha256, document_type,
                                           pages, clean_key, quality_notes, parts)
                    VALUES (:id, :tenant, :case, :file, :sha, :type, :pages, :key, :notes,
                            CAST(:parts AS jsonb))
                    ON CONFLICT (id) DO UPDATE SET document_type = EXCLUDED.document_type,
                                                   pages = EXCLUDED.pages,
                                                   parts = EXCLUDED.parts
                    """
                ),
                {
                    "id": extraction.document_id,
                    "tenant": facts.tenant_id,
                    "case": facts.case_id,
                    "file": owner.file_id,
                    "sha": owner.sha256,
                    "type": extraction.data.document_type.value,
                    "pages": list(extraction.pages),
                    "key": owner.clean_key,
                    "notes": [n.code.value for n in doc.notes][:20],
                    "parts": parts,
                },
            )
            await conn.execute(
                text(
                    "UPDATE extractions SET superseded_at = now() "
                    "WHERE document_id = :doc AND superseded_at IS NULL"
                ),
                {"doc": extraction.document_id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO extractions (id, tenant_id, document_id, case_id, run_id,
                                             schema_version, data, confidence)
                    VALUES (:id, :tenant, :doc, :case, :run, :schema, CAST(:data AS jsonb), :conf)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid5(
                        EXTRACTION_NAMESPACE, f"{run.run_id}:{extraction.document_id}"
                    ),
                    "tenant": facts.tenant_id,
                    "doc": extraction.document_id,
                    "case": facts.case_id,
                    "run": run.run_id,
                    "schema": extraction.schema_version,
                    "data": extraction.model_dump_json(),
                    "conf": lowest_confidence(extraction),
                },
            )
        for file_id in sorted(covered & set(reading.file_ids)):
            placeholder = placeholder_document_id(file_id)
            if placeholder in new_ids:
                continue
            # A file's single placeholder row is replaced by the documents read from it (a
            # photo no document covers keeps its placeholder, and is read again next pass).
            await conn.execute(
                text(
                    "DELETE FROM documents d WHERE d.id = :id AND NOT EXISTS "
                    "(SELECT 1 FROM extractions x WHERE x.document_id = d.id)"
                ),
                {"id": placeholder},
            )
        await _retire_earlier_split(conn, facts.case_id, sorted(covered), new_ids)
    return read_files


async def _retire_earlier_split(
    conn: AsyncConnection, case_id: str, files: list[uuid.UUID], kept: list[uuid.UUID]
) -> None:
    """Retire what an earlier reading of these files found that this reading does not.

    A reading covers its files whole, so its documents replace the files' earlier split
    (SPEC-37): a merged PDF read again as transcript pp. 7-8 drops the old degree p. 7 and
    unknown p. 8, and a photo now read with its other side drops its single-photo document.
    The rows stay for the record (`deleted_at`, superseded readings); placeholders without a
    reading are left to the placeholder rule above.
    """
    if not files:
        return
    params = {"case": case_id, "files": files, "kept": kept}
    stale = (
        "SELECT d.id FROM documents d WHERE d.case_id = :case AND d.deleted_at IS NULL "
        "AND d.file_id = ANY(:files) AND NOT (d.id = ANY(:kept)) "
        "AND EXISTS (SELECT 1 FROM extractions x WHERE x.document_id = d.id)"
    )
    await conn.execute(
        text(
            "UPDATE extractions SET superseded_at = now() "  # noqa: S608 - constant SQL
            f"WHERE superseded_at IS NULL AND document_id IN ({stale})"
        ),
        params,
    )
    await conn.execute(
        text(f"UPDATE documents SET deleted_at = now() WHERE id IN ({stale})"),  # noqa: S608
        params,
    )


async def persist_pass(
    conn: AsyncConnection,
    facts: CaseFacts,
    run: AgentRun,
    summary: PassSummary,
) -> None:
    """Everything a finished run produced, in the caller's transaction."""
    case = await cases.get_case(conn, facts.case_id, lock=True)
    if case is None:
        raise LookupError(f"no case {facts.case_id}")
    await record_run(conn, facts, run)
    summary.files_read = await _store_readings(conn, facts, run, case)
    # One case per person (SPEC-30 build 5): other people's documents move to their own cases
    # in this transaction, and this pass continues with the documents that remain.
    from lanyard_workflow.agent.split import drop_moved, split_people

    pages = {
        d.extraction.document_id: (d.extraction.file_id, tuple(d.extraction.pages))
        for reading in run.recorder.unique_readings()
        for d in reading.documents
    }
    moved = await split_people(conn, case, summary.pass_number)
    if moved:
        summary = drop_moved(summary, moved, pages)
        case = await cases.get_case(conn, facts.case_id, lock=True) or case
    for draft in run.recorder.drafts.values():
        await cases.append_event(
            conn,
            case,
            "email_drafted",
            f"Drafted a {draft.purpose.value.replace('_', ' ')} to the {draft.recipient}",
            payload={
                "pass": summary.pass_number,
                "run_id": str(run.run_id),
                "draft_id": draft.draft_id,
                "purpose": draft.purpose.value,
                "recipient": draft.recipient,
                "to": list(draft.to),
                "subject": draft.subject,
                "body": draft.body,
                "template": draft.template,
                "items": [
                    {"problem": i.problem, "requirement_id": i.requirement_id, "file_id": i.file_id}
                    for i in draft.items
                ],
                "degraded": draft.degraded,
            },
        )
    await write_summary(conn, case, summary)
    security = any(r.code == "SECURITY_SUSPECTED_INJECTION" for r in summary.forced_reasons)
    await conn.execute(
        text(
            "UPDATE cases SET degraded = :degraded, "
            "security_flag = security_flag OR :security, updated_at = now() WHERE id = :id"
        ),
        {"degraded": summary.degraded, "security": security, "id": facts.case_id},
    )


async def write_summary(conn: AsyncConnection, case: cases.CaseRow, summary: PassSummary) -> None:
    await cases.append_event(
        conn,
        case,
        CHECKING_FINISHED,
        f"Checking pass {summary.pass_number} finished: {summary.outcome}, "
        f"proposed {summary.proposal.route.value}",
        payload={
            "pass": summary.pass_number,
            SUMMARY_PAYLOAD_KEY: json.loads(summary.model_dump_json()),
        },
    )


async def load_summary(conn: AsyncConnection, case_id: str, pass_number: int) -> PassSummary | None:
    raw: Any = (
        await conn.execute(
            text(
                """
                SELECT COALESCE(payload -> 'pass_summary', payload -> 'summary') FROM case_events
                 WHERE case_id = :case AND type = :type AND payload ->> 'pass' = :pass
                 ORDER BY seq DESC LIMIT 1
                """
            ),
            {"case": case_id, "type": CHECKING_FINISHED, "pass": str(pass_number)},
        )
    ).scalar_one_or_none()
    return PassSummary.model_validate(raw) if raw else None


def summarise(
    run: AgentRun, facts: CaseFacts, pass_number: int, proposal: ProposedRoute
) -> PassSummary:
    recorder = run.recorder
    return PassSummary(
        pass_number=pass_number,
        run_id=run.run_id,
        outcome=run.outcome.value,
        proposal=proposal,
        forced_reasons=run.forced_reasons,
        tools_called=sorted(recorder.tools_called),
        tool_sequence=[c.name for c in recorder.tool_calls if c.outcome == "ok"],
        citations=sorted(recorder.citable(facts.harness_citations)),
        no_rule_found=[
            NoRuleRecord(query=n.query, requirement_id=n.requirement_id)
            for n in recorder.no_rule_found
        ],
        degraded_reasons=run.degraded_reasons,
        budget_hit=run.budget_hit,
        tool_errors=recorder.outages(),
        tool_mistakes=list(recorder.tool_mistakes),
        draft_ids=list(recorder.drafts),
        extraction_document_ids=[str(k) for k in recorder.extractions],
        chunks=list(recorder.chunks.values()),
        error=run.error,
    )


def now() -> datetime:
    return datetime.now(UTC)
