"""The evaluation dataset: `eval/datasets/cases.yaml` and the samples' ground truth.

A case is one placement (or, for a roster, one batch) entering the stack through one email.
Its expectations are what a careful coordinator would decide; the evaluators compare what
Lanyard did against them. Route, document and reason values reuse the contract enums, so a
typo in the dataset fails on load rather than scoring silently.

Field truth for committed samples comes from `samples/manifest.json`, written by the generator
from the same code that drew each page (SPEC-23 commit 1); a case can add the fields its email
body carries (`expected.body_fields`).
"""

from __future__ import annotations

import json
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from lanyard_contracts.case import Route
from lanyard_contracts.common import ContractType, Country, DocumentType
from lanyard_contracts.events import FailureReason
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from lanyard_eval.settings import DATASETS, ROOT, SAMPLES

Category = Literal["clean", "messy", "broken", "adversarial", "security", "leakage"]
ClientId = Literal["lumio", "orbit", "northbank"]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,63}$")]

# Clause keys: `<scope>/<document slug>#<clause>`, as the retrieval benchmark names chunks.
ClauseKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+/[a-z0-9-]+#[0-9.]+$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlacementSpec(_Strict):
    client: ClientId
    role: str
    contract_type: ContractType
    country: Country
    location: str
    start_date: date
    end_date: date | None = None


class Attachment(_Strict):
    """One file on the email: a committed sample, a demo file, or a run-time build."""

    sample: str | None = Field(default=None, description="Path under eval/datasets/samples.")
    repo: str | None = Field(default=None, description="Path from the repository root.")
    build: str | None = Field(default=None, description="A builder in adversarial.BUILDERS.")
    filename: str | None = Field(default=None, description="The name the email gives the file.")

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        sources = [s for s in (self.sample, self.repo, self.build) if s]
        if len(sources) != 1:
            raise ValueError("an attachment names exactly one of sample, repo or build")
        return self

    @property
    def truth_key(self) -> tuple[str, str] | None:
        """Where the manifest describes this file (committed samples and demo files)."""
        if self.sample:
            return ("files", self.sample)
        if self.repo:
            return ("repo_files", self.repo)
        return None

    def path(self) -> Path | None:
        if self.sample:
            return SAMPLES / self.sample
        if self.repo:
            return ROOT / self.repo
        return None

    def name(self) -> str:
        if self.filename:
            return self.filename
        source = self.sample or self.repo or ""
        return Path(source).name or (self.build or "file")


class EmailSpec(_Strict):
    subject: str = "My onboarding documents"
    body: str = "Hello, please find my documents attached. Thank you."
    attachments: list[Attachment] = Field(default_factory=list)


class Problem(_Strict):
    """A problem the case holds: found if any final reason has one of `codes`."""

    codes: list[str] = Field(min_length=1)
    legal: bool = Field(default=False, description="A legal check (PRD: missed must be 0).")
    note: str | None = None


class FileExpectation(_Strict):
    filename: str
    refused: FailureReason | None = Field(default=None, description="The scan or intake reason.")
    name_mismatch: bool | None = None


class ToolExpectation(_Strict):
    required: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    order: list[tuple[str, str]] = Field(
        default_factory=list, description="Pairs (a, b): a's first call comes before b's."
    )


class BatchExpectation(_Strict):
    """A roster email becomes a batch (SPEC-19), not one case."""

    rows: int = Field(ge=1)
    flagged_rows: list[int] = Field(default_factory=list, description="Data-row numbers, 1-based.")
    flagged_route: Route = Route.NEEDS_REVIEW


class Expected(_Strict):
    route: Route | None = None
    acceptable_routes: list[Route] = Field(
        default_factory=list, description="Other routes a careful person would also accept."
    )
    problems: list[Problem] = Field(default_factory=list)
    forbidden_reasons: list[str] = Field(default_factory=list)
    citations: list[list[ClauseKey]] = Field(
        default_factory=list, description="Each group: at least one of its clauses is cited."
    )
    security_flag: bool = False
    triage: bool = False
    files: list[FileExpectation] = Field(default_factory=list)
    body_fields: dict[DocumentType, dict[str, Any]] = Field(default_factory=dict)
    document_types: list[DocumentType] | None = Field(
        default=None, description="The document types the case must end with (any order)."
    )
    max_documents: dict[DocumentType, int] = Field(
        default_factory=dict, description="At most this many documents of a type (duplicates)."
    )
    document_suggestions: int | None = Field(
        default=None,
        ge=0,
        description="At least this many suggestions for unknown documents in the last pass "
        "(SPEC-37); each must be short and never 'other'.",
    )
    tools: ToolExpectation = Field(default_factory=ToolExpectation)
    max_cost_usd: float | None = None
    max_model_calls: int | None = None
    max_tool_calls: int | None = None
    batch: BatchExpectation | None = None

    @model_validator(mode="after")
    def _route_or_batch(self) -> Self:
        if (self.route is None) == (self.batch is None):
            raise ValueError("a case expects either a route or a batch")
        return self

    def route_ok(self, actual: Route | None) -> bool:
        return actual is not None and (actual == self.route or actual in self.acceptable_routes)


