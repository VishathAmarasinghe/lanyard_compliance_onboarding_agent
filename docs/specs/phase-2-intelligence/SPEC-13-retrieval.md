# SPEC-13 · Retrieval

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Done | Full · Must (scope R5, P2; never cut: knowledge lookups, client separation test) | `spec/13-retrieval` |

## Goal

`search_policy` returns the right clause with a citation, or says "no rule found", and can never read another client's data.

## Depends on

SPEC-12.

## Paths

`services/model-server/`, `tools/search_policy/`, `tools/resolvers/`, `eval/retrieval/`.

## Context to read

- `docs/architecture.md` §9 (Agent design: server-injected client and case IDs)
- `docs/architecture.md` §12 (RAG design: retrieval steps, isolation layers, measured not assumed)
- `docs/architecture.md` §13 (Models and fallbacks: embeddings outage)
- `docs/architecture.md` §24 (Evaluation: ranx measures)

## Builds

- A model server for `bge-reranker-v2-m3` on CPU, with batching, on the `core` network only.
- Hybrid search: dense top 30 and BM25 top 30 with filters (active, effective date, country, contract type), fused with RRF to 20, reranked to 5, then the threshold.
- Client results ranked above shared ones; the stricter rule wins on conflict; citation payloads.
- `resolve_client` and `resolve_institution`.
- A read-only Qdrant key for the workflow worker; isolation tests; a first 10-question retrieval set with a ranx report (40 questions arrive in SPEC-23).

## Acceptance

- [x] For Northbank, the BRP question returns the right-to-work clause in the top 5.
- [x] A query with no matching rule returns "no rule found".
- [x] A forged tool context for another client fails the isolation test.
- [x] The ranx report runs and prints recall@5, MRR and nDCG.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(model-server): serve the cross-encoder reranker on CPU` | Model server, compose entry |
| 2 | `feat(rag): add hybrid search with RRF fusion and filters` | Search module |
| 3 | `feat(rag): rerank results and apply the no-rule-found threshold` | Rerank and threshold |
| 4 | `feat(rag): add client and institution resolvers` | Resolvers |
| 5 | `test(rag): add isolation tests and a first retrieval benchmark` | Tests, `eval/retrieval/` |

## Agent notes

The tool takes no client argument; the client comes from the server-side tool context (architecture section 9).

## Review additions

**R13-1 · Embeddings outage means BM25 only, degraded** (REVIEW G32, Arch §13, §21). When the embeddings client raises `EmbeddingsUnavailable`, search runs the BM25 prefetch alone, still reranks, and marks the run degraded so the gate removes automatic Ready. Lands in commit 2.

- [x] With the embeddings client stubbed to fail, a search returns BM25 results and the run's degraded flag is set.

**R13-2 · Shared knowledge is the only cross-client read** (Arch §12, PRD client separation). A search reads exactly two collections: the case client's `policies__<client>` and `policies__shared`, both chosen from the server-side context. Every result's payload is checked against the context's client (or `shared`) before it is returned; a mismatch is dropped and logged as a security event. Lands in commit 2.

- [x] A point planted in `policies__lumio` with `client=northbank` in its payload is never returned to a Lumio case.

**R13-3 · Citation payload and reason code** (Arch §12, PRD D18). Each returned chunk carries chunk ID, document, version, section path, clause, page, effective date and the exact text, so the citation guard (SPEC-14) can check quoted words. "No rule found" returns the reason code `NO_RULE_FOUND` with the query, which the gate turns into an escalation reason. Lands in commit 3.

**R13-4 · Test search for admins** (Arch §18). Expose the search as a function `admin_search(client_id, query)` that returns ranked chunks with fused and rerank scores, for `POST /admin/knowledge/search` (SPEC-20). §7 allows no direct HTTP from the API to a worker, so SPEC-20 serves it over a RabbitMQ request/reply queue (`knowledge.search`, with `reply_to` and a 10-second timeout) and records that in an ADR. Lands in commit 3.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Where does RRF run, given every search reads two collections? | In code over four ranked lists (dense and BM25 per collection, `k = 60`): Qdrant fuses only inside one collection, and ranks are comparable across collections where fused scores are not (ADR-0036) | Agent |
| 2026-11-27 | How are rerank scores read, and what is the threshold? | The model server returns the sigmoid of `bge-reranker-v2-m3`'s logit, a relevance in [0, 1]; `SEARCH_RERANK_THRESHOLD=0.25` (below it: `NO_RULE_FOUND`). Baseline in `eval/retrieval/README.md`; SPEC-23 tunes it | Agent |
| 2026-11-27 | What if the reranker itself is down? | The fused order is kept without a threshold and the run is degraded, so a person reviews (the same rule as BM25-only) | Agent |
| 2026-11-27 | How do client rules rank above shared ones, and "the stricter rule wins"? | The top 5 by relevance are ordered client chunks first; each chunk is labelled `client` or `shared`. Structured requirements are the union of the layers (a layer only adds); the agent prompt and the search guidance say the stricter clause applies. Semantic conflict detection is not attempted | Agent |
| 2026-11-27 | How is isolation layer 2 tested, given the payload filter already stops a planted point? | The integration test proves a planted `client=northbank` point in `policies__lumio` is never returned (the filter stops it); a unit test with a stub Qdrant proves the post-check behind the filter drops and logs it (`security_event`). A scope with `__` or a bad slug is refused before any query | Agent |
| 2026-11-27 | The admin search's two scores: the contract's `RetrievedChunk` has one `score` | `admin_search` returns `AdminHit` (fused and rerank scores) and `to_response()` gives the contract `KnowledgeSearchResponse` (rerank score as `score`). Adding both scores to the API contract is left to SPEC-20 | Agent |
| 2026-11-27 | The model server's request and response shapes | An internal HTTP shape owned by the model server (`RerankRequest`), validated on both sides; it never crosses to the API or the web app, so it is not in `packages/contracts` | Agent |
| 2026-11-27 | Reranker on CPU: which model files? | FastEmbed `TextCrossEncoder('BAAI/bge-reranker-v2-m3')` (ONNX, 2.27 GB), downloaded at image build and run offline on the internal `core` network; concurrent requests share micro-batches (32 pairs, 8 ms wait) | Agent |
| 2026-11-27 | Where does the recognised-university list load from for the agent? | `lanyard_resolvers.reference` (the same normalisation and exact-name rule as SPEC-12's `reference.py`, which stays in the ingestion worker); `REFERENCE_DIR` points at `data/reference` in images | Agent |
| 2026-11-27 | Out-of-path changes | `pyproject.toml` (workspace members, `ranx`, mypy overrides), every Dockerfile's workspace `pyproject.toml` list (a new member must be listed for `uv sync --frozen`), `deploy/compose/app.yml` (model server), `.env.example`, `Makefile` (`eval-retrieval`) | Agent |
