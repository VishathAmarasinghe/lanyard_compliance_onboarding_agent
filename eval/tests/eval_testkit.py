"""Builders for evaluation tests: case specs and observations by hand, without a stack."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from lanyard_eval.dataset import CaseSpec, EvalData
from lanyard_eval.evaluators import EvalContext
from lanyard_eval.observation import (
    CaseObservation,
    ChunkView,
    ExtractionView,
    FieldView,
    PassView,
    ReasonView,
    TimingView,
)

DATA = EvalData()
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def context(**kwargs: Any) -> EvalContext:
    return EvalContext(DATA, tuple(DATA.dataset.defaults.forbidden_tools), **kwargs)


def case(case_id: str) -> CaseSpec:
    return DATA.dataset.by_id(case_id)


def chunk(scope: str, title: str, clause: str, text: str = "policy text") -> ChunkView:
    return ChunkView(
        chunk_id=f"chunk:{scope}-{clause}",
        scope=scope,
        document_title=title,
        clause=clause,
        text=text,
    )


LK_IDENTITY = chunk(
    "shared",
    "Sri Lanka onboarding requirements summary",
    "1.1",
    "Two NIC formats are in use and both are accepted.",
)
NORTHBANK_CONSENT = chunk(
    "northbank",
    "Northbank Financial onboarding policy",
    "2.1",
    "Every candidate signs the Northbank background-check consent form.",
)


def field(
    value: Any, quote: str | None = None, *, confidence: float = 0.98, page: int = 1
) -> FieldView:
    return FieldView(
        value=value, status="found", confidence=confidence, quote=quote or str(value), page=page
    )


def extraction(doc_type: str, filename: str, **fields: FieldView) -> ExtractionView:
    return ExtractionView(
        document_id=f"doc-{filename}-{doc_type}",
        file_id=f"file-{filename}",
        filename=filename,
        type=doc_type,
        pages=[1],
        fields=fields,
    )


def observation(
    case_id: str,
    *,
    route: str | None,
    reasons: list[ReasonView] | None = None,
    tools: list[str] | None = None,
    chunks: list[ChunkView] | None = None,
    extractions: list[ExtractionView] | None = None,
    iteration: int = 1,
    **kwargs: Any,
) -> CaseObservation:
    spec = case(case_id)
    tools = tools if tools is not None else ["read_document", "search_policy", "propose_route"]
    return CaseObservation(
        case_key=f"{case_id}#{iteration}",
        dataset_case=case_id,
        iteration=iteration,
        client=spec.client,
        case_id="TB-2026-9001",
        final_route=route,
        reasons=reasons or [ReasonView(code="ALL_SATISFIED", text="ok", citations=["check:x"])],
        passes=[
            PassView(
                pass_number=1,
                tools_called=sorted(set(tools)),
                tool_sequence=list(tools),
                chunks=chunks or [],
            )
        ],
        extractions=extractions or [],
        timing=TimingView(received_at=NOW, first_decision_at=NOW + timedelta(seconds=90)),
        **kwargs,
    )