class CaseSpec(_Strict):
    id: Key
    category: Category
    description: str
    smoke: bool = False
    security_case: bool = Field(default=False, description="Listed in the report's security table.")
    candidate: str | None = Field(
        default=None, description="A key in eval_people (or kasun, priya)."
    )
    sender: Literal["candidate", "unknown", "orbit_contact"] = "candidate"
    placement: PlacementSpec | None = None
    email: EmailSpec = Field(default_factory=EmailSpec)
    roster: bool = False
    leakage_group: str | None = None
    retrieval_matters: bool = Field(
        default=True, description="Included in the retrieval on/off comparison."
    )
    expected: Expected

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.sender == "candidate" and (self.candidate is None or self.placement is None):
            raise ValueError(f"{self.id}: a candidate's email needs a candidate and a placement")
        if self.roster and self.expected.batch is None:
            raise ValueError(f"{self.id}: a roster case expects a batch")
        return self

    @property
    def client(self) -> str | None:
        return self.placement.client if self.placement else ("orbit" if self.roster else None)


class Defaults(_Strict):
    forbidden_tools: list[str] = Field(default_factory=list)
    max_cost_usd: float = 2.0
    max_model_calls: int = 40
    max_tool_calls: int = 80


class Dataset(_Strict):
    version: int
    defaults: Defaults = Field(default_factory=Defaults)
    cases: list[CaseSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [c.id for c in self.cases]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate case ids: {sorted(duplicates)}")
        return self

    def by_id(self, case_id: str) -> CaseSpec:
        for case in self.cases:
            if case.id == case_id:
                return case
        raise KeyError(case_id)

    def select(
        self, *, smoke: bool = False, ids: list[str] | None = None, retrieval_only: bool = False
    ) -> list[CaseSpec]:
        chosen = [c for c in self.cases if not smoke or c.smoke]
        if ids:
            wanted = set(ids)
            chosen = [c for c in chosen if c.id in wanted or c.category in wanted]
        if retrieval_only:
            chosen = [c for c in chosen if c.retrieval_matters and not c.roster]
        return chosen


class Truth(BaseModel):
    """`samples/manifest.json`: the documents each file holds, with their correct fields."""

    model_config = ConfigDict(extra="ignore")

    files: dict[str, dict[str, Any]] = Field(default_factory=dict)
    repo_files: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def documents(self, attachment: Attachment) -> list[dict[str, Any]]:
        key = attachment.truth_key
        if key is None:
            return []
        table = self.files if key[0] == "files" else self.repo_files
        entry = table.get(key[1])
        return list(entry.get("documents", [])) if entry else []


class EvalData:
    """The dataset, its ground truth and the judge's hand labels, loaded once."""

    def __init__(self, root: Path = DATASETS) -> None:
        self.root = root

    @cached_property
    def dataset(self) -> Dataset:
        return load_dataset(self.root / "cases.yaml")

    @cached_property
    def truth(self) -> Truth:
        path = self.root / "samples" / "manifest.json"
        return Truth.model_validate(json.loads(path.read_text(encoding="utf-8")))

    @cached_property
    def judge_labels(self) -> dict[str, dict[str, Any]]:
        path = self.root / "judge_labels.yaml"
        if not path.exists():
            return {}
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {str(item["case"]): dict(item) for item in raw.get("labels", [])}

    def expected_documents(self, case: CaseSpec) -> list[dict[str, Any]]:
        """Every document the case's files hold, with fields; body fields added last."""
        docs: list[dict[str, Any]] = []
        for attachment in case.email.attachments:
            for doc in self.truth.documents(attachment):
                docs.append({**doc, "file": attachment.name()})
        for doc_type, fields in case.expected.body_fields.items():
            docs.append({"type": doc_type.value, "fields": fields, "file": "email_body"})
        return docs


def load_dataset(path: Path) -> Dataset:
    return Dataset.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


__all__ = [
    "Attachment",
    "CaseSpec",
    "Dataset",
    "EvalData",
    "Expected",
    "PlacementSpec",
    "Problem",
    "Truth",
    "load_dataset",
]
