"""Citations: the clauses a case should rest on are cited (baseline), and every chunk a reason
cites was really retrieved in that case (absolute: the citation guard must hold)."""

from __future__ import annotations

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.observation import CaseObservation

# Citation namespaces that are not retrieved text: code checks, documents, rules, the gate's own
# conditions, intake facts and the run itself. Only `chunk:` citations must be retrieved chunks.
NON_CHUNK_PREFIXES = (
    "check:",
    "document:",
    "rule:",
    "gate.",
    "gate:",
    "intake:",
    "run:",
    "file:",
    "email:",
    "link:",
    "tool:",
    "batch:",
    "row:",
    "settings:",
    "case:",
)


def cited_clause_keys(observation: CaseObservation) -> set[str]:
    by_id = {c.chunk_id: c for c in observation.chunks}
    return {by_id[c].key for c in observation.cited_chunk_ids if c in by_id}


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    del context
    scores: list[Score] = []
    if observation.final_route is None:
        return scores
    retrieved = {c.chunk_id for c in observation.chunks}
    invalid = sorted(c for c in observation.cited_chunk_ids if c not in retrieved)
    uncited = [r.code for r in observation.reasons if not r.citations]
    ok = not invalid and not uncited
    scores.append(
        Score(
            "citation_validity",
            float(ok),
            ok,
            "absolute",
            "; ".join(
                ([f"not retrieved: {', '.join(invalid)}"] if invalid else [])
                + ([f"no citation: {', '.join(uncited)}"] if uncited else [])
            ),
        )
    )
    groups = case.expected.citations
    if groups:
        cited = cited_clause_keys(observation)
        hit = [g for g in groups if cited.intersection(g)]
        missed = [" | ".join(g) for g in groups if not cited.intersection(g)]
        rate = len(hit) / len(groups)
        scores.append(
            Score(
                "citations",
                rate,
                rate == 1.0,
                "baseline",
                ("missing: " + "; ".join(missed)) if missed else "",
                details={"cited": sorted(cited)},
            )
        )
    return scores
