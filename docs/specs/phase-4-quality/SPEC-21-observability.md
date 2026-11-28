# SPEC-21 · Observability

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Done | Full · Must (scope P4) | `spec/21-observability` |

## Goal

One case is one trace across every process, agent steps show in Langfuse, and no personal data leaves the app VM.

## Depends on

SPEC-14.

## Paths

`packages/py-common/telemetry/`, `packages/ts-common/telemetry/`, `deploy/otel/`, `deploy/compose/ops.yml`, `deploy/grafana/`.

## Context to read

- `docs/architecture.md` §23 (Observability: spans, pipeline, dashboards, alerts, online evaluators)
- `docs/architecture.md` §20 (Security architecture: data masked twice)
- `docs/architecture.md` §25 (CI/CD and deployment: the ops VM)
- `docs/product/build-scope.md` — P4

## Builds

- OpenTelemetry SDKs in TypeScript and Python with the GenAI conventions at a pinned version; the spans from architecture section 23.
- `traceparent` carried in every message envelope; Langfuse's LangGraph callback handler on the agent.
- A collector with a redaction processor (NIC, passport numbers, email addresses, bank details) exporting to Langfuse over OTLP/HTTP, Tempo, Prometheus and Loki.
- An ops compose stack: self-hosted Langfuse v4 with its Postgres, ClickHouse, Valkey and object storage; Grafana, Prometheus, Tempo, Loki.
- One Grafana dashboard (queues, dead letters, scan verdicts, cost per case) and alert rules (any dead letter, oldest message age, stale signatures).

## Acceptance

