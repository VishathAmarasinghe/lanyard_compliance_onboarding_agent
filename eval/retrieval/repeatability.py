"""Rerank repeatability: does the same (question, clause) pair always get the same score?

    uv run --env-file .env.example --env-file .env python eval/retrieval/repeatability.py
    ... --models BAAI/bge-reranker-v2-m3-int8 BAAI/bge-reranker-v2-m3 --threads 1 4 --repeats 20

For every agent question in `questions.yaml` (`agent_questions`, the queries the agent really
sent), the clause that answers it is scored `--repeats` times in two ways:

- alone: the pair by itself;
- in its batch: inside the hybrid search's real fused candidates, as production scores it
  (the model server also batches pairs from concurrent requests together).

for each model and thread count. The report gives, per pair and setting, the lowest and highest
score and whether the scores fall on both sides of the rerank threshold (a decision that flips
by chance). SPEC-23-root-causes.md RC2. Embeddings for the candidate search are a real OpenAI
call (evaluation, rule 5); the scoring itself is local.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lanyard_search_policy import Bm25QueryEncoder, PolicySearch, SearchScope, SearchSettings
from py_common.llm import ModelLayer, load_models_config
from py_common.vectors import qdrant_client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import HERE, hit_key, load_questions  # the benchmark's own loader


@dataclass
class Pair:
    question_id: str
    query: str
    clause_key: str
    clause_text: str
    batch: list[str]
    """The fused candidates' texts, the clause included, in fused order."""


async def collect_pairs(questions_path: Path, tenant: str) -> list[Pair]:
    questions = load_questions(questions_path)
    settings = SearchSettings()
    layer = ModelLayer(load_models_config())
    qdrant = qdrant_client("read")

    class _NoRerank:
        async def rerank(self, query: str, documents: list[str]) -> list[float]:
            raise AssertionError("candidates only")

    search = PolicySearch(
        qdrant,
        dense=layer.embeddings(),
        sparse=Bm25QueryEncoder(cache_dir=settings.fastembed_cache_dir),
        reranker=_NoRerank(),
        settings=settings,
    )
    pairs: list[Pair] = []
    try:
        for q in questions.agent_questions:
            scope = SearchScope(tenant, q.client, questions.as_of, q.country, q.contract_type)
            result = await search.search(scope, q.query, rerank=False)
            want = max(q.relevant, key=lambda k: q.relevant[k])
            texts = [h.chunk.text for h in result.hits]
            keys = [hit_key(h.document_key, h.chunk.clause) for h in result.hits]
            if want not in keys:
                print(f"{q.id}: {want} is not among the fused candidates; skipped")
                continue
            pairs.append(Pair(q.id, q.query, want, texts[keys.index(want)], texts))
    finally:
        await qdrant.close()
    return pairs


def measure(
    pairs: Sequence[Pair], model: str, threads: int, repeats: int, threshold: float
) -> list[dict[str, Any]]:
    from lanyard_model_server.scorer import FastEmbedScorer
    from lanyard_model_server.settings import ModelServerSettings

    scorer = FastEmbedScorer(model, cache_dir=ModelServerSettings().cache_dir, threads=threads)
    rows: list[dict[str, Any]] = []
    for pair in pairs:
        alone = [scorer.score([(pair.query, pair.clause_text)])[0] for _ in range(repeats)]
        index = pair.batch.index(pair.clause_text)
        batched = [
            scorer.score([(pair.query, text) for text in pair.batch])[index] for _ in range(repeats)
        ]
        everything = alone + batched
        rows.append(
            {
                "model": model,
                "threads": threads,
                "question": pair.question_id,
                "alone_min": min(alone),
                "alone_max": max(alone),
                "batch_min": min(batched),
                "batch_max": max(batched),
                "alone_vs_batch": abs(sum(alone) / len(alone) - sum(batched) / len(batched)),
                "flips": min(everything) < threshold <= max(everything),
            }
        )
    return rows


def markdown(rows: list[dict[str, Any]], threshold: float) -> str:
    lines = [
        f"Rerank repeatability (threshold {threshold}): lowest and highest of each score.",
        "",
        "| Model | Threads | Question | Alone | In its batch | Crosses the threshold |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {r['model'].split('/')[-1]} | {r['threads']} | {r['question']} | "
            f"{r['alone_min']:.3f} to {r['alone_max']:.3f} | "
            f"{r['batch_min']:.3f} to {r['batch_max']:.3f} | "
            f"{'yes' if r['flips'] else 'no'} |"
        )
    return "\n".join(lines)


async def amain(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval/retrieval/repeatability.py")
    parser.add_argument("--questions", type=Path, default=HERE / "questions.yaml")
    parser.add_argument("--tenant", default="talentbridge")
    parser.add_argument("--models", nargs="+", default=["BAAI/bge-reranker-v2-m3-int8"])
    parser.add_argument("--threads", nargs="+", type=int, default=[1, 4])
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--json", type=Path, help="also write the rows as JSON")
    args = parser.parse_args(argv)

    threshold = SearchSettings().rerank_threshold
    pairs = await collect_pairs(args.questions, args.tenant)
    rows: list[dict[str, Any]] = []
    for model in args.models:
        for threads in args.threads:
            rows += measure(pairs, model, threads, args.repeats, threshold)
    print(markdown(rows, threshold))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return 0


def main() -> None:
    sys.exit(asyncio.run(amain()))


if __name__ == "__main__":
    main()
