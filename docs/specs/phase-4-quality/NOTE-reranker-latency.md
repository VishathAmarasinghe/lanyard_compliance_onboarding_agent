# Note · Reranker latency on a laptop

| Status | Found in | Owner spec | Decide with |
| --- | --- | --- | --- |
| Model decided on 2026-11-28 (ADR-0043); laptop latency with parallel searches still open | SPEC-21 live check (case TB-2026-0083) | SPEC-13 (model server, rerank) | SPEC-23 (evaluation) |

Not a spec: a record of a problem found while checking SPEC-21 and SPEC-22, kept so the decision can be made later with the numbers in hand. Nothing in the code or the settings was changed.

## The problem

Every real-model run on the development laptop is marked **degraded** with `search_policy: reranker unavailable: fused order kept`. A degraded run never gets automatic Ready (the gate adds `DEGRADED_RUN`), so every local case goes to a person even when all checks pass.

The search itself still works: when the reranker times out, `search_policy` keeps the hybrid search's fused (RRF) order and returns the top 5. In the live case the answers were still correct.

## What the reranker is

`search_policy` finds policy text in two steps (architecture §12):

1. **Hybrid search** in Qdrant: dense vectors and BM25, fused with RRF to about 20 candidates (17 in the live case). Fast (milliseconds) but rough.
2. **Reranking**: a cross-encoder reads the question and each candidate together and scores how well the passage answers it. Accurate, but one full model pass per candidate.

The model is **`BAAI/bge-reranker-v2-m3`** (multilingual, about 568M parameters, Apache 2.0), run on CPU by our own `model-server` (FastEmbed `TextCrossEncoder`, ONNX Runtime, `MODEL_SERVER_THREADS=4`, batches of up to 32 pairs). Architecture §6 chose it as "no third vendor; 20 pairs per query is fast enough for async work".

## Measurements

| Where | Load average (8 CPUs) | Request | Time |
| --- | --- | --- | --- |
| Live `model-server`, after the run | about 15 | 1 passage | 2 s |
| Live `model-server`, after the run | about 15 | 17 passages | **48 s** |
| Throwaway copy of the image, alone | about 7 | 17 real policy passages | 11.5 s |
| Throwaway copy of the image, alone | about 14 | 17 real policy passages | 16.4 s |
| The limit, `SEARCH_RERANK_TIMEOUT_S` | | | 20 s |

In the live run the agent called `search_policy` **five times in parallel**: 5 × 17 = 85 pairs queued at once, so later requests wait behind earlier batches. All five timed out after about 26 s.

## Why it is slow here

1. **A large cross-encoder on CPU.** Each pair costs a full forward pass of a model of about 568M parameters; a GPU would be one to two orders of magnitude faster.
2. **An overloaded machine.** Docker Desktop has 8 CPUs for about 35 containers: the app stack plus the ops stack (ClickHouse, Langfuse, Tempo, Loki, Prometheus, Grafana). Load averages were 15 to 23 during the runs.
3. **Parallel searches.** One search alone fits inside 20 s on a quieter machine (11 to 16 s); five at once do not.
4. **Abandoned work continues.** After the client's timeout the model server still scores the pairs, which slows the next requests.

On the VMs the ops stack runs on its own machine (architecture §25), so the laptop numbers overstate production; production latency has not been measured.

## Candidate models

The model server can load only what the pinned FastEmbed (0.9.1) supports:

| Model | Size | Languages | License | Note |
| --- | --- | --- | --- | --- |
| `BAAI/bge-reranker-v2-m3` | 2.27 GB | Multilingual | Apache 2.0 | Current |
| `BAAI/bge-reranker-v2-m3-int8` | 0.57 GB | Multilingual | Apache 2.0 | Same model, 8-bit weights: the closest swap |
| `BAAI/bge-reranker-base` | 1.04 GB | English, Chinese | MIT | Older, smaller |
| `jinaai/jina-reranker-v1-turbo-en` | 0.15 GB | English | Apache 2.0 | Long context (8K) |
| `jinaai/jina-reranker-v1-tiny-en` | 0.13 GB | English | Apache 2.0 | Smaller still |
| `Xenova/ms-marco-MiniLM-L-12-v2` | 0.12 GB | English | Apache 2.0 | Classic, small |
| `Xenova/ms-marco-MiniLM-L-6-v2` | 0.08 GB | English | Apache 2.0 | Smallest, fastest |
| `jinaai/jina-reranker-v2-base-multilingual` | 1.11 GB | Multilingual | **CC BY-NC 4.0** | Not usable: non-commercial license |

The smaller models have **not been timed or quality-checked** yet: the benchmark run ended after the baseline without printing results for the others, and it was stopped there. The policies are in English today; documents in Sinhala or Tamil are routed to a person (the synthetic Sri Lanka requirements summary, 1.2), so an English-only reranker may be enough, but that is a decision for the evaluation, not this note.

