"""What one agent run produced, kept by the harness (architecture section 9).

Tools write here as they run: each tool call, every document reading, every code-check result,
every policy chunk retrieved, every "no rule found", every draft and every review request.
The citation guard checks a proposal against it (a reason may cite only what this run actually
retrieved or computed), and the gate and the run's accounting read it after the run.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from lanyard_contracts.api import RetrievedChunk
from lanyard_contracts.case import Reason
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.documents import CheckResult, Extraction
from lanyard_read_document import FileReading


@dataclass(frozen=True)
class ToolCall:
    name: str
    version: str
    outcome: str
    duration_ms: int


@dataclass(frozen=True)
class DraftItem:
    """One thing the candidate must send, and why (no technical detail for infected files)."""

    problem: str
    requirement_id: str | None = None
    file_id: str | None = None


@dataclass(frozen=True)
class Draft:
    """A drafted email. Sending is an action that needs approval; the harness picks the
    recipients from the case, never from the model or a document (R14-3)."""

    draft_id: str
    purpose: EmailPurpose
    recipient: str  # "candidate" or "client_hr"
    to: tuple[str, ...]
    subject: str
    body: str
    items: tuple[DraftItem, ...]
    template: str
    degraded: bool = False


@dataclass(frozen=True)
class NoRuleFound:
    query: str
    requirement_id: str | None


MISTAKE_OUTCOMES = frozenset({"ToolError", "ToolNotEnabled"})
"""Outcomes that mean the model called a tool wrongly, not that the tool is broken. Their
subclasses `ToolTimeout` and `ToolUnavailable` report under their own names, so they stay
outages."""

MUST_LAND_TOOLS = frozenset({"request_human_review"})
"""Signal tools whose intent must not be lost when every attempt was refused."""


@dataclass
class RunRecorder:
    tool_calls: list[ToolCall] = field(default_factory=list)
    readings: dict[UUID, FileReading] = field(default_factory=dict)
    """File ID (or email ID) to its reading. The photos of one upload share one reading, kept
    under each photo's file ID (SPEC-37); `unique_readings` gives each reading once."""
    in_flight: dict[UUID, asyncio.Future[FileReading]] = field(default_factory=dict)
    """A photo set being read, by each photo's file ID: parallel calls for photos of one set
    wait for the same read, so the model is never called twice for it."""
    extractions: dict[UUID, Extraction] = field(default_factory=dict)
    """Reader document ID to its extraction, across every file read."""
    document_file: dict[UUID, UUID] = field(default_factory=dict)
    """Reader document ID to the file (or email) it came from."""
    checks: dict[str, CheckResult] = field(default_factory=dict)
    chunks: dict[str, RetrievedChunk] = field(default_factory=dict)
    no_rule_found: list[NoRuleFound] = field(default_factory=list)
    drafts: dict[str, Draft] = field(default_factory=dict)
    review_requests: list[Reason] = field(default_factory=list)
    proposals: list[Any] = field(default_factory=list)
    """Each `propose_route` input the guard accepted (the last one ends the run)."""
    rejections: list[list[str]] = field(default_factory=list)
    """Problems the citation guard found in rejected proposals."""
    suggestions_refused: list[str] = field(default_factory=list)
    """Document suggestions code did not keep from the accepted proposal (SPEC-37)."""
    tool_errors: list[str] = field(default_factory=list)
    """Outages: a timeout, a service down behind a tool, or a crash. Each forces review."""
    tool_mistakes: list[str] = field(default_factory=list)
    """Calls the tool refused as the model's own mistake (`ToolError`: a wrong document, an
    unknown citation). The model reads the message and retries; these never force review."""
    degraded_reasons: list[str] = field(default_factory=list)
    index_versions: dict[str, str] = field(default_factory=dict)
    budget_hit: str | None = None
    searched_requirements: set[str] = field(default_factory=set)

    # ----------------------------------------------------------------------------- tool hook

    def tool_called(self, name: str, version: str, outcome: str, duration_ms: int) -> None:
        self.tool_calls.append(ToolCall(name, version, outcome, duration_ms))
        if outcome == "ok":
            return
        if outcome in MISTAKE_OUTCOMES:
            self.tool_mistakes.append(f"{name}: {outcome}")
        else:
            self.tool_errors.append(f"{name}: {outcome}")

    def outages(self) -> list[str]:
        """What the gate treats as a system issue: every outage, plus a signal tool the model
        tried and never got through (a review it asked for must not be lost to a typo in a
        citation). A required check that never succeeds is caught by the gate on its own
        (REQUIRED_CHECK_NOT_RUN), so other mistakes are not outages."""
        landed = self.tools_called
        lost = sorted(
            {
                entry.split(":", 1)[0]
                for entry in self.tool_mistakes
                if entry.split(":", 1)[0] in MUST_LAND_TOOLS
            }
            - landed
        )
        return [*self.tool_errors, *(f"{name}: never recorded" for name in lost)]

    # ----------------------------------------------------------------------------- facts

    @property
    def tools_called(self) -> frozenset[str]:
        return frozenset(c.name for c in self.tool_calls if c.outcome == "ok")

    @property
    def tool_versions(self) -> dict[str, str]:
        return {c.name: c.version for c in self.tool_calls}

    def add_checks(self, checks: list[CheckResult] | tuple[CheckResult, ...]) -> None:
        for check in checks:
            self.checks[check.check_id] = check

    def unique_readings(self) -> list[FileReading]:
        """Each reading once, in the order first recorded."""
        seen: dict[int, FileReading] = {}
        for reading in self.readings.values():
            seen.setdefault(id(reading), reading)
        return list(seen.values())

    def documents_of_file(self, file_id: UUID) -> list[Extraction]:
        """The documents this run read that span the file: one file can hold several, and a
        document across photos belongs to each of its photos."""
        reading = self.readings.get(file_id)
        if reading is None:
            return []
        return [
            d.extraction
            for d in reading.documents
            if file_id in d.extraction.file_ids or reading.file_ids == (file_id,)
        ]

    def record_reading(self, key: UUID, reading: FileReading) -> None:
        for file_id in reading.file_ids:
            if file_id != key:
                self.readings[file_id] = reading
        self.readings[key] = reading
        for document in reading.documents:
            extraction = document.extraction
            self.extractions[extraction.document_id] = extraction
            self.document_file[extraction.document_id] = (
                extraction.file_id if extraction.file_id in reading.file_ids else key
            )
            self.add_checks(list(document.checks))
            for name in type(extraction.data).model_fields:
                value = getattr(extraction.data, name, None)
                for check in getattr(value, "checks", None) or []:
                    self.checks[check.check_id] = check
        self.add_checks(list(reading.checks))
        self.add_checks([c.result for c in reading.consistency])

    def mark_degraded(self, reason: str) -> None:
        if reason not in self.degraded_reasons:
            self.degraded_reasons.append(reason)

    def citable(self, harness_ids: frozenset[str]) -> frozenset[str]:
        """Every ID a reason may cite in this run."""
        ids = set(harness_ids) | set(self.checks) | set(self.chunks)
        ids |= {f"document:{d}" for d in self.extractions}
        ids |= {f"document:{f}" for f in self.readings}
        for reason in self.review_requests:
            ids.update(reason.citations)
        return frozenset(ids)

    def cited_texts(self, citation: str) -> list[str]:
        """The text a citation stands for, to check quoted words against (citation guard)."""
        if citation in self.chunks:
            return [self.chunks[citation].text]
        if citation in self.checks:
            detail = self.checks[citation].detail
            return [detail] if detail else []
        if citation.startswith("document:"):
            try:
                key = UUID(citation.removeprefix("document:"))
            except ValueError:
                return []
            extraction = self.extractions.get(key)
            extractions = [extraction] if extraction else []
            reading = self.readings.get(key)
            if reading is not None:
                extractions += reading.extractions
            return [q for e in extractions for q in evidence_quotes(e)]
        return []


def evidence_quotes(extraction: Extraction) -> list[str]:
    quotes = []
    for name in type(extraction.data).model_fields:
        value = getattr(extraction.data, name, None)
        evidence = getattr(value, "evidence", None)
        if evidence is not None:
            quotes.append(evidence.quote)
    return quotes
