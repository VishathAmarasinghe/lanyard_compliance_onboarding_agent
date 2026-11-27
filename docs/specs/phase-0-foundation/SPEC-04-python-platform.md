# SPEC-04 · Python platform

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Not started | Full · Must | `spec/04-python-platform` |

## Goal

Shared Python code every worker uses for settings, logging, database, storage and reliable messaging.

## Depends on

SPEC-01, SPEC-03.

## Paths

`packages/py-common/`.

## Context to read

- `docs/architecture.md` §7 (Services and boundaries)
- `docs/architecture.md` §16 (Data architecture: row-level security, personal data)
- `docs/architecture.md` §17 (Messaging and reliability patterns: outbox, inbox, retries, ordering)
- `docs/architecture.md` §20 (Security architecture: secrets, data masking)
- `docs/architecture.md` §21 (Failure handling: poison messages, dead letters)
- `docs/architecture.md` §23 (Observability: masking before export)

## Builds

- Settings (pydantic-settings), JSON logging with trace IDs, a no-op OpenTelemetry bootstrap (wired in SPEC-21).
- Database sessions that run `SET LOCAL app.tenant_id` per transaction.
- An S3 client wrapper for SeaweedFS.
- RabbitMQ publisher with confirms; a consumer base that acknowledges after commit, deduplicates through the inbox table, retries through delay queues and dead-letters after the limit.
- Transactional outbox writer and a relay process.

## Acceptance

- [ ] Integration test: an outbox row is published, consumed once, and a redelivery does nothing.
- [ ] A handler that always fails ends in the dead-letter queue after the retry limit.
- [ ] Database calls without a tenant context raise an error.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(py-common): add settings, logging and tenant-scoped sessions` | Settings, logging, db modules |
| 2 | `feat(py-common): add object storage client` | Storage module |
| 3 | `feat(py-common): add RabbitMQ publisher and consumer with dedupe` | Messaging module |
| 4 | `feat(py-common): add transactional outbox and relay` | Outbox module, relay entry point |
| 5 | `test(py-common): add messaging tests with Testcontainers` | Integration tests |

## Agent notes

Use aio-pika. Retries use TTL delay queues chained through dead-letter exchanges, not per-message priority.

## Review additions

**R04-1 · Mask personal data at the source** (REVIEW G28, scope P3, RULES rule 12). The logging module ships a masking filter for NIC numbers (old `9 digits + V/X` and new 12-digit formats), passport numbers, bank account numbers, dates of birth, email addresses and phone numbers. It applies to message text and structured fields before a line is written. Exported as `mask()` for other modules (Slack messages, span attributes). Lands in commit 1.

- [ ] A log call containing a synthetic NIC and an email address writes neither in clear.

**R04-2 · Poison messages and ordering** (Arch §17). The consumer base sends a message that fails with the same non-transient error class on every attempt straight to the dead-letter queue, with the failure reason in headers. It exposes the envelope's `expected_case_version` to handlers so SPEC-09 can drop stale events. Lands in commit 3.

- [ ] A handler raising a validation error dead-letters on the first attempt, not after the retry chain.

**R04-3 · One relay for both outboxes** (REVIEW C11). The relay drains every unsent `outbox` row regardless of `producer`, so the TypeScript API writes rows and this relay publishes them. The relay is a process with its own `Dockerfile` and `deploy/compose/app.yml` entry (RULES rule 11). Lands in commit 4.

- [ ] A row inserted with `producer='api'` is published by the relay.

**R04-4 · Dead-letter replay script** (REVIEW G41, Should). `python -m py_common.dlq replay <queue> [--limit N]` moves messages from `<queue>.dlq` back to `<queue>`, logging each message ID. Lands in commit 5, or cut if behind.

- [ ] A dead-lettered test message is replayed and consumed once.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
