# ADR-0037 · The agent ends with a terminal `propose_route` tool, guarded and repaired by the harness

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

The agent must end every run with a validated, cited `ProposedRoute` (architecture §9), on the OpenAI primary and on the Anthropic fallback. Claude Opus 5.5 rejects a forced `tool_choice` (R14-7), and `ProviderStrategy` structured output is not available on every provider. The proposal also carries evidence (exact quotes from documents), which a model asked to copy quotes can get wrong.

## Decision drivers

- One code path for both providers; no forced tool choice.
- A reason may cite only what this run retrieved or computed; quoted words must be in the cited text.
- Evidence must be what the reader actually read, not what the model remembers.
- A bad or missing proposal costs at most one more model turn, then goes to a person.

## Considered options

1. `response_format` structured output (`ProviderStrategy` or `ToolStrategy`) for the proposal.
2. A terminal `propose_route` tool (`return_direct`), `tool_choice: auto`, the citation guard as tool middleware, and a single harness-side repair turn.

## Decision

Option 2.

- `propose_route` is a registered terminal tool whose input names documents by ID; the harness turns it into the contract `ProposedRoute`, filling each item's evidence from this run's readings.
- `CitationGuardMiddleware` validates the call before the tool runs: known citations only, quoted words present in the cited chunk or check, a status for every required item, satisfied items backed by read documents, no coordinator-only item marked satisfied, drafts that exist, a draft before Waiting on candidate. A rejection returns an error tool message listing the problems.
- If the run ends without an accepted proposal, the harness asks once more (`AGENT_REPAIR_ATTEMPTS`, default 1), then ends in Needs review with `INVALID_OUTPUT`.
- Tools that compare identity values take document IDs, not values, so identity numbers never pass through the model and a check cannot be fed the answer the model wants.

## Consequences

- **Good:** identical behaviour on both providers (tested on both factory configurations); evidence is always real; the guard's rules are plain code.
- **Bad:** the proposal's input shape (document IDs instead of evidence) is a tool schema, not the contract itself; the harness owns the conversion.

## Confirmation

`services/workflow/tests/test_agent_harness.py`: the scripted run on both configurations, a rejected citation repaired, two rejections ending as `INVALID_OUTPUT`, a text answer asked once, budgets, refusal, `ModelUnavailable`, the fallback prompt variant; `tools/agent_tools/tests` for the guard's rules.

## Links

- `docs/architecture.md` §9, §13, §14
- SPEC-14 (R14-4, R14-7); SPEC-10 R10-6; ADR-032