The baseline ranked a small sanity check correctly: for "Which documents must a contractor placed with Lumio in Sri Lanka provide?" its top three were the national identity rule, Lumio's requirements and photo identification; for "Is an emergency contact required?" it put the emergency contact section first.

## Options

1. **Raise the timeout locally** (`SEARCH_RERANK_TIMEOUT_S=90` in `.env` only). No code change; runs stop being degraded but take longer. Good for demonstrating automatic Ready.
2. **Swap to a smaller model** (`MODEL_SERVER_MODEL`). The int8 version of the current model is the first to try, then the MiniLM models. Changes retrieval quality, so it needs the SPEC-23 retrieval metrics before and after; the model is baked into the image, so the Dockerfile's download step changes too.
3. **Accept it locally.** Stop the ops stack (`make ops-down`) when it is not needed, which frees much of the CPU, and treat "reranker unavailable" as expected on a laptop.
4. **Reduce the work** (needs a SPEC-13 change): rerank fewer candidates, cap concurrent rerank requests, or cancel work the client has abandoned.

## To resume

- Time each candidate on the same 17 passages, alone and as five parallel requests, in a throwaway copy of the image: `docker run --rm --entrypoint python -e HF_HUB_OFFLINE=0 lanyard/model-server:local <script>`. The image sets `HF_HUB_OFFLINE=1`, and the running `model-server` has no internet access by design (internal network). The passages come from the case's last `checking_finished` event (`payload -> 'pass_summary' -> 'chunks'`).
- Compare ranking quality with the SPEC-23 retrieval set, not a hand check.
- Record the decision in SPEC-13's decisions log (and here), then close this note.

## Result, 2026-11-28: the int8 build

The model server now runs `BAAI/bge-reranker-v2-m3-int8` (ADR-0043). It was measured against the fp32 model on the reranker inputs captured from the 12 retrieval-set searches (17 to 20 passages each), each model alone in a copy of the image, then live from a workflow container:

| Measure | fp32 (alone) | int8 (alone) | int8 (live) |
| --- | --- | --- | --- |
| One search, median | 27.2 s | 13.2 s | 9.2 s |
| One search, 95th percentile | 43.5 s | 28.9 s | 20.2 s |
| Five searches at once, median | 111 s | 77 s | 36 s |
| Peak memory | 2.3 GiB | 1.7 GiB | — |
| Image | 2.86 GB | 1.16 GB | 1.16 GB |

Ranking: the same top result in 12 of 12 searches and the same kept set in 11 of 12 (one non-relevant chunk fell from 0.264 to 0.236, under the threshold). The retrieval benchmark gives the baseline exactly: recall@5 0.850, MRR 1.000, nDCG@5 0.928, "no rule found" 2 of 2. The threshold stays at 0.25. While both models were loaded, the fp32 copy was killed out of memory on its first 20-passage search.

The host was busy throughout (load 5 to 14, much of it from the editor and the Docker VM), so the absolute times are pessimistic; the ratios are the result.

**Still open.** Five searches at once (36 s) exceed `SEARCH_RERANK_TIMEOUT_S=20` on the laptop, so a run whose agent searches in parallel can still be degraded. Options, each measured with the retrieval benchmark before it lands: rerank fewer candidates (`SEARCH_FUSED_LIMIT`, now 20; hybrid alone already has recall@5 0.95), cap concurrent rerank requests, or cancel work the client abandoned (SPEC-13); or raise the timeout in a local `.env`. SPEC-23's runner treats unexpected degradation as an invalid run either way. Production latency on the chosen VM is not measured yet.

## SPEC-23 testing, 2026-11-28

- **Five parallel reranks, measured from a workflow container:** 54–61 s. One search: about 10 s.
- **Local `.env` used for the evaluation** (recorded in each report's Environment section):
  - `SEARCH_RERANK_TIMEOUT_S=120`;
  - `SEARCH_POLICY_TOOL_TIMEOUT_S=150`, a new setting, 30 by default;
  - `SEARCH_FUSED_LIMIT=10`, with the benchmark unchanged;
  - `EVAL_CONCURRENCY=1`.

  With these, 0 of 43 runs were degraded.
- **New finding (RC2 in `SPEC-23-root-causes.md`):** the int8 model's score for a pair depends on the other pairs in its batch (0.312 alone and 0.232 in a batch, for the same pair). fp32 gives the same score either way. The model server also merges concurrent requests into one batch, so live scores near the 0.25 threshold can flip.
- On the agent's 86 real questions, fp32 and int8 find the same 75 rules (78 with the abbreviation glossary). The switch costs no accuracy one search at a time.
- **Still open, for SPEC-13:** score each search in its own batch, or use fp32 on the production VM, measured there.
