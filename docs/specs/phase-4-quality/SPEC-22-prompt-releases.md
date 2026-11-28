# SPEC-22 · Prompt releases

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Done | Full · Must | `spec/22-prompt-releases` |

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

- [x] Changing a prompt source creates a new `staging` version only.
- [x] With Langfuse stopped and an empty cache, the bundled prompt is used and the run is marked degraded.
- [x] Moving `production` by hand is reverted by the watchdog within a minute.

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

- [x] A search of `prompts/` finds no client name and no client rule.

**R22-2 · A separate example pool** (Arch §14, SPEC-23 notes). Few-shot examples live in `prompts/examples/` and a test fails if any example's document or case ID appears in `eval/datasets/`. Lands in commit 1.

**R22-3 · Watchdog container** (RULES rule 11). The watchdog runs as its own `deploy/compose/app.yml` service; a mismatch raises the SPEC-21 alert. Lands in commit 4.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-28 | Source format and variants | One YAML file per prompt (`prompts/**/*.yaml`: `name`, `config`, optional `examples`, `variants`). One Langfuse version holds every variant: the primary is the text and the others go in `config.variants`, so a fallback can never drift onto another version. A run that used the fallback records `lanyard/agent/system#fallback` at the primary's version | Agent |
| 2026-11-28 | Langfuse prompt type | `text`, not `chat`: every prompt is one system message, and the reader and drafter compose their own user messages. Placeholders other than `{{examples}}` (the judge's `{{route}}`, `{{reasons}}`) are left for Langfuse to fill | Agent |
| 2026-11-28 | Renames (R22-1) | `lanyard/rag/chunk_context` becomes `lanyard/rag/chunk-context`; `lanyard/agent/system-fallback` becomes the `fallback` variant of `lanyard/agent/system`; `lanyard/read/reader` (the shared reader part) is kept; `lanyard/judge/reason-clarity` is new. Document types keep their underscores (`lanyard/read/offer_contract`) | Agent |
| 2026-11-28 | What `config` holds | Role and temperature (and the judge's score name and range). Dated snapshots stay in `config/models.yaml`, so a model change is still reviewed there; the loader does not apply `config` at run time | Agent |
| 2026-11-28 | Examples (R22-2) | The agent's three examples moved to `prompts/examples/agent-system.yaml`, each with an `id`, the IDs it mentions (`refs`) and per-variant text, rendered into `{{examples}}` before publishing so each Langfuse version is the complete prompt. A test fails if any ID or ref appears in `eval/datasets/` | Agent |
| 2026-11-28 | Version of a local prompt | `PROMPTS_SOURCE=local` (the default for development and tests) serves the git sources at version 0, meaning "not published", never degraded. `langfuse` is for the stack and the VM | Agent |
| 2026-11-28 | Publish idempotency | Each version's config carries `source_sha256`; `publish` compares it with the `latest` version and creates nothing when equal. A version made by hand in the UI has no hash, so the next publish restores the source as a new staging version | Agent |
| 2026-11-28 | Loader behaviour during an outage | The SDK's `get_prompt` with a 60 s TTL serves a stale copy while it refreshes in the background, so a prompt fetched once never blocks. A failed fetch opens a 30 s window (`PROMPTS_RETRY_AFTER_SECONDS`) in which prompts not yet fetched go straight to the bundle, so an outage does not add a fetch timeout to every call. A bundled prompt calls `mark_degraded` and counts `lanyard_prompt_fallbacks` | Agent |
| 2026-11-28 | Where the bundle comes from | `prompts/bundle.json` is git-ignored; CI writes it from the `production` label (`scripts/prompts bundle`) before building images (SPEC-24). An image without one falls back to its own git sources at version 0, still marked degraded | Agent |
| 2026-11-28 | When prompts are fetched | At the start of each agent run, each chunk-header batch and each reader call (through the loader's cache), inside the run's ledger so a fallback marks that run. The harness also fetches once at start-up so a missing prompt fails the process early | Agent |
| 2026-11-28 | Who can approve a version | `promote` writes `prompt_releases` and the audit rows as the `lanyard_prompts` role (CI only) before moving the label, so a failed label move is repaired by the watchdog. The watchdog has its own role, `lanyard_prompt_watchdog` (read `prompt_releases`, write `audit_log`): it can restore an approved version but never approve one | Agent |
| 2026-11-28 | Watchdog cases | Live label differs: moved back (`reverted`); label missing: restored (`missing`); a `production` label on a prompt with no release: reported only (`unapproved`), since Langfuse cannot remove a label and there is nothing to go back to. Each counts `lanyard_prompt_watchdog_mismatches` (the SPEC-21 alert) and writes one audit row per tenant | Agent |
| 2026-11-28 | Watchdog image | The py-common image with the `lanyard-prompt-watchdog` entry point (as the scheduler reuses the workflow image), its own `app.yml` service and health check (a heartbeat touched after every pass, failed or not; failures show in `lanyard_prompt_watchdog_checks`) | Agent |
| 2026-11-28 | Label semantics, checked live | Against Langfuse 4.79.0: `update_prompt(new_labels=[...])` adds labels and moves them off other versions; it does not remove the version's other labels (`staging` stays) | Agent |
