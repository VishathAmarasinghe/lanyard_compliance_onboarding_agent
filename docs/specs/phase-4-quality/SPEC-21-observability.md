# SPEC-21 · Observability

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Not started | Full · Must (scope P4) | `spec/21-observability` |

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

- [ ] One emailed case shows as one trace in Tempo, from webhook to action, with agent steps in Langfuse.
- [ ] A test fixture containing a NIC produces exported spans without it.
- [ ] The dashboard loads with live data.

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

- [ ] A test trace of Kasun's Lumio case contains each span type above.

**R21-2 · Trace link and cost per client** (REVIEW G24, G25, scope P4, PRD NFR). Store the trace ID on `agent_runs` and the case so the case page (SPEC-17) links to the trace. The dashboard shows cost per case and per client, from `agent_runs` and the `chat` spans. Lands in commits 3 and 5.

- [ ] The case page's trace link opens the matching trace.

**R21-3 · Redaction covers what the masking helper covers** (REVIEW G28). The collector's redaction processor masks the same set as `py_common` `mask()` (NIC old and new, passport numbers, bank account numbers, dates of birth, email addresses, phone numbers), as the second layer. Lands in commit 4.

- [ ] A span attribute with a synthetic passport number and phone number is exported masked.

**R21-4 · Corrections as Langfuse scores** (SPEC-16 Builds). Coordinator corrections and review decisions are sent as Langfuse scores on the run's observations. Lands in commit 3.

**R21-5 · More alerts from §23.** Add: a jump in cost per case, corrections or degraded runs; error-rate spikes; a prompt watchdog mismatch (fired by SPEC-22); a case parked as "model unavailable" too long. Lands in commit 5.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
