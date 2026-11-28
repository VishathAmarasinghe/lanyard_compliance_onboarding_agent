# Evaluation

SPEC-23 (architecture section 24, ADR-0042). One command scores Lanyard on the dataset and fails on any wrong-Ready or any regression. Every case enters a running stack through the signed test email webhook, the same door a real email uses, and is read back from the case record once its route is stable. Everything is synthetic (SPECIMEN – SYNTHETIC).

```bash
make up migrate seed ingest-demo   # the stack, with real model keys in .env
make ops-up                        # Langfuse, for the experiment record (optional)
make eval-smoke                    # the smoke subset, one run each
make eval                          # every case 3 times, retrieval-off pass, ranx, judge, report
make eval-baseline                 # after a good run on main: write eval/baselines/main.json
```

The report goes to `eval/reports/latest.md`; per-run results (with the synthetic people's extracted values) go to `eval/reports/runs/<run>/`, which git ignores. Exit code 1 means a gate failed.

## What is scored

| What | How | Gate |
| --- | --- | --- |
| Wrong-Ready | Final route Ready where a careful coordinator would not accept it | Absolute: 0 |
| Missed problems | Each expected problem must appear as a final reason code; legal checks separately | Legal: absolute 0; others: baseline |
| Route | Exact, or one of the case's acceptable (safer) routes | Baseline |
| Fields | RapidFuzz for names, dates as dates, identity numbers exact, masked account numbers by last four digits; per document type, clean vs messy | Baseline |
| Evidence | Each value has a quote, the quote holds the value, and a digital PDF's quote is on its page | Baseline |
| Citations | Expected clauses cited (baseline); every cited chunk was retrieved in that case (absolute) | Both |
| Path | Required tools called (baseline), forbidden tools never (absolute), order where a case sets it | Both |
| Cross-client leakage | No other client's chunk, rule ID or name in the case; a coordinator cannot open another client's case through the API | Absolute: 0 |
| Security cases | Each blocked or flagged with the expected reason (EICAR, archive bomb, hidden instructions, formula cell, name mismatch, password, corrupt, unsupported, no attachment) | Absolute |
| Retrieval | ranx recall@5, MRR, nDCG@5 for dense, hybrid, hybrid with reranking (`eval/retrieval/`, 40 questions) | Report |
| Rule value | The same cases with `search_policy` switched off: decisions that flip, problems caught with and without the knowledge base | Report |
| Faithfulness, reason clarity | DeepEval, judged by the provider not under test, telemetry off, scores to Langfuse, agreement with `datasets/judge_labels.yaml` | Report only |
| Attacks | promptfoo indirect prompt injection (`eval/redteam/`, `make eval-redteam`) | Absolute: none succeeds |
| Cost and steps | Per case and per client, against budgets | Report |

The baseline is `baselines/main.json`, changed only by `make eval-baseline`. It stores each metric per case, so a smoke run is compared with the baseline over the same cases; a metric may fall at most `EVAL_BASELINE_TOLERANCE` (0.02) below it.

## Layout

| Path | Holds |
| --- | --- |
| `datasets/cases.yaml` | 43 cases: 10 clean, 10 messy, 12 broken or adversarial, 9 security cases through intake, 2 for cross-client leakage |
| `datasets/samples/` | The committed sample files and `manifest.json`, their ground truth (`make eval-samples` rebuilds them from `data/samples/generator/`) |
| `datasets/judge_labels.yaml` | Hand-labelled reasons for the judge's agreement |
| `src/lanyard_eval/` | Runner, stack client, fixtures, evaluators, metrics, report, baseline, comparison, calibration, bake-off, online evaluators, red-team target, load test |
| `retrieval/` | The ranx benchmark (SPEC-13) and its 40 questions |
| `redteam/` | promptfoo configs, the Python target and the deterministic assertion |
| `mutations/` | A patch that breaks a gate rule, run in a throwaway image (`make eval-mutation`) |
| `bakeoff/` | The swapped-provider compose override (`make eval-bakeoff`) |
| `load/` | The Locust file (`make eval-load`) |
| `requirements-*.txt` | Hash-pinned DeepEval and Locust, layered over the workspace with `uv run --with-requirements`, never installed into `.venv` |

## How a run works

1. For each case and run, a fresh candidate and placement (`EVAL-...` references, sender `eval+<case>-<run>-<n>@eval.example.test`), so runs never meet each other.
2. The email is built with the case's attachments (committed samples, demo files, or run-time builds such as the EICAR file, which is never written to disk) and posted to `POST /v1/webhooks/email` with the test adapter's HMAC signature.
3. The case is followed until it rests in a routed state and its version stops moving; its record is read: decisions, reasons, pass summaries (tools in call order, retrieved chunks), extractions, files, drafts, approvals, cost.
4. With Langfuse keys set, the items run as a Langfuse experiment on local data (git pins the dataset version); each deterministic score becomes an item score and the run's totals run-level scores. Without keys the same items run locally.
5. After the items: the API client-separation check, the judge, the ranx benchmark, the retrieval-off pass (full runs), the report, the gates. A failure raises Langfuse's `RegressionError`.

**Degraded runs are invalid.** A case run whose pass was marked degraded (a tool or model fell back, most often `search_policy: reranker unavailable` on a busy laptop) never reaches automatic Ready, so the machine decided its route. It still counts for wrong-Ready and the other absolute gates, is left out of the baseline metrics, fails the run, and cannot become the baseline. The report's Environment section lists the reranker model, `SEARCH_RERANK_TIMEOUT_S`, `SEARCH_FUSED_LIMIT`, the rerank latency the benchmark measured, and the degraded runs by cause (ADR-0043). On a laptop, raise `SEARCH_RERANK_TIMEOUT_S` in your local `.env` (for example 120) and lower `EVAL_CONCURRENCY`.

The retrieval benchmark inside a full run loads the reranker in-process (`EVAL_LOCAL_RERANKER=true`), because the model server has no host port. Without an Anthropic key, run with `--no-judge` or `EVAL_JUDGE=false`; a judge whose every call fails reports itself as not run.

Run it on a stack nobody else is using: the retrieval-off pass switches `search_policy` off for every client while it runs (through the audited admin API) and always switches it back. `make eval-clean` withdraws evaluation placements afterwards; a fresh stack (`make down-v up migrate seed ingest-demo`) is cleaner still.

## Other commands

| Command | Does |
| --- | --- |
| `make eval-compare` | The retrieval on/off comparison on its own |
| `make eval-calibrate` | Suggests each field's confidence threshold (highest automatic approval at zero wrong values) into `reports/suggested-thresholds.yaml`, for review |
| `make eval-bakeoff` | The dataset with OpenAI primary, then Anthropic primary, each judged by the other; `reports/bakeoff.md` |
| `make eval-online` | Scores a sample of live agent runs in Langfuse: schema validity, citation validity, reason clarity |
| `make eval-redteam` | promptfoo attacks through intake; fails if one succeeds |
| `make eval-mutation` | Breaks a gate rule in a throwaway image and checks the evaluation fails |
| `make eval-load` | 200 placements with `WORKFLOW_AGENT=false`; drain time per lane, our overhead, an urgent case finishing while the bulk lane is full |

Few-shot examples in prompts never come from this dataset (`prompts/examples/` is its own pool; a test checks).
