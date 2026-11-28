# ADR-0043 · The int8 build of bge-reranker-v2-m3 for reranking

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | ADR-013, reranker part only (embeddings unchanged) |

## Context and problem

ADR-013 chose `bge-reranker-v2-m3` on CPU as "fast enough for async work". On the development laptop it was not: every real-model run was marked degraded with "reranker unavailable", because one search (17 to 20 passages) took longer than `SEARCH_RERANK_TIMEOUT_S=20` (`docs/specs/phase-4-quality/NOTE-reranker-latency.md`). A degraded run never reaches automatic Ready, which also makes the SPEC-23 evaluation meaningless (wrong-Ready is 0 because nothing can be Ready). The live deployment must also fit modest CPU-only VMs. The aim is the model that fits our work, not the strongest one available.

## Decision drivers

- The same ranking quality on our retrieval set, including the "no rule found" probes, which turn a weak match into a review.
- Faster scoring and less memory on CPU.
- Still multilingual, so a page in Sinhala or Tamil is not a reason to swap again.
- No new vendor; loadable by the pinned FastEmbed (0.9.1).

## Considered options

1. Keep `BAAI/bge-reranker-v2-m3` (fp32 ONNX) and raise the timeout.
2. `BAAI/bge-reranker-v2-m3-int8`: the same model and source repository (`onnx-community/bge-reranker-v2-m3-ONNX`), with 8-bit weights (`onnx/model_int8.onnx`).
3. A smaller English-only reranker (MiniLM, Jina v1).

## Decision

Option 2: `MODEL_SERVER_MODEL=BAAI/bge-reranker-v2-m3-int8`, baked into the model-server image. The sigmoid reading of the scores and `SEARCH_RERANK_THRESHOLD=0.25` stay, because the scores did not move.

Measured on 2026-11-28 on the development laptop (8 CPUs given to Docker, the app and ops stacks running, host load 5 to 14), on the reranker inputs captured from the 12 retrieval-set searches (17 to 20 passages each), 4 ONNX threads, batches of 32:

| Measure | fp32 (alone) | int8 (alone) | int8 (live, from a workflow container) |
| --- | --- | --- | --- |
| One search, median | 27.2 s | 13.2 s | 9.2 s |
| One search, 95th percentile | 43.5 s | 28.9 s | 20.2 s |
| Five searches at once, median | 111 s | 77 s | 36 s |
| Peak memory | 2.3 GiB | 1.7 GiB | — |
| Image | 2.86 GB | 1.16 GB | 1.16 GB |

The fp32 container was also killed out of memory on its first 20-passage search while another copy of the model was loaded in the live server.

Agreement on identical inputs: the same top result in 12 of 12 searches, the same kept set (top 5 above 0.25) in 11 of 12, median score difference 0.0000; 1 of 224 candidates crossed the threshold differently, a non-relevant chunk (q01, section 2.1) at 0.264 in fp32 and 0.236 in int8. The retrieval benchmark with int8 gives the baseline exactly: hybrid+rerank recall@5 0.850, MRR 1.000, nDCG@5 0.928; "no rule found" probes 2 of 2.

Option 1 keeps the memory cost and only hides the latency. Option 3 is not needed while option 2 loses nothing; it stays the next step if a smaller VM requires it, judged with the same benchmark.

## Consequences

- **Good:** two to three times faster, about a quarter less peak memory, the image under half the size, and no change in ranking on our set. Still multilingual.
- **Bad:** on the laptop, five searches at once still take longer than the 20 s timeout, so runs there can still be degraded when the agent searches in parallel. That is handled outside this decision: the evaluation runner treats unexpected degradation as an invalid run (SPEC-23), and the work per search can be reduced (fewer reranked candidates, capped concurrent rerank requests, cancelling abandoned work) in SPEC-13. Production latency on the chosen VM is not measured yet.

## Confirmation

- `make eval-retrieval LOCAL_RERANKER=1` reproduces the baseline metrics and both "no rule found" probes with the int8 model.
- The SPEC-23 evaluation reports the reranker model, its latency and the count of unexpectedly degraded runs in its Environment section.

## Links

- `docs/architecture.md` §6 (Technology stack), §12 (RAG design), §13 (Models and fallbacks)
- `docs/specs/phase-4-quality/NOTE-reranker-latency.md`
- SPEC-13 (retrieval and the model server), SPEC-23 (evaluation)
- ADR-013 (embeddings and reranker), ADR-0036 (retrieval fusion)
