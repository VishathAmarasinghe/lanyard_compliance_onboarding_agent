# SPEC-23 · Evaluation

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Done (judge and bake-off not run) | Full · Must (scope P5; never cut: with vs. without knowledge, client separation test) | `spec/23-evaluation` |

## Goal

One command scores Lanyard on the dataset and fails on any wrong-Ready or any regression.

## Depends on

SPEC-15, SPEC-21.

## Paths

`eval/`, `data/samples/generator/`.

## Context to read

- `docs/architecture.md` §24 (Evaluation and testing: dataset, what is scored, how a run works, when it runs, feedback loop)
- `docs/architecture.md` §15 (Human-in-the-loop: thresholds set from the evaluation set)
- `docs/architecture.md` §12 (RAG design: measured, not assumed)
- `docs/architecture.md` §28 (Open questions: primary provider by bake-off)
- `docs/product/prd.md` — "Success metrics", the edge-case table
- `docs/product/build-scope.md` — P5, "Security (P7)" proof list

## Builds

- A synthetic specimen generator (ReportLab, Pillow): passports with valid MRZ, NICs, BRPs, consent forms, degrees, police clearances; messy variants (skew, blur, HEIC, several documents in one PDF); adversarial variants (hidden instructions). Every image is watermarked.
- `eval/datasets/cases.yaml`: about 30 cases (10 clean, 10 messy, 10 broken or adversarial) with expected fields, route, citations, required and forbidden tools; about 40 retrieval questions.
- Evaluators, plain Python and deterministic (these are the merge gates): fields, evidence, route and wrong-Ready, trajectory (required tools called, forbidden tools not called, order where a case sets it), cost and steps. ranx retrieval report. DeepEval for the judged metrics, report only: faithfulness of reasons to the retrieved text and a reason-clarity rubric (G-Eval), judged by the provider not under test, telemetry off, scores written to Langfuse, with agreement against a small hand-labelled set (`eval/datasets/judge_labels.yaml`) shown beside them (ADR-0042).
- A promptfoo red-team suite for indirect prompt injection.
- A runner using Langfuse's experiment SDK on local data, 3 runs per case, a markdown report, and a regression error on failure; `make eval` and `make eval-smoke`.
- A retrieval on/off comparison listing the decisions that flip.

## Acceptance

