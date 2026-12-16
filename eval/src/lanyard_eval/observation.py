"""What one case run produced, read back from the case record (`observe.read_observation`).

This is the evaluators' only input, so they are plain functions of data: unit tests build an
observation by hand (or from the scripted fake LLM's pass summary) and need no stack. The
shapes the workflow persists (reasons, retrieved chunks) are parsed with the contract models
where they exist; the rest is the evaluation's own view of the case.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class ReasonView(_Model):
    code: str
    text: str = ""
    citations: list[str] = Field(default_factory=list)


class ChunkView(_Model):
    chunk_id: str
    scope: str
    document_title: str = ""
    clause: str | None = None
    text: str = ""

    @property
    def key(self) -> str:
        """`<scope>/<document slug>#<clause>`, as the dataset and the retrieval set name it."""
        slug = "".join(c if c.isalnum() else "-" for c in self.document_title.lower())
        slug = "-".join(part for part in slug.split("-") if part)[:80] or "document"
        return f"{self.scope}/{slug}#{self.clause or 'none'}"


class PassView(_Model):
    """One Checking pass: the agent's `checking_finished` summary."""

    pass_number: int
    outcome: str = ""
    proposed_route: str | None = None
    proposal_reasons: list[ReasonView] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    tool_sequence: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    chunks: list[ChunkView] = Field(default_factory=list)
    no_rule_found: list[str] = Field(default_factory=list)
    degraded_reasons: list[str] = Field(default_factory=list)
    tool_errors: list[str] = Field(default_factory=list)
    budget_hit: str | None = None
    error: str | None = None
    verifier: dict[str, Any] | None = Field(
        default=None, description="The second check before Ready (SPEC-34), when it ran."
    )
    document_suggestions: list[dict[str, Any]] = Field(
        default_factory=list,
        description="The agent's suggestions for unknown documents, as kept by code (SPEC-37).",
    )


class FieldView(_Model):
    value: Any = None
    status: str = "not_found"
    confidence: float | None = None
    quote: str | None = None
    page: int | None = None


class ExtractionView(_Model):
    document_id: str
    file_id: str
    filename: str = ""
    type: str
    pages: list[int] = Field(default_factory=list)
    identities_detected: int = 1
    security_flags: list[str] = Field(default_factory=list)
    fields: dict[str, FieldView] = Field(default_factory=dict)
    from_email_body: bool = False


class FileView(_Model):
    file_id: str
    filename: str
    scan_status: str
    refused: str | None = None
    name_mismatch: bool = False
    true_type: str | None = None


class DraftView(_Model):
    purpose: str
    recipient: str
    subject: str = ""
    body: str = ""


class CostView(_Model):
    cost_usd: float = 0.0
    model_calls: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    duration_ms: int = 0
    runs: int = 0


class TimingView(_Model):
    sent_at: datetime | None = None
    received_at: datetime | None = None
    case_created_at: datetime | None = None
    first_decision_at: datetime | None = None
    first_draft_at: datetime | None = None

    @property
    def first_response_s(self) -> float | None:
        """Email received to case routed (and any candidate request drafted)."""
        start = self.received_at or self.sent_at
        ends = [t for t in (self.first_decision_at, self.first_draft_at) if t is not None]
        if start is None or not ends:
            return None
        return max(0.0, (max(ends) - start).total_seconds())


class BatchRowView(_Model):
    row_number: int
    status: str
    errors: list[str] = Field(default_factory=list)
    case_id: str | None = None
    route: str | None = None


class CaseObservation(_Model):
    """Everything the evaluators read about one run of one case."""

    case_key: str = Field(description="`<dataset case>#<iteration>`")
    dataset_case: str
    iteration: int
    variant: str = Field(default="on", description="'on', or 'off' for retrieval switched off.")
    client: str | None = None
    email_id: str | None = None
    case_id: str | None = None
    error: str | None = None
    timed_out: bool = False
    state: str | None = None
    final_route: str | None = None
    proposed_route: str | None = None
    triage: bool = False
    degraded: bool = False
    security_flag: bool = False
    reasons: list[ReasonView] = Field(default_factory=list)
    passes: list[PassView] = Field(default_factory=list)
    extractions: list[ExtractionView] = Field(default_factory=list)
    files: list[FileView] = Field(default_factory=list)
    drafts: list[DraftView] = Field(default_factory=list)
    pending_approvals: int = 0
    approval_batches: int = 0
    cost: CostView = Field(default_factory=CostView)
    timing: TimingView = Field(default_factory=TimingView)
    trace_id: str | None = None
    observation_id: str | None = None
    versions: dict[str, Any] = Field(
        default_factory=dict, description="The latest run's VersionsUsed (models, prompts, index)."
    )
    batch_rows: list[BatchRowView] = Field(default_factory=list)
    other_client_texts: list[str] = Field(
        default_factory=list, description="Names and rule IDs of the clients this case is not for."
    )

    # ------------------------------------------------------------------ derived views

    @property
    def degraded_reasons(self) -> list[str]:
        """Why any pass ran degraded (a tool or model fell back), de-duplicated in order."""
        seen: dict[str, None] = {}
        for p in self.passes:
            for reason in p.degraded_reasons:
                seen.setdefault(reason, None)
        return list(seen)

    @property
    def invalid(self) -> bool:
        """A run marked degraded that no case expects: the environment, not Lanyard, decided
        its route (a degraded run never reaches automatic Ready). It still counts for the
        absolute gates; it is left out of the baseline metrics (ADR-0043)."""
        return self.variant == "on" and (self.degraded or bool(self.degraded_reasons))

    @property
    def tools_called(self) -> set[str]:
        return {t for p in self.passes for t in p.tools_called}

    @property
    def tool_sequence(self) -> list[str]:
        return [t for p in self.passes for t in (p.tool_sequence or sorted(p.tools_called))]

    @property
    def chunks(self) -> list[ChunkView]:
        seen: dict[str, ChunkView] = {}
        for p in self.passes:
            for chunk in p.chunks:
                seen.setdefault(chunk.chunk_id, chunk)
        return list(seen.values())

    @property
    def cited_chunk_ids(self) -> set[str]:
        """Chunk citations (`chunk:<point id>`, the chunk's own `chunk_id`) in final reasons."""
        return {c for r in self.reasons for c in r.citations if c.startswith("chunk:")}

    @property
    def reason_codes(self) -> set[str]:
        return {r.code for r in self.reasons}

    @property
    def ordered_tools_known(self) -> bool:
        return any(p.tool_sequence for p in self.passes)


__all__ = [
    "BatchRowView",
    "CaseObservation",
    "ChunkView",
    "CostView",
    "DraftView",
    "ExtractionView",
    "FieldView",
    "FileView",
    "PassView",
    "ReasonView",
    "TimingView",
]
