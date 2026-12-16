"""Field accuracy per document type, and document types (baseline gate).

Each expected document (from the samples manifest, plus fields the email body carries) is
paired with the extraction of the same type that matches it best, preferring one from the same
file. Every expected field then counts as correct, wrong or missing. The report splits accuracy
by document type and by clean versus messy input (PRD success metrics).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.evaluators.normalise import matches
from lanyard_eval.observation import CaseObservation, ExtractionView


def _value(extraction: ExtractionView, name: str) -> Any:
    view = extraction.fields.get(name)
    if view is None or view.status != "found":
        return None
    return view.value


def _agreement(expected: dict[str, Any], extraction: ExtractionView) -> int:
    return sum(
        1 for name, want in expected.items() if matches(name, want, _value(extraction, name))
    )


def pair_documents(
    expected_docs: list[dict[str, Any]], extractions: list[ExtractionView]
) -> list[tuple[dict[str, Any], ExtractionView | None]]:
    """Each expected document with its best extraction (each extraction used at most once)."""
    unused = list(extractions)
    pairs: list[tuple[dict[str, Any], ExtractionView | None]] = []
    for doc in expected_docs:
        candidates = [e for e in unused if e.type == doc["type"]]
        if doc.get("file") == "email_body":
            body = [e for e in candidates if e.from_email_body]
            candidates = body or candidates
        else:
            same_file = [e for e in candidates if e.filename == doc.get("file")]
            candidates = same_file or candidates
        if not candidates:
            pairs.append((doc, None))
            continue
        best = max(candidates, key=lambda e: _agreement(doc.get("fields", {}), e))
        unused.remove(best)
        pairs.append((doc, best))
    return pairs


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    expected_docs = context.data.expected_documents(case)
    if not expected_docs or observation.final_route is None or observation.triage:
        return []  # a case in triage is never read: no placement, so no rules to read against
    scored = [d for d in expected_docs if d.get("fields")]
    pairs = pair_documents(scored, observation.extractions)
    by_type: dict[str, Counter[str]] = {}
    wrong: list[str] = []
    for doc, extraction in pairs:
        tally = by_type.setdefault(doc["type"], Counter())
        for name, want in doc["fields"].items():
            got = _value(extraction, name) if extraction is not None else None
            if matches(name, want, got):
                tally["correct"] += 1
            else:
                tally["missing" if got is None else "wrong"] += 1
                wrong.append(f"{doc['type']}.{name}")
    correct = sum(t["correct"] for t in by_type.values())
    total = sum(sum(t.values()) for t in by_type.values())
    scores: list[Score] = []
    if total:
        rate = correct / total
        scores.append(
            Score(
                "field_accuracy",
                rate,
                rate == 1.0,
                "baseline",
                ", ".join(sorted(set(wrong)))[:500],
                details={
                    "by_type": {k: dict(v) for k, v in by_type.items()},
                    "input": "messy" if case.category == "messy" else "clean",
                },
            )
        )
    # Document types: what the case should end with, when the case says so, else the manifest.
    want_types = (
        [t.value for t in case.expected.document_types]
        if case.expected.document_types is not None
        else [d["type"] for d in expected_docs if d.get("file") != "email_body"]
    )
    if want_types:
        got = Counter(e.type for e in observation.extractions if not e.from_email_body)
        need = Counter(want_types)
        hit = sum(min(got[t], n) for t, n in need.items())
        rate = hit / sum(need.values())
        scores.append(
            Score(
                "document_types",
                rate,
                rate == 1.0,
                "report",
                ", ".join(f"{t}: {got[t]}/{n}" for t, n in need.items() if got[t] < n),
            )
        )
    want = case.expected.document_suggestions
    if want is not None:
        last = observation.passes[-1].document_suggestions if observation.passes else []
        good = [
            s for s in last if s.get("kind") != "other" and 0 < len(str(s.get("label") or "")) <= 60
        ]
        scores.append(
            Score(
                "document_suggestions",
                float(len(good) >= want),
                len(good) >= want,
                "report",
                f"{len(good)} suggestion(s) for unknown documents (at least {want})",
            )
        )
    for doc_type, limit in case.expected.max_documents.items():
        count = sum(1 for e in observation.extractions if e.type == doc_type.value)
        scores.append(
            Score(
                f"duplicates_{doc_type.value}",
                float(count <= limit),
                count <= limit,
                "report",
                f"{count} {doc_type.value} documents (at most {limit})",
            )
        )
    return scores
