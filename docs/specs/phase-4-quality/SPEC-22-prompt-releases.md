# SPEC-22 · Prompt releases

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Not started | Full · Must | `spec/22-prompt-releases` |

## Goal

Prompts are versioned in Langfuse and reach production only through CI, with a safe fallback when Langfuse is unreachable.

## Depends on

SPEC-14, SPEC-21.

## Paths

`prompts/`, `packages/py-common/prompts/`, `scripts/prompts/`.

## Context to read

- `docs/architecture.md` §14 (Prompt engineering and prompt versioning: rules, prompt names, how versions work, who can move production)
- `docs/architecture.md` §13 (Models and fallbacks: degraded mode)
- `docs/architecture.md` §23 (Observability: prompt name and version on spans)

## Builds

- Prompt sources as YAML (messages, model config, primary and fallback variants), using the names from architecture section 14.
- `scripts/prompts publish` creates a Langfuse version labelled `staging`; `promote` moves `production` and writes `prompt_releases` (CI key only).
- A runtime loader that fetches by label with a 60-second cache, plus a bundled copy built into the image that is used only when Langfuse is unreachable and nothing is cached; that run is degraded.
- A watchdog job that compares the live `production` label with `prompt_releases` every minute, alerts and moves the label back.
- Prompt name and version on every model span.

## Acceptance

- [ ] Changing a prompt source creates a new `staging` version only.
- [ ] With Langfuse stopped and an empty cache, the bundled prompt is used and the run is marked degraded.
- [ ] Moving `production` by hand is reverted by the watchdog within a minute.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(prompts): move prompts to versioned sources with variants` | `prompts/` |
| 2 | `feat(prompts): publish prompt versions to Langfuse` | Publish script |
| 3 | `feat(prompts): load prompts by label with cache and bundled fallback` | Loader, build step |
| 4 | `feat(prompts): add promotion with release records and a watchdog` | Promote script, watchdog |

## Agent notes

Protected labels need Langfuse's Enterprise edition when self-hosted; the watchdog is our replacement, so test it properly.

## Review additions

**R22-1 · Every prompt that exists by now** (REVIEW G04, G17). Move all local prompts: `lanyard/agent/system`, `lanyard/read/classify`, one `lanyard/read/<document-type>` per document type including `offer_contract` and `emergency_contact`, `lanyard/draft/candidate-request`, `lanyard/rag/chunk-context`, `lanyard/judge/reason-clarity`. Client tone and templates stay in client config (data), never in a prompt (RULES rule 8). Lands in commit 1.

- [ ] A search of `prompts/` finds no client name and no client rule.

**R22-2 · A separate example pool** (Arch §14, SPEC-23 notes). Few-shot examples live in `prompts/examples/` and a test fails if any example's document or case ID appears in `eval/datasets/`. Lands in commit 1.

**R22-3 · Watchdog container** (RULES rule 11). The watchdog runs as its own `deploy/compose/app.yml` service; a mismatch raises the SPEC-21 alert. Lands in commit 4.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
