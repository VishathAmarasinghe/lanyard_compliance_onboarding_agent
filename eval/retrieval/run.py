"""The retrieval benchmark: recall@5, MRR and nDCG@5 for three configurations (SPEC-13).

    uv run --env-file .env python eval/retrieval/run.py               # against `make up`
    uv run --env-file .env python eval/retrieval/run.py --local-reranker

| Configuration | What runs |
| --- | --- |
| dense | Dense top 30 per collection, fused across the client's and shared collections |
| hybrid | Dense and BM25 top 30 each, fused with RRF |
| hybrid+rerank | Hybrid, reranked by `bge-reranker-v2-m3-int8`, threshold applied (production) |

It reads the live collections with the read-only Qdrant key and embeds each question with the
configured embedding model (a real OpenAI call: this is evaluation, rule 5). The reranker is
the model server (`MODEL_SERVER_URL`), or the same model loaded in this process with
`--local-reranker`. The "no rule found" probes are reported separately, for the production
configuration only. Measured, not assumed (architecture section 12).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from lanyard_search_policy import (
    Bm25QueryEncoder,
    HttpReranker,
    PolicySearch,
    SearchResult,
    SearchScope,
    SearchSettings,
)
from py_common.llm import ModelLayer, load_models_config
from py_common.vectors import qdrant_client
from pydantic import BaseModel, ConfigDict, Field

HERE = Path(__file__).resolve().parent
METRICS = ("recall@5", "mrr", "ndcg@5")
CONFIGS: tuple[tuple[str, dict[str, bool]], ...] = (
    ("dense", {"dense": True, "sparse": False, "rerank": False}),
    ("hybrid", {"dense": True, "sparse": True, "rerank": False}),
    ("hybrid+rerank", {"dense": True, "sparse": True, "rerank": True}),
)


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    client: str
    query: str
    country: str | None = None
    contract_type: str | None = None
    relevant: dict[str, int] = Field(default_factory=dict)


class QuestionSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    as_of: date
    questions: list[Question] = Field(min_length=1)
    agent_questions: list[Question] = Field(
        default_factory=list,
        description="The agent's own queries from evaluation runs, verbatim, reported apart.",
    )
    no_rule: list[Question] = Field(default_factory=list)


def load_questions(path: Path) -> QuestionSet:
    return QuestionSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def hit_key(document_key: str, clause: str | None) -> str:
    return f"{document_key}#{clause or 'none'}"


def ranked(result: SearchResult, *, reranked: bool) -> dict[str, float]:
    """The run for one question: chunk key to score, best first (top 5 at most)."""
    out: dict[str, float] = {}
    for position, hit in enumerate(result.hits[:5]):
        key = hit_key(hit.document_key, hit.chunk.clause)
        score = hit.rerank_score if reranked and hit.rerank_score is not None else hit.fused_score
        # Ranx sorts by score; client-first ordering can put a lower score first, so the
        # position breaks the order as the agent sees it.
        out.setdefault(key, float(score) + (5 - position) * 1e-6)
    return out


class _LocalReranker:
    """The model server's scorer in this process (no container needed)."""

    def __init__(self) -> None:
        from lanyard_model_server.scorer import FastEmbedScorer
        from lanyard_model_server.settings import ModelServerSettings

        settings = ModelServerSettings()
        self._scorer = FastEmbedScorer(settings.model, cache_dir=settings.cache_dir)

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        return await asyncio.to_thread(self._scorer.score, [(query, d) for d in documents])


