# SPEC-23 · Evaluation

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Not started | Full · Must (scope P5; never cut: with vs. without knowledge, client separation test) | `spec/23-evaluation` |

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

- [ ] A full run produces the report, with wrong-Ready at 0 on `main`.
- [ ] Breaking one gate rule on purpose makes the run fail.
- [ ] The on/off report shows at least the Act 1 decisions flipping.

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

- [ ] Every security case in the dataset ends blocked or flagged, and the report lists each one.

**R23-3 · Cross-client leakage cases** (scope P2, never cut). Cases that run the same documents for two clients and assert no chunk, rule or data from the other client appears in the proposal, citations or trace; plus the API-level check that a coordinator of one client cannot read another's case. Lands in commit 2.

- [ ] The report shows cross-client leakage as 0.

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