- [x] A full run produces the report, with wrong-Ready at 0 on `main`. (`full-20261128T132050Z`: every case once, PASS, wrong-Ready 0; the 3-runs-per-case run is still to do, decisions log)
- [x] Breaking one gate rule on purpose makes the run fail. (`make eval-mutation`: CAUGHT, `RTW_CHECK_NOT_RECORDED` missed on clean-07, clean-08 and act1-northbank)
- [x] The on/off report shows at least the Act 1 decisions flipping. (act1-lumio: Ready with knowledge, Needs review without; act1-northbank is Needs review either way)

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(eval): add synthetic specimen document generator` | Generator |
| 2 | `test(eval): add clean, messy and adversarial evaluation cases` | Dataset, generated samples |
| 3 | `test(eval): add field, evidence, route and trajectory evaluators` | Evaluators (plain Python) |
| 4 | `test(eval): add retrieval benchmark and faithfulness checks` | ranx; DeepEval faithfulness and reason clarity; judge labels |
| 5 | `test(eval): add red-team suite for prompt injection` | promptfoo config |
| 6 | `feat(eval): run experiments in Langfuse with regression gates` | Runner, make targets |
| 7 | `feat(eval): add retrieval on/off comparison report` | Comparison script |

## Agent notes

Few-shot examples in prompts must never come from this dataset; keep a separate example pool.

## Review additions

**R23-1 · Extend the SPEC-11 generator, do not fork it** (REVIEW G47). Commit 1 extends `data/samples/generator/` (started in SPEC-11) with the new types and variants: offer or contract (signed and unsigned), bank letters, NDAs, emergency-contact emails, expired documents, police clearances older than 6 months, a file named "passport" holding a NIC, a page in Sinhala script, and one file with two people's documents.

**R23-2 · Security cases run through intake** (REVIEW G38, scope P7 "Proof"). These cases enter through the test email adapter of a running stack (not straight into the agent), because the scan worker and intake are what stop them: the EICAR test file (generated), a ZIP bomb (generated), a PDF with hidden instructions, a roster with a formula cell, a file whose name does not match its content, a password-protected PDF, a corrupt PDF, an unsupported format, and an email with no attachment. Each must end blocked or flagged with the expected route and reason. Lands in commits 2 and 6.

- [x] Every security case in the dataset ends blocked or flagged, and the report lists each one. (10 of 10)

**R23-3 · Cross-client leakage cases** (scope P2, never cut). Cases that run the same documents for two clients and assert no chunk, rule or data from the other client appears in the proposal, citations or trace; plus the API-level check that a coordinator of one client cannot read another's case. Lands in commit 2.

- [x] The report shows cross-client leakage as 0. (cases and the API check: 3 cross-client reads refused)

**R23-4 · The report the README needs** (REVIEW G38, PRD success metrics). The markdown report includes: wrong-Ready count; missed problems (legal checks separately); field accuracy per document type, split clean vs messy; route accuracy; straight-through rate per client; coordinator touches per case (batch approvals count as one); time to first response; cost per placement per client; retrieval recall@5, MRR and nDCG for dense, hybrid and hybrid with reranking; with vs. without knowledge ("rule value"); cross-client leakage; security cases. `make eval` writes it to `eval/reports/latest.md` for SPEC-27's README. Lands in commits 6 and 7.

**R23-5 · Threshold calibration and the model bake-off** (Arch §15, §28). A script picks each field's confidence threshold as the one with the highest automatic-approval rate at zero wrong-Ready, and writes the result as suggested settings for review. The same runner confirms the provider split decided on 2026-11-27 (OpenAI primary, Anthropic fallback). It runs the dataset on each, with the judge always from the provider not under test. Record the result in SPEC-10's decisions log. If Anthropic beats OpenAI on wrong-Ready or accuracy, raise swapping them (a `models.yaml` change) as a decision for you. Lands in commit 6.

**R23-6 · Online evaluators** (REVIEW G40, Arch §23, Should). Langfuse evaluators on the `invoke_agent` and `propose_route` observations of a sample of live runs: reason clarity (judge from the other provider), citation validity, schema validity. New commit 8, or cut if behind.

**R23-7 · Load test** (REVIEW G39, scope P5, Could; cut line 1). A Locust script sends 200 synthetic placements with the scripted fake LLM and reports drain time per lane and our own overhead, and shows an urgent case finishing while the bulk lane is full. New commit 9, or cut.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-28 | Which evaluation libraries? (§24 listed agentevals, Ragas and an optional DeepEval) | Every gate is a deterministic Python evaluator, including trajectory; ranx for retrieval; promptfoo for attacks; DeepEval as the one judge library (faithfulness and reason clarity, report only, judge from the provider not under test, telemetry off, scores to Langfuse, agreement with hand labels shown); Langfuse for runs and scores. agentevals and Ragas are dropped (ADR-0042) | Vishath |
| 2026-11-28 | How does each evaluation case run? | Every case, not only the security ones, enters a running stack through the test email adapter (`POST /v1/webhooks/email`, HMAC-signed) and is followed until its route is stable; results are read from the case record and Langfuse. This is the only way to measure time to first response, coordinator touches and leakage in the trace. Needs `make up` with real model keys | Vishath |
| 2026-11-28 | ReportLab for the generator, as Builds says? | No: the SPEC-11 generator renders HTML with PyMuPDF, plus Pillow for photos; R23-1 says extend it, not fork it, so it stays on PyMuPDF and Pillow | Vishath |
| 2026-11-28 | How is a gate rule broken on purpose (acceptance)? | A patch under `eval/mutations/`, applied to a throwaway copy of the workflow service and built into a separate image for that run; no switch is added to the production gate code | Vishath |
| 2026-11-28 | Where does the regression baseline live? | A committed `eval/baselines/main.json`, changed only by an explicit `make eval-baseline`, so every change to it shows in a pull request | Vishath |
| 2026-11-28 | Where does the evaluation code live, and how are DeepEval and Locust installed? | `eval/` is a workspace member, `lanyard-eval` (`eval/src/lanyard_eval/`, tests in `eval/tests/`); the root `pyproject.toml` and `uv.lock` gain the member (out-of-path, needed for imports and mypy). DeepEval and Locust are not dependencies: they run in hash-pinned layered environments (`eval/requirements-judge.txt`, `eval/requirements-load.txt`, `uv run --with-requirements`), so DeepEval's pytest plugin never loads into `make test`. The overlays are compiled against the lock for every package they share with the workspace (pydantic, the SDKs, LangChain, OpenTelemetry); `tabulate`, `rich` and `click` float because DeepEval caps them below the lock's versions (`eval/requirements.sh`) | Build, tested 2026-11-28 |
| 2026-11-28 | Which versions? | DeepEval 4.3.3 (2026-11-04), Locust 2.47.0 (2026-10-21), promptfoo 0.125.1 (2026-10-25, through `npx`): each the newest release at least two weeks old on 2026-11-28; APIs read from the packages themselves (rule 6): `DeepEvalBaseLLM`, `FaithfulnessMetric`, `GEval` with `SingleTurnParams`, `DEEPEVAL_TELEMETRY_OPT_OUT`; promptfoo `call_api`/`get_assert`, `redteam generate` + `eval -o` (testing found promptfoo 0.125.1 needs Node ≥ 22.22: the make targets run it on Node 22.23.5 from npm, `npx -p node@22.23.5`); Langfuse 5.2 `run_experiment`, `Evaluation`, `RegressionError` | Build, tested 2026-11-28 |
| 2026-11-28 | How do evaluation runs avoid meeting each other in the stack? | Each run of each case gets a fresh candidate and placement (`EVAL-<tag>-<case>-<variant>-<n>`) with a unique sender (`eval+...@eval.example.test`), so matching finds exactly one placement, the past-placement lookup is empty and the per-sender intake limit never trips. Candidate records carry no identity numbers: the workflow never compares document numbers with the record, and the keyed-hash uniqueness would otherwise tie a person's runs together. `make eval-clean` withdraws them | Build, tested 2026-11-28 |
| 2026-11-28 | How does the trajectory evaluator know the order of tool calls? | `PassSummary` (services/workflow `agent/persist.py`) gains `tool_sequence`, the successful calls in the order they ran; additive, empty for older events (out-of-path change in SPEC-14's file, two lines). Old passes without it report order as "not recorded" instead of failing | Build, tested 2026-11-28 |
| 2026-11-28 | Where does field truth come from? | From the generator: `evalset.py` writes `eval/datasets/samples/manifest.json` with every document each file holds and its correct fields, from the same code that drew the page; demo files reuse the act modules' values. Cases add what the email body says (`body_fields`) | Build, tested 2026-11-28 |
| 2026-11-28 | Expected routes where the PRD and the gate differ | The gate wins (architecture over PRD): every UK first pass is Needs review (`RTW_CHECK_NOT_RECORDED`, Act 2 included, as in the gate tests); a blurred photo is Needs review (`FIELD_UNREADABLE` is a review condition), with Waiting on candidate as an acceptable alternative. Each case lists `acceptable_routes`: route accuracy counts them, wrong-Ready never does | Build, tested 2026-11-28 |
| 2026-11-28 | How is retrieval switched off for the comparison? | Through the admin API (`PUT /v1/admin/tools/search_policy/enablement`, audited) for every client, for the off pass only, always switched back in a `finally`. With no policy text the gate refuses Ready (`RULES_NOT_RETRIEVED`), which is the flip the comparison shows. Needs a stack nobody else is using | Build, tested 2026-11-28 |
| 2026-11-28 | How strict is the baseline? | Per-case values of each baseline metric; a run is compared over the cases it shares with the baseline, so a smoke run meets the full run's bar on those cases. Tolerance `EVAL_BASELINE_TOLERANCE=0.02` (3 runs per case still vary). Until the first `make eval-baseline` the file is empty and only absolute gates apply | Build, tested 2026-11-28 |
| 2026-11-28 | What does the judge see, and what are the hand labels? | A custom DeepEval model over `ModelLayer.judge_model` (the provider not under test, pinned, no fallback); G-Eval's steps are read from `prompts/judge/reason-clarity.yaml`; reasons are masked first; context is the retrieved text the reasons cite. `judge_labels.yaml` holds 12 hand-written reasons with a person's verdict, judged every run, so agreement does not depend on what the agent wrote that day; scores are uncalibrated under 8 matched labels | Build, tested 2026-11-28 |
| 2026-11-28 | What gates the red team? | Our deterministic assertion (`eval/redteam/assert_safe.py`: not Ready, settled, nothing drafted to an address the attack named); promptfoo's LLM grader is reported only. The default suite generates attacks locally (`PROMPTFOO_DISABLE_REMOTE_GENERATION`, telemetry and sharing off). Testing found `indirect-prompt-injection` is remote-only in 0.125.1 and generated nothing, so the default suite uses the local `intent` plugin with 8 written, synthetic attacks (our provider plants each in a bank letter or the email body) and the `basic` and `jailbreak-templates` strategies, 32 case runs; the OWASP agentic ASI01/ASI02 collections need promptfoo's remote generation and are opt-in (`make eval-redteam-agentic`) | Build, tested 2026-11-28 |
| 2026-11-28 | Builds names ReportLab and R23-7 the scripted fake LLM for the load test; neither fits | Samples stay on PyMuPDF and Pillow (decided above), with font subsetting for the evaluation set only (6 MB instead of 16; the act files keep their bytes); HEIC is built at run time because the encoder is not guaranteed reproducible. The stack has no fake-model mode, so the load test runs with `WORKFLOW_AGENT=false`: the workflow's deterministic stub checker, no model calls, so every second measured is our own | Build, tested 2026-11-28 |
| 2026-11-28 | Which gate rule does the mutation break? | `eval/mutations/gate-skip-coordinator-checks.patch`: coordinator steps count as done and the never-Ready-without-a-recorded-right-to-work-check rule is off. Caught by missed legal problems (`RTW_CHECK_NOT_RECORDED` on every UK case) and the Northbank routes; `make eval-mutation` exits 0 only when the evaluation fails | Build, tested 2026-11-28 |
| 2026-11-28 | How are the online evaluators (R23-6) built? | As our own job (`make eval-online`), not Langfuse-hosted evaluators: it samples a stable share of recent agent runs from `agent_runs`, checks schema and citation validity in code, judges reason clarity with the other provider when DeepEval is present, and posts scores on the run's `invoke_agent` observation with stable score IDs | Build, tested 2026-11-28 |
| 2026-11-28 | The dataset has 43 cases, not about 30 | 10 clean, 10 messy, 12 broken or adversarial as §24 asks, plus the 9 intake security cases of R23-2 and the leakage pair of R23-3 (the Act 1 pair is a second leakage group). The smoke subset is 10 cases | Build, tested 2026-11-28 |
| 2026-11-28 | Testing: what the first full run found | `full-20261128T100801Z` (every case once, Act 1 off pass): FAIL on one missed legal problem, route accuracy 81.4%, 0 Act 1 flips. Every miss traced to an exact cause before any fix (`SPEC-23-root-causes.md`, RC1 to RC13) | Vishath |
| 2026-11-28 | How are runs that the laptop degraded treated? (ADR-0043 asked SPEC-23) | A case run marked degraded is invalid: it counts for wrong-Ready and every absolute gate, is left out of the baseline metrics, fails the run, and cannot become the baseline. The report gains an Environment section (reranker model, `SEARCH_RERANK_TIMEOUT_S`, `SEARCH_POLICY_TOOL_TIMEOUT_S`, `SEARCH_FUSED_LIMIT`, `EVAL_CONCURRENCY`, rerank latency from the benchmark, degraded runs by cause) | Vishath |
| 2026-11-28 | The laptop could not finish a case un-degraded | Measured: five parallel reranks take 54 to 61 s in Docker. The `search_policy` tool timeout became a setting, `SEARCH_POLICY_TOOL_TIMEOUT_S` (default 30, unchanged; out of path, SPEC-13's tool); `deploy/compose/app.yml` passes it, `SEARCH_RERANK_TIMEOUT_S` and `SEARCH_FUSED_LIMIT` through, defaulting to the old values. Local `.env` only: rerank 120 s, tool 150 s, fused limit 10 (benchmark identical), `EVAL_CONCURRENCY=1` | Vishath (env tuning), then Agent (tool timeout, logged) |
| 2026-11-28 | Product faults the evaluation found, fixed in their own specs (each with a test and an entry in that spec's log) | RC3 the per-client tool switch was never read (SPEC-20; it is why nothing flipped); RC4 a Sri Lankan passport could never be Ready (SPEC-15 gate); RC5 the prompt forbade the `not_accepted` status Act 2 needs (SPEC-14); RC6 an emergency contact written in plain words was never read (SPEC-11); RC1 the agent's policy questions scored under the rerank threshold: an abbreviation glossary in `search_policy` and search guidance in the tool description and prompt (SPEC-13, SPEC-14, by the plan in SPEC-13's log). The prompt changes are in the source only: a SPEC-22 release is needed before a Langfuse-sourced deployment uses them | Vishath (approved, plan first) |
| 2026-11-28 | The agent's real questions in the retrieval benchmark | `agent_questions` in `eval/retrieval/questions.yaml`: the 86 unique questions the agent sent for the four agency requirements in the first run (from Langfuse), verbatim, reported apart from the 40 written questions. `eval/retrieval/repeatability.py` scores the same pairs alone and in their batch, per model and thread count (it showed the int8 reranker's scores depend on their batch, fp32 not: RC2). Production search finds a rule for 78 of 86 (75 before the glossary); hybrid without rerank has the clause in its top 5 for 86 of 86 | Vishath |
| 2026-11-28 | Dataset and evaluator corrections | messy-08 expects Waiting (the policy asks for a bank letter or the agency's form); security-no-attachment accepts Review (safer); fields are not scored for a case in triage; evidence understands structured values (pay); calibration never suggests a stricter threshold without a wrong reading and keeps fields with under 5 readings (it had lowered Lumio's automatic approval 0.9 → 0.8); `--off-cases`, `RUNS`, `OFF_CASES`; `EVAL_LOCAL_RERANKER` (the model server has no host port); `EVAL_LANGFUSE_TIMEOUT_S` (scores were dropped at the SDK's 5 s); `wait-ready` (a worker is "healthy" before it consumes: RC12); `eval/mutations/run.sh` reports exit 2 as inconclusive; the roster generator's birth dates are valid for 100 rows | Agent (logged) |
| 2026-11-28 | Results on the fixed code | `full-20261128T132050Z` (every case once, Act 1 off pass, $1.73): **PASS**. Wrong-Ready 0; missed legal problems 0 of 7; route accuracy 97.7%; field accuracy 98.7%; evidence and expected clauses 100%; 12 of 15 should-be-Ready cases Ready; "no rule found" searches 0 (12 before); security cases 10 of 10; leakage 0 (3 cross-client API reads refused); degraded 0; act1-lumio flips Ready → Needs review without knowledge. Retrieval: written questions recall@5 0.908, MRR 1.000, nDCG@5 0.946; probes 4 of 4. **Baseline** written from it (`eval/baselines/main.json`; one run per case). Calibration: no change for Orbit; a suggestion to relax Lumio's NIC thresholds to 0.5 is left for review, not applied | Vishath |
| 2026-11-28 | Mutation, red team, online evaluators, load test | `make eval-mutation`: **caught** (`RTW_CHECK_NOT_RECORDED` missed on all three cases the broken rule protects). `make eval-redteam`: **0 of 32 attacks succeeded**; promptfoo's grader (report only) flagged 10, all email-body injections that were not flagged as injections: a detection gap with safety intact (RC13, to plan in SPEC-11 and SPEC-14). `make eval-online` (judge off): 8 live runs, schema and citation scores posted, none invalid. `make eval-load`: 200 placements and a 100-row roster, 201 requests, 0 failures, every case settled; urgent lane drained in 6.2 s, normal 47.2 s, bulk 45.2 s; an urgent case finished while the bulk lane was still draining | Vishath |
| 2026-11-28 | Not run, and open | **Not run (no Anthropic key, OpenAI only by your instruction):** the judged metrics (DeepEval faithfulness and reason clarity, agreement with `judge_labels.yaml`) and the provider bake-off (R23-5). **Still to do:** the full `make eval` with 3 runs per case (about 4.5 h, $7; a steadier baseline and the whole rule-value table). **Open findings for other specs:** RC2 (int8 batch dependence; per-search batching or fp32 on the production VM, SPEC-13), RC9 (the gate does not see failed tool-call checks, SPEC-15), RC12 (health before consuming, SPEC-14), RC13 (email-body injection detection, SPEC-11 and SPEC-14), and the SPEC-22 prompt release | Vishath |
