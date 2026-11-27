# SPEC-10 · Model layer

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Done | Full · Must | `spec/10-model-layer` |

## Goal

Every model call goes through one layer with roles, pinned snapshots, retry, fallback, a shared rate limit and a deterministic fake for tests.

## Depends on

SPEC-04.

## Paths

`packages/py-common/llm/`, `config/models.yaml`.

## Context to read

- `docs/architecture.md` §13 (Models and fallbacks: roles, config, failure table, degraded mode, embeddings)
- `docs/architecture.md` §22 (Scalability: provider rate limits, shared token bucket)
- `docs/architecture.md` §28 (Open questions: primary provider by bake-off)

## Builds

- `models.yaml` loader and a factory that returns the chat model for a role (agent, reader, utility, judge) through LangChain provider packages.
- Retry and fallback settings per role; a degraded flag set whenever a fallback is used (architecture section 13).
- A token bucket per provider and model in Valkey, shared by every process.
- An OpenAI embeddings client that stamps model name and dimensions.
- `ScriptedFakeChatModel`: replays a scripted list of tool calls and answers.

## Acceptance

- [x] A simulated 503 from the primary switches to the fallback and sets degraded.
- [x] A schema validation failure does not trigger a fallback.
- [x] Two processes sharing the limiter never exceed the configured budget.
- [x] The fake model drives a small agent to the same result every run.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(llm): add model roles config and chat model factory` | Loader, factory, `models.yaml` |
| 2 | `feat(llm): add retry and fallback with a degraded flag` | Middleware config, flag |
| 3 | `feat(llm): add a shared provider rate limiter in Valkey` | Limiter |
| 4 | `feat(llm): add OpenAI embeddings client with model stamp` | Embeddings client |
| 5 | `test(llm): add a scripted fake chat model for deterministic tests` | Fake model, tests |

## Agent notes

Read the LangChain v1 middleware docs for `ModelRetryMiddleware` and `ModelFallbackMiddleware` before writing code; fall back on infrastructure errors only.

## Review additions

**R10-1 · Providers: OpenAI primary, Anthropic fallback** (decided 2026-11-27; see decisions log). Every role has an OpenAI primary and an Anthropic fallback, through `langchain-openai` and `langchain-anthropic`. Embeddings stay OpenAI-only with no fallback (Arch §13). Lands in commit 1.

| Role | Primary (OpenAI) | Fallback (Anthropic) | Fallback price in / out per 1M tokens |
| --- | --- | --- | --- |
| `agent` | Strongest reasoning model, dated snapshot | `claude-opus-5-5` | $4.00 / $20.00 (cache reads $0.20) |
| `reader` | Mid-size model that reads images, dated snapshot | `claude-sonnet-5-5` | $2.00 / $10.00 (cache reads $0.10) |
| `utility` | Small fast model, dated snapshot | `claude-haiku-5-5` | $0.10 / $0.50 (prompts up to 100K tokens) |
| `judge` (evaluation only) | `claude-opus-5-5` when OpenAI is under test | An OpenAI model when Anthropic is under test (nightly fallback run) | — |
| `embeddings` | `text-embedding-3-large` | None | — |

- **OpenAI snapshots.** Pick the exact dated snapshot IDs from OpenAI's models list when writing commit 1, never from memory, and never a "latest" alias. Record them in the decisions log.
- **Anthropic IDs.** The Anthropic IDs above are complete, pinned model versions. Do not add a date suffix. The "no latest alias" check accepts them as written.
- **Prices.** Prices come from the Anthropic table as of 2026-11-03. Confirm both providers' prices when writing `models.yaml`.
- **The bake-off.** The SPEC-23 bake-off now confirms this split rather than choosing it. If OpenAI loses on the evaluation set, swapping the providers is a `models.yaml` change.

- [x] Loading a config that names an undated OpenAI alias fails with a clear error; the Anthropic IDs above load.

**R10-6 · Anthropic request rules for the fallback** (Anthropic API as of the 2026-10-21 API version). The fallback path must send valid requests, or every fallback becomes an outage. Lands in commit 2.

- **No `temperature`, `top_p` or `top_k`.** Anthropic now returns 400 for them on every model. The factory drops them for Anthropic roles. Determinism comes from structured outputs and low effort.
- **Set effort explicitly** with `output_config.effort`. Claude Opus 5.5 and Claude Haiku 5.5 default to `medium`; Claude Sonnet 5.5 defaults to `high`. Starting values: `agent` medium, `reader` low, `utility` low. They are tuned from evaluation runs.
- **Thinking.** Thinking cannot be disabled on Claude Opus 5.5 (`{type: "disabled"}` returns 400). Leave it adaptive. Never send `budget_tokens`.
- **No forced `tool_choice`.** `any` and `tool` return 400 on Claude Opus 5.5 and Claude Sonnet 5.5. Use `auto` with `strict: true` tools, or structured output (`output_config.format`).
- **No assistant-message prefill.** It returns 400.
- **Check `stop_reason` before reading content.** `refusal` raises `ModelRefused` (R10-3).
- **Server-side refusal fallbacks stay off.** Do not send Anthropic's `fallbacks` parameter or use its refusal-fallback middleware. Retrying a refusal on another model is the answer shopping that Arch §13 rules out, so a refusal goes to Needs review.
- **Prompt caching.** OpenAI caches long prefixes automatically. Anthropic needs `cache_control` breakpoints, so the factory adds one after the fixed system prompt and tool list for Anthropic roles. Verify it with `usage.cache_read_input_tokens`.
- **Long requests.** Use streaming for long or high-`max_tokens` requests on Anthropic to avoid HTTP timeouts.

- [x] A fake-transport test shows that an Anthropic fallback request carries no `temperature` or forced `tool_choice`, and does carry an explicit effort.

**R10-2 · Usage and cost on every call** (REVIEW G25, scope P4, PRD NFR traceability). `models.yaml` carries a price per million input and output tokens (and cached input) per snapshot. A callback records, per call: role, provider, snapshot, prompt name and version (when known), tokens, cost and latency, and adds them to the current run's totals, so SPEC-14 can write `agent_runs` and the case shows its cost. Lands in commit 1.

- [x] A fake-model run reports token and cost totals that match the scripted usage.

**R10-3 · When every model fails, and refusals** (REVIEW G31, Arch §13). If the primary and fallback both fail with infrastructure errors, raise a typed `ModelUnavailable` so the workflow keeps the case in Checking as "model unavailable" and requeues it on a delay queue. A refusal raises `ModelRefused`, is never retried on another model, and sends the case to Needs review. Lands in commit 2.

- [x] A scripted refusal does not call the fallback model.

**R10-4 · Circuit breaker** (REVIEW G31, Should). When the primary's error rate over a window passes a threshold (in Valkey, shared by processes), calls go straight to the fallback for a cool-down; every such run is degraded. Lands in commit 3, or cut if behind.

- [x] After N simulated 503s, the next call skips the primary and is marked degraded.

**R10-5 · Embeddings have no fallback** (Arch §13). The embeddings client raises `EmbeddingsUnavailable` on outage instead of switching models; SPEC-13 turns that into BM25-only retrieval. Lands in commit 4.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Which LLM providers? | OpenAI primary for every role; Anthropic as the fallback (Opus 5.5 agent, Sonnet 5.5 reader, Haiku 5.5 utility); judge from the provider not under test; ADR-032 | You |
| 2026-11-27 | Anthropic server-side refusal fallbacks? | Off: refusals go to Needs review (Arch §13, no answer shopping) | You (by the architecture) |
| 2026-11-27 | Exact OpenAI snapshot IDs | `gpt-6.1-sol` (agent), `gpt-6.1-terra` (reader), `gpt-6-luna` (utility). OpenAI publishes no dated GPT-6 snapshots: each model page lists the bare ID as its only snapshot, and the only dated IDs left are deprecated GPT-5 ones. These IDs match models already probed in production use (no `temperature`; effort values listed per model in `models.yaml`). All three verified live on 2026-11-27 | You |
| 2026-11-27 | How does the "no undated alias" rule (R10-1) fit undated GPT-6 IDs? | An OpenAI ID loads only with a `-YYYY-MM-DD` suffix or when listed under `pinned_undated` in `models.yaml` with the OpenAI page that shows it is the model's only snapshot and the date it was checked. "latest" aliases and `chatgpt-*` never load, even when listed. Embedding IDs (`text-embedding-*`) have no snapshots and load as written | You |
| 2026-11-27 | `ModelFallbackMiddleware` or our own? | Our own `RoleFallbackMiddleware`: LangChain's falls back on every exception, including schema failures and refusals (answer shopping, Arch §13). Ours falls back only when `is_infrastructure_error` is true (LangChain's retryable `ModelError`s, SDK 408/409/429/5xx/529, connection and timeout errors, our own rate-limit wait). `ModelRetryMiddleware` is used as documented, inside the fallback, with the same classifier | Agent |
| 2026-11-27 | When is a run degraded? | As soon as a fallback model is tried, whether or not it then succeeds, and when an open breaker skips the primary. Recorded in the run ledger (`model_run()`) and in agent state as `model_degraded` | Agent |
| 2026-11-27 | Forced tool use on the Anthropic fallback | `create_agent`'s `ToolStrategy` forces `tool_choice="any"`, which Anthropic rejects; on an Anthropic attempt the rules middleware turns it into `ProviderStrategy` (`output_config.format`) and any other forced choice into `auto`. A union `ToolStrategy` cannot convert and raises `ModelRequestInvalid` | Agent |
| 2026-11-27 | How are tokens counted against the shared budget? | Reserve (prompt characters / 4) + the role's `max_tokens` before the call, as providers count it, and settle to the real usage after. Both buckets (tokens and requests per minute) are taken in one Lua script on the Valkey server clock. Non-urgent calls may not spend the `urgent_reserve` share; `urgent_priority()` lifts that. A wait past `max_wait_s` raises `RateLimitWaitExceeded`, which falls back (not retried in place) | Agent |
| 2026-11-27 | Circuit breaker window | Fixed window in Valkey (`window_s`), counted once per model call after retries; non-infrastructure errors count as successes (the provider answered). Async only, like the limiter | Agent |
| 2026-11-27 | Embeddings client | The OpenAI SDK directly (exact `usage.total_tokens` for cost), behind LangChain's `Embeddings` interface; `dimensions: 3072` stamped as `embedding_provider`, `embedding_model`, `embedding_dimensions` in collection metadata | Agent |
| 2026-11-27 | Anthropic prompt caching | `AnthropicPromptCachingMiddleware` inside the fallback, so only Anthropic attempts get `cache_control`. Verified live on 2026-11-27 through the real fallback path (OpenAI forced to 503, `claude-haiku-5-5` answering): the first call wrote 10,839 tokens to the cache, the repeat read 10,839 (`cache_read_input_tokens`). Cache writes are counted from every key langchain-anthropic uses (`cache_creation`, `ephemeral_5m_input_tokens`, `ephemeral_1h_input_tokens`) and priced at the cache-write rate | Agent |
| 2026-11-27 | How does the Anthropic fallback get its credential? | Through the Anthropic SDK's own chain, not a key in a file: the factory builds the SDK clients and passes `api_key` only when `ANTHROPIC_API_KEY` is set (ChatAnthropic would always pass it, even empty, which switches the chain off). Locally that means `ant auth login`; `.env.example` leaves the key empty. Without any credential, workers still start and the fallback fails loudly. Containers will need a key or a mounted profile (SPEC-14, SPEC-25) | You |
| 2026-11-27 | Haiku 5.5 cache prices | Not in Anthropic's table; taken as 0.1x input (reads) and 1.25x input (writes), like the other models. Confirm when the Anthropic account is set up | Agent |
