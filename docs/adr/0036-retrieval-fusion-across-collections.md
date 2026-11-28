# ADR-0036 · Retrieval: fusion across the client and shared collections, degrade instead of guess

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

Architecture §12 asks for dense and BM25 prefetch, RRF to 20, a cross-encoder rerank to 5 and a "no rule found" threshold, over a client's collection and the shared rules, with client rules ranked above shared ones. Qdrant fuses inside one collection only, and every search spans two (`policies__<client>`, `policies__shared`). SPEC-13 also has to say what a search does when the embeddings API (R13-1) or the reranker is down, and how isolation is proven beyond the collection choice (R13-2).

## Decision drivers

- One ranked list across both layers, with scores that can be compared.
- Never return another client's text, even if a filter were wrong.
- An outage must degrade the run (so it cannot auto-approve), never invent an answer.
- Every chunk carries what a citation needs, so the guard and a reviewer need no second lookup.

## Considered options

1. Qdrant's server-side RRF per collection, then merge the two fused lists by score.
2. Four plain ranked lists from Qdrant (dense and BM25 for each collection), fused client-side with RRF.

## Decision

Option 2. The search issues one `query_batch_points` call per collection with the case filter (tenant, the collection's own client or `shared`, active, effective on the start date, country and contract type or `any`), and fuses the four lists with RRF (`k = 60`) in code, where ranks from both collections are directly comparable. The top 20 go to `bge-reranker-v2-m3` on the model server (sigmoid relevance in [0, 1]); the top 5 above `SEARCH_RERANK_THRESHOLD` are returned, client chunks first. Nothing above the threshold returns `NO_RULE_FOUND`.

- **Isolation.** The collections come from the server-side `SearchScope` only; a scope whose client contains `__` is refused. Every returned payload is validated as `PolicyChunkPayload` and checked against the tenant and the collection's scope; a mismatch is dropped and logged as `security_event=cross_scope_policy_point`.
- **Embeddings down.** BM25 alone, still reranked, the run marked degraded.
- **Reranker down.** The fused order is kept without a threshold, the run marked degraded (a person reviews).
- **Qdrant down.** `SearchUnavailable`, retried by the read tool and then reported as a tool outage.
- **Conflicts between layers.** Retrieval labels each chunk `client` or `shared` and returns both; the structured rule sets take the union of requirements (a layer can only add), and the agent is told the stricter clause applies.

## Consequences

- **Good:** comparable scores across layers; the configurations the benchmark compares (dense, hybrid, hybrid + rerank) are switches on one code path.
- **Bad:** two Qdrant calls per search instead of one; fusion is our code to maintain (small, unit-tested).

## Confirmation

`tools/search_policy/tests` (unit and real-Qdrant integration: the BRP clause for Northbank, "no rule found", planted cross-client points, filters, both outages), and `eval/retrieval/run.py` with ranx. Baseline on 2026-11-27 (10 questions): dense recall@5 0.95 / MRR 0.85 / nDCG@5 0.856; hybrid 0.95 / 0.90 / 0.896; hybrid + rerank 0.85 / 1.00 / 0.928; both "no rule found" probes correct.

## Links

- `docs/architecture.md` §12, §13, §21
- SPEC-13; ADR-010, ADR-011, ADR-013
