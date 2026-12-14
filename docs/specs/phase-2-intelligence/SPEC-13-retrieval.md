# SPEC-13 · Retrieval

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 2 · Intelligence | Done | Full · Must (scope R5, P2; never cut: knowledge lookups, client separation test) |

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

## Agent notes

The tool takes no client argument; the client comes from the server-side tool context (architecture section 9).

## Review additions

**R13-1 · Embeddings outage means BM25 only, degraded** (REVIEW G32, Arch §13, §21). When the embeddings client raises `EmbeddingsUnavailable`, search runs the BM25 prefetch alone, still reranks, and marks the run degraded so the gate removes automatic Ready.

- [x] With the embeddings client stubbed to fail, a search returns BM25 results and the run's degraded flag is set.

**R13-2 · Shared knowledge is the only cross-client read** (Arch §12, PRD client separation). A search reads exactly two collections: the case client's `policies__<client>` and `policies__shared`, both chosen from the server-side context. Every result's payload is checked against the context's client (or `shared`) before it is returned; a mismatch is dropped and logged as a security event.

- [x] A point planted in `policies__lumio` with `client=northbank` in its payload is never returned to a Lumio case.

**R13-3 · Citation payload and reason code** (Arch §12, PRD D18). Each returned chunk carries chunk ID, document, version, section path, clause, page, effective date and the exact text, so the citation guard (SPEC-14) can check quoted words. "No rule found" returns the reason code `NO_RULE_FOUND` with the query, which the gate turns into an escalation reason.

**R13-4 · Test search for admins** (Arch §18). Expose the search as a function `admin_search(client_id, query)` that returns ranked chunks with fused and rerank scores, for `POST /admin/knowledge/search` (SPEC-20). §7 allows no direct HTTP from the API to a worker, so SPEC-20 serves it over a RabbitMQ request/reply queue (`knowledge.search`, with `reply_to` and a 10-second timeout) and records that in an ADR.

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
| 2026-11-28 | The reranker timed out on CPU (every laptop run degraded). Which model? | `BAAI/bge-reranker-v2-m3-int8` (the same model, 8-bit weights, still multilingual): on the retrieval set the same top result in 12 of 12 searches and the baseline metrics exactly (recall@5 0.850, MRR 1.000, nDCG@5 0.928, "no rule found" 2 of 2); two to three times faster (live: one search 9.2 s median, five at once 36 s), peak memory 1.7 GiB against 2.3 GiB, image 1.16 GB against 2.86 GB. The threshold stays at 0.25. Five parallel searches still exceed the 20 s timeout on the laptop (ADR-0043, `docs/specs/phase-4-quality/NOTE-reranker-latency.md`) | Vishath |
| 2026-11-28 | SPEC-23 found 11 of the agent's 86 real policy questions get "no rule found" though hybrid search has the right clause in its top 5 for all 86 (`agent_questions` in `eval/retrieval/questions.yaml`; RC1 and RC2 in `docs/specs/phase-4-quality/SPEC-23-root-causes.md`). Measured: the full fp32 model fails the same 11 (the int8 switch is not the cause; its batch dependence matters only live, near the threshold); the failures differ from passing questions by phrasing only: "What makes X acceptable?", the abbreviation "NIC", or a second question | Plan, each step measured on the benchmark (86 agent questions, 40 written, 4 "no rule found" probes) and then an evaluation run, threshold unchanged: (1) a fixed abbreviation glossary in `search_policy` (NIC, BRP, RTW…) that adds the full term to the query before dense, sparse and rerank, for the 4 "NIC" failures; (2) the `search_policy` description and the agent prompt ask one question per requirement, by its name from `get_client_rules`, phrased as what is required or accepted, abbreviations written out, for the other 7 (a prompt release, SPEC-22); (3) RC2 left open for a decision: score each search's pairs in their own batch on the model server, or fp32 on the production VM, measured there. Accept only if the "no rule found" probes stay 4 of 4 and the written questions do not fall | Vishath (approved the plan) |
| 2026-11-28 | Step (1) of the plan above: the abbreviation glossary, measured | `tools/search_policy/.../glossary.py` (NIC, BRP, NDA, RTW, from the policies' own definitions): BM25 gets the short form with the full term added; the dense embedding and the reranker get the full term in its place. Measured first that keeping "NIC" next to the full term helps little ("Can the NIC (national identity card) satisfy…" 0.258) and replacing it helps much (0.808). Benchmark: agent questions with a rule found 75 → **78 of 86** (all three unique "NIC" questions fixed, none broken); "no rule found" probes 4 of 4; written questions with hybrid+rerank unchanged (0.908, 1.000, 0.946); hybrid without rerank, not used in production, MRR 0.825 → 0.812. Step (2), the search guidance in the tool description and the prompt, is in the source and is measured by the next evaluation run (the benchmark replays the agent's old wording) | Vishath (approved the plan) |
| 2026-12-13 | Production case TB-2026-0003 went to Needs review only because its run was degraded: the agent ran six policy searches at once, the one CPU reranker took 23 to 26 s each, and all six passed `SEARCH_RERANK_TIMEOUT_S` (120 s in production) together. Owner: "temporarily remove the reranker; make it a config we can turn on and off" | `SEARCH_RERANK_ENABLED` (default true; production false in SOPS) switches the cross-encoder off for every search, case agent and copilot included. Off keeps the fused order: no rerank score, no threshold (so never "no rule found"), and the search is not degraded, because it was asked for, not a failure. The model server keeps running so it can be switched back on. To revisit: a faster reranker (shorter passages or fewer candidates), measured with `make eval` before it is turned back on | Owner |