class _TimedReranker:
    """Records how long each rerank call takes, for the report's Environment section
    (ADR-0043: the evaluation reports the reranker model and its latency)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.seconds: list[float] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        started = time.perf_counter()
        try:
            scores: list[float] = await self.inner.rerank(query, documents)
            return scores
        finally:
            self.seconds.append(time.perf_counter() - started)

    def summary(self, *, mode: str) -> dict[str, Any]:
        ordered = sorted(self.seconds)
        p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))] if ordered else None
        return {
            "mode": mode,
            "model": os.environ.get("MODEL_SERVER_MODEL"),
            "calls": len(ordered),
            "median_s": statistics.median(ordered) if ordered else None,
            "p95_s": p95,
        }


@dataclass
class Report:
    metrics: dict[str, dict[str, float]]
    per_question: dict[str, dict[str, float]]
    no_rule: dict[str, bool]
    degraded: list[str]
    agent_metrics: dict[str, dict[str, float]] = field(default_factory=dict)
    agent_found: dict[str, bool] = field(default_factory=dict)
    """Agent question to whether production search (hybrid+rerank) returned any rule."""

    def markdown(self) -> str:
        lines = ["| Configuration | " + " | ".join(METRICS) + " |"]
        lines.append("| --- |" + " --- |" * len(METRICS))
        for name, values in self.metrics.items():
            lines.append(f"| {name} | " + " | ".join(f"{values[m]:.3f}" for m in METRICS) + " |")
        if self.agent_metrics:
            hits = sum(self.agent_found.values())
            lines += [
                "",
                f"The agent's own questions ({len(self.agent_found)}, verbatim from runs):",
            ]
            lines.append("| Configuration | " + " | ".join(METRICS) + " |")
            lines.append("| --- |" + " --- |" * len(METRICS))
            for name, values in self.agent_metrics.items():
                cells = " | ".join(f"{values[m]:.3f}" for m in METRICS)
                lines.append(f"| {name} | {cells} |")
            lines.append(
                f"Agent questions that found a rule (hybrid+rerank): {hits}/{len(self.agent_found)}"
            )
        if self.no_rule:
            passed = sum(self.no_rule.values())
            lines.append("")
            lines.append(f'"No rule found" probes (hybrid+rerank): {passed}/{len(self.no_rule)}')
            for qid, ok in self.no_rule.items():
                lines.append(f"- {qid}: {'no rule found' if ok else 'ANSWERED (wrong)'}")
        if self.degraded:
            lines.append("")
            lines.append("Degraded searches: " + ", ".join(sorted(set(self.degraded))))
        return "\n".join(lines)


async def evaluate(search: PolicySearch, questions: QuestionSet, *, tenant_id: str) -> Report:
    from ranx import Qrels, Run
    from ranx import evaluate as ranx_evaluate

    def scope(q: Question) -> SearchScope:
        return SearchScope(tenant_id, q.client, questions.as_of, q.country, q.contract_type)

    degraded: list[str] = []
    found: dict[str, bool] = {}

    async def score_set(
        items: list[Question],
    ) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
        qrels = Qrels({q.id: dict(q.relevant) for q in items}, name="lanyard-v1")
        metrics: dict[str, dict[str, float]] = {}
        per_question: dict[str, dict[str, float]] = {}
        for name, switches in CONFIGS:
            runs: dict[str, dict[str, float]] = {}
            for q in items:
                result = await search.search(scope(q), q.query, **switches)
                if result.degraded:
                    degraded.append(f"{name}:{q.id}")
                if switches["rerank"]:
                    found[q.id] = not result.no_rule_found
                runs[q.id] = ranked(result, reranked=switches["rerank"]) or {"__none__": 0.0}
            run = Run(runs, name=name)
            scores: Any = ranx_evaluate(qrels, run, list(METRICS), make_comparable=True)
            metrics[name] = {m: float(scores[m]) for m in METRICS}
            per_question[name] = {
                q.id: float(run.scores["mrr"][q.id]) if "mrr" in run.scores else 0.0 for q in items
            }
        return metrics, per_question

    metrics, per_question = await score_set(questions.questions)
    agent_metrics: dict[str, dict[str, float]] = {}
    if questions.agent_questions:
        agent_metrics, _ = await score_set(questions.agent_questions)
    no_rule: dict[str, bool] = {}
    for q in questions.no_rule:
        result = await search.search(scope(q), q.query)
        no_rule[q.id] = result.no_rule_found
    agent_found = {q.id: found[q.id] for q in questions.agent_questions}
    return Report(metrics, per_question, no_rule, degraded, agent_metrics, agent_found)


async def amain(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval/retrieval/run.py")
    parser.add_argument("--questions", type=Path, default=HERE / "questions.yaml")
    parser.add_argument("--tenant", default="talentbridge")
    parser.add_argument("--local-reranker", action="store_true")
    parser.add_argument("--json", type=Path, help="also write the report as JSON")
    args = parser.parse_args(argv)

    questions = load_questions(args.questions)
    settings = SearchSettings()
    layer = ModelLayer(load_models_config())
    qdrant = qdrant_client("read")
    inner: Any = (
        _LocalReranker()
        if args.local_reranker
        else HttpReranker(settings.model_server_url, timeout_s=settings.rerank_timeout_s)
    )
    reranker = _TimedReranker(inner)
    try:
        search = PolicySearch(
            qdrant,
            dense=layer.embeddings(),
            sparse=Bm25QueryEncoder(cache_dir=settings.fastembed_cache_dir),
            reranker=reranker,
            settings=settings,
        )
        report = await evaluate(search, questions, tenant_id=args.tenant)
    finally:
        if isinstance(inner, HttpReranker):
            await inner.aclose()
        await qdrant.close()
    print(f"Retrieval benchmark: {len(questions.questions)} questions, as of {questions.as_of}")
    print(report.markdown())
    rerank = reranker.summary(mode="local" if args.local_reranker else "model server")
    if rerank["calls"]:
        print(
            f"Reranker ({rerank['mode']}, {rerank['model']}): {rerank['calls']} calls, "
            f"median {rerank['median_s']:.1f} s, p95 {rerank['p95_s']:.1f} s"
        )
    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "metrics": report.metrics,
                    "no_rule": report.no_rule,
                    "degraded": report.degraded,
                    "agent_metrics": report.agent_metrics,
                    "agent_found": report.agent_found,
                    "rerank": rerank,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return 0


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
