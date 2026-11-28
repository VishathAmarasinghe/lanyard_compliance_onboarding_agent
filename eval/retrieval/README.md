# Retrieval benchmark

40 questions asked the way the agent asks them, for one client, with the placement's country
and contract type, as of a start date: 10 from SPEC-13 commit 5 and 30 added in SPEC-23 commit 4,
covering every clause of the six synthetic policies, plus 4 "no rule found" probes. Relevant
chunks are named by document key and clause, which stay stable when a collection is rebuilt.
`make eval` runs this benchmark too and puts its table in `eval/reports/latest.md`.

```bash
make up migrate seed ingest-demo        # the live collections (a real OpenAI key)
make eval-retrieval                     # the reranker on the model server
make eval-retrieval LOCAL_RERANKER=1    # the same model loaded in this process
```

It prints recall@5, MRR and nDCG@5 (ranx) for three configurations, and checks that the
"no rule found" probes find no rule:

| Configuration | What runs |
| --- | --- |
| dense | Dense top 30 per collection, fused across the client's and the shared collections |
| hybrid | Dense and BM25 top 30 each, fused with RRF |
| hybrid+rerank | Hybrid, reranked by `bge-reranker-v2-m3-int8`, threshold applied (production) |

Baseline on the first 10 questions, 2026-11-27 (`SEARCH_RERANK_THRESHOLD=0.25`; re-measure on all 40):

| Configuration | recall@5 | MRR | nDCG@5 |
| --- | --- | --- | --- |
| dense | 0.950 | 0.850 | 0.856 |
| hybrid | 0.950 | 0.900 | 0.896 |
| hybrid+rerank | 0.850 | 1.000 | 0.928 |

"No rule found" probes: 2 of 2. The int8 build of the reranker (ADR-0043, 2026-11-28) gives exactly the same
hybrid+rerank row and probes. With reranking the right clause is always first (MRR 1.0); the
threshold drops a few "helps" chunks (grade 1), which is why recall@5 is lower. That is the
intended trade: fewer, surer citations.

Questions embed with the configured embedding model (a real OpenAI call, as in any evaluation);
the read-only Qdrant key is used, so the benchmark can never change an index. All policy text is
synthetic (SPECIMEN – SYNTHETIC).