- [x] One emailed case shows as one trace in Tempo, from webhook to action, with agent steps in Langfuse.
- [x] A test fixture containing a NIC produces exported spans without it.
- [x] The dashboard loads with live data.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(telemetry): instrument API and workers with OpenTelemetry` | SDK setup, spans |
| 2 | `feat(telemetry): carry trace context through messages` | Envelope changes |
| 3 | `feat(telemetry): trace agent runs in Langfuse` | Callback handler |
| 4 | `build(ops): add collector with redaction and the ops stack` | `deploy/otel/`, `ops.yml` |
| 5 | `build(ops): add Grafana dashboard and alert rules` | `deploy/grafana/` |

## Agent notes

Langfuse's OTLP endpoint accepts HTTP only, not gRPC. Langfuse v4 evaluates observations, not whole traces.

## Review additions

**R21-1 · Every span in §23, with its attributes.** `invoke_workflow`, `scan` (verdict, true type, signature age), `invoke_agent` (budget used, proposed route, degraded), `chat` (snapshot, prompt name and version, tokens, cost), `execute_tool` (masked arguments), `retrieval` (collection, filters, rerank scores, "no rule found"), `policy_gate` (proposed and final route, changed conditions), `action` (idempotency key, external ID). Lands in commit 1.

- [x] A test trace of Kasun's Lumio case contains each span type above.

**R21-2 · Trace link and cost per client** (REVIEW G24, G25, scope P4, PRD NFR). Store the trace ID on `agent_runs` and the case so the case page (SPEC-17) links to the trace. The dashboard shows cost per case and per client, from `agent_runs` and the `chat` spans. Lands in commits 3 and 5.

- [x] The case page's trace link opens the matching trace.

**R21-3 · Redaction covers what the masking helper covers** (REVIEW G28). The collector's redaction processor masks the same set as `py_common` `mask()` (NIC old and new, passport numbers, bank account numbers, dates of birth, email addresses, phone numbers), as the second layer. Lands in commit 4.

- [x] A span attribute with a synthetic passport number and phone number is exported masked.

**R21-4 · Corrections as Langfuse scores** (SPEC-16 Builds). Coordinator corrections and review decisions are sent as Langfuse scores on the run's observations. Lands in commit 3.

**R21-5 · More alerts from §23.** Add: a jump in cost per case, corrections or degraded runs; error-rate spikes; a prompt watchdog mismatch (fired by SPEC-22); a case parked as "model unavailable" too long. Lands in commit 5.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-28 | Redaction patterns | The collector's `redaction` processor uses RE2, which has no look-arounds, so number patterns take one boundary character with them. ID-shaped keys (`*_id`, `*.id`, `trace_id`, idempotency keys) are ignored so UUID segments and case IDs stay searchable; the first layer (`mask()` in each process) already checked them. `transform/mask` applies the same patterns to log bodies, span events and status messages, which `redaction` does not read. `test_collector_config.py` runs the real file's patterns over synthetic samples | Agent |
| 2026-11-28 | Where the `retrieval` span sits | On the agent's `search_policy` tool, not inside `PolicySearch`, so the admin test search (SPEC-20) does not create agent-looking spans | Agent |
| 2026-11-28 | Oldest-message alert | RabbitMQ exposes no head-of-queue timestamp metric, so the alert uses the p99 of `lanyard_messaging_wait_seconds` (occurred_at to handling) plus a stuck-queue rule (ready messages and no consumption for 10 minutes) | Agent |
| 2026-11-28 | Cost per case and per client | The gate records `lanyard_case_cost_usd` (the case's agent-run cost so far) at each decision, per client; the dashboard reads Prometheus only, with no Postgres data source on the ops VM | Agent |
| 2026-11-28 | TypeScript SDK line | OpenTelemetry JS 2.x (api 1.9.1, sdk 2.12.1, exporter 0.223.2, semconv 1.44.0): the 3.x line needs Node 22.15 or later. The API bundle gets a real `require` (an esbuild banner) because the bundled CommonJS SDK requires `@opentelemetry/api`; without it the image crashed at start, which only the live stack showed | Agent |
| 2026-11-28 | Incoming `traceparent` at the API | Ignored: each request starts a root span, so a caller cannot attach its own trace to ours. The intake trace ID is stored on the case (`cases.trace_id`) for the case-page link before any agent run exists | Agent |
| 2026-11-28 | Agent steps to Langfuse | The Langfuse client is registered on each worker's own tracer provider with a null exporter; its LangChain callback handler's spans leave through the process's masked exporter and the collector, which forwards only GenAI spans to Langfuse (`filter/langfuse`). Nothing goes from a worker straight to Langfuse, so the collector's redaction always runs | Agent |
| 2026-11-28 | Ops stack locally | A separate compose project (`make ops-up`, project `lanyard-ops`) joined by the external network `lanyard-ops`, created `--internal` by `make up` and `make ops-up`; the published UIs (Langfuse 3300, Grafana 3301, Prometheus 9096) sit on a separate `ui` network because Docker publishes no ports for a container on internal networks only. Tempo and Loki images are distroless, so they carry no health check | Agent |
| 2026-11-28 | Memory locally | The app stack and the ops stack together need more than the 8 GB Docker Desktop default: ClamAV was OOM-killed while loading signatures. On the VMs they are separate machines (architecture section 25); locally, give Docker 12 GB or stop services you do not need while the ops stack runs | Agent |
| 2026-11-28 | Which spans Langfuse keeps | Our GenAI spans only. The live case showed every model and tool call twice in Langfuse: the callback handler's observations (no prompt link; OpenAI cache reads filed as cache writes) beside our `chat` and `execute_tool` spans. Langfuse priced both itself ($0.13 and $0.06 for a run the ledger charged $0.051). `filter/langfuse` now drops the `langfuse-sdk` scope, so those spans go to Tempo only; `chat` spans carry the ledger's split usage and cost (`langfuse.observation.usage_details`, `cost_details`), and the inner steps between GenAI spans (`workflow.checking`, `workflow.review`, `read_document.file`, `read_document.model_call`) are typed `span` so nothing under them is orphaned. Langfuse no longer shows message text; Tempo has the masked handler spans. Supersedes the handler part of "Agent steps to Langfuse" | User |
| 2026-11-28 | Bugs the live case found (outside this spec's paths) | (1) `write_summary` stored the `PassSummary` under the event payload's `summary` key, overwriting the timeline line; a real run's cited chunks made it 13 KB and the case page failed (the contract's `Note` is 2000 characters). The pass summary now has its own key, `pass_summary`; readers fall back to `summary` for older events, and the API cuts an over-long timeline summary instead of failing the page. (2) The agent's degraded note said "a fallback model was used" for any degraded reason (the reranker, a bundled prompt); it now appears only when a fallback model answered | Agent |
| 2026-11-28 | Reranker on a laptop | The local cross-encoder (`BAAI/bge-reranker-v2-m3` on CPU) took 48 s for one 17-document request with the app and ops stacks running (8 CPUs, load around 15), past `SEARCH_RERANK_TIMEOUT_S=20`, so every live run here was degraded with "reranker unavailable". Search falls back to the fused order as designed. Left unchanged: the timeout and model belong to the model server's spec; on the VMs the ops stack runs on its own machine | Agent |
| 2026-11-28 | Deferred | The failed-backup alert moves to SPEC-25 (backups land there); ClickHouse TTLs for Langfuse's own retention are not set | Agent |
