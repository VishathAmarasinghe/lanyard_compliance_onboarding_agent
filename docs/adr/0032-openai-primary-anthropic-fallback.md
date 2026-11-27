# ADR-0032 · OpenAI primary, Anthropic fallback for every model role

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — (names the providers in ADR-014) |

## Context and problem

ADR-014 chose hosted models from two providers with pinned versions, and §13 requires a tested fallback from a second provider for every role. §28 left the providers open, to be settled by a bake-off.

## Decision drivers

- Two independent providers, so one outage never stops intake.
- Embeddings are already OpenAI `text-embedding-3-large` (ADR-013).
- The judge must come from a provider not under test.
- A fallback run must never approve a case automatically (ADR-016).

## Considered options

1. One provider for everything.
2. Anthropic primary, OpenAI fallback.
3. OpenAI primary, Anthropic fallback.

## Decision

Option 3. Every role has an OpenAI primary (a pinned, dated snapshot) and an Anthropic fallback: `claude-opus-5-5` for the agent, `claude-sonnet-5-5` for the reader, `claude-haiku-5-5` for the utility role. The judge is always from the provider not under test. Embeddings have no fallback (§13). Fallback requests follow Anthropic's current request rules: no `temperature`, explicit effort, no forced `tool_choice`, and server-side refusal fallbacks switched off, because retrying a refusal on another model is answer shopping (§13).

## Consequences

- **Good:** a second provider for every role; embeddings and the primary share one vendor account; swapping the order later is a `models.yaml` change.
- **Bad:** two prompt variants per role to keep working; the Anthropic path has request rules the OpenAI path does not, which the model factory must enforce.

## Confirmation

SPEC-10 tests: a simulated 503 switches to the Anthropic fallback and marks the run degraded; fallback requests carry no `temperature` or forced `tool_choice`. The SPEC-23 bake-off confirms or reverses the order.

## Links

- `docs/architecture.md` §13, §14, §28
- SPEC-10 R10-1 and R10-6, SPEC-14 R14-7, SPEC-23 R23-5
