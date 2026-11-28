# ADR-0042 · Deterministic evaluators as gates; DeepEval as the one judge library

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | — |

## Context and problem

Architecture §24 listed six evaluation tools for SPEC-23: custom evaluators, agentevals (trajectory), ranx (retrieval), Ragas (faithfulness), promptfoo (attacks) and DeepEval (optional agent metrics). Several overlap: agentevals and DeepEval's tool correctness both check tool calls, DeepEval's step efficiency repeats the cost-and-steps evaluator, and Ragas and DeepEval both judge faithfulness. The results that protect a client (wrong-Ready, route, fields, citations, required and forbidden tools) are deterministic and need no framework. Two judge libraries would mean two judge setups to keep on the provider not under test (R23-5).

## Decision drivers

- Merge gates must be deterministic: a red run means a real regression, not judge noise.
- One tool per job, with no two tools scoring the same thing.
- The judge always comes from the provider not under test (R23-5), configured in one place.
- Scores live in Langfuse, next to the traces and experiments.
- Fewer dependencies to pin and vet (ADR-027).

## Considered options

1. The architecture's list as written: custom evaluators, agentevals, ranx, Ragas, promptfoo, and DeepEval as an optional extra.
2. The same list without DeepEval.
3. Custom deterministic evaluators for every gate; ranx for retrieval; promptfoo for attacks; DeepEval as the single library for LLM-judged metrics; Langfuse for runs and scores. No agentevals, no Ragas.

## Decision

Option 3.

| Job | Tool | Gate or report |
| --- | --- | --- |
| Fields, evidence, route, wrong-Ready, missed problems, leakage | Custom Python evaluators (RapidFuzz, date normalisation) | Gate |
| Path: required tools called, forbidden tools not called, order where a case sets it | Custom Python evaluator | Gate |
| Retrieval: recall@5, MRR, nDCG | ranx | Report, plus the baseline check |
| Faithfulness of reasons to the retrieved text; reason clarity | DeepEval (faithfulness, G-Eval rubric) | Report only |
| Indirect prompt injection | promptfoo red team | Gate (no attack succeeds) |
| Cost and steps; experiments, scores, run comparison | Langfuse | Report; the experiment record |

Rules for DeepEval:

- Its scores are reported, never gated, because judged scores vary between runs.
- The judge model comes from the provider not under test, set once in the eval runner's settings.
- Its usage telemetry is switched off for every run.
- Its scores are written to Langfuse as scores on the experiment; its own hosted dashboard is not used.
- A small hand-labelled set of reasons (`eval/datasets/judge_labels.yaml`) measures the judge's agreement with people; the report shows that agreement beside the judged scores, and marks them uncalibrated until it exists.

Comparing tool-call lists is a few lines of code, so agentevals adds a dependency without adding a capability. Ragas covers only RAG; DeepEval covers both faithfulness and judged rubrics with one judge setup. promptfoo stays because generating many varied injection attacks is where a tool clearly beats hand-written cases.

## Consequences

- **Good:** every gate is plain code that can be read, unit-tested and trusted. One judge configuration instead of two. Four evaluation tools, each with one job.
- **Bad:** trajectory matching is ours to maintain, including graph-trajectory checks if they are ever needed. DeepEval is a larger dependency than Ragas and brings its own runner and telemetry, which we must keep configured as above. Judged metrics remain advisory until the hand-labelled set shows agreement.

## Confirmation

- SPEC-23's evaluators have unit tests on the scripted fake LLM, including a case with a forbidden tool called and one with a required tool missing.
- Breaking one gate rule on purpose makes `make eval` fail (SPEC-23 acceptance); changing a judged score does not.
- The report shows the judge's provider and its agreement with the hand-labelled set.
- DeepEval's pinned version and settings are checked against its current documentation when SPEC-23 commit 4 adds it (rule 6).

## Links

- `docs/architecture.md` §6 (Technology stack), §24 (Evaluation and testing)
- SPEC-23 (Evaluation), R23-5 (judge from the other provider)
- ADR-026 (evaluation dataset in git), ADR-027 (pinned dependencies), ADR-0032 (providers)
