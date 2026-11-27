# SPEC-04 · Python platform

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Done | Full · Must | `spec/04-python-platform` |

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

- [x] Integration test: an outbox row is published, consumed once, and a redelivery does nothing.
- [x] A handler that always fails ends in the dead-letter queue after the retry limit.
- [x] Database calls without a tenant context raise an error.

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

- [x] A log call containing a synthetic NIC and an email address writes neither in clear.

**R04-2 · Poison messages and ordering** (Arch §17). The consumer base sends a message that fails with the same non-transient error class on every attempt straight to the dead-letter queue, with the failure reason in headers. It exposes the envelope's `expected_case_version` to handlers so SPEC-09 can drop stale events. Lands in commit 3.

- [x] A handler raising a validation error dead-letters on the first attempt, not after the retry chain.

**R04-3 · One relay for both outboxes** (REVIEW C11). The relay drains every unsent `outbox` row regardless of `producer`, so the TypeScript API writes rows and this relay publishes them. The relay is a process with its own `Dockerfile` and `deploy/compose/app.yml` entry (RULES rule 11). Lands in commit 4.

- [x] A row inserted with `producer='api'` is published by the relay.

**R04-4 · Dead-letter replay script** (REVIEW G41, Should). `python -m py_common.dlq replay <queue> [--limit N]` moves messages from `<queue>.dlq` back to `<queue>`, logging each message ID. Lands in commit 5, or cut if behind.

- [x] A dead-lettered test message is replayed and consumed once.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Module name | `py_common`, as the spec's `python -m py_common.dlq` shows (distribution `lanyard-py-common`). Logging lives in `py_common.log`, so it never shadows the standard library's `logging`. | Agent |
| 2026-11-27 | How do dead-lettered messages get their failure reason in headers, when a broker reject cannot add headers? | The consumer publishes a copy to `<queue>.dlq` through the default exchange, with `x-lanyard-failure-reason` (masked), `x-lanyard-failure-class`, `x-lanyard-attempt`, `x-lanyard-queue` and `x-lanyard-consumer`, then acknowledges. If that publish fails, it rejects the message, and the broker's own dead-letter path still catches it. Retries publish to `<queue>.retry.<n>` the same way. Both fit the service users' existing write permission on `amq.default`. | Agent |
| 2026-11-27 | Which failures skip the retry chain (R04-2)? | `PermanentError`, pydantic `ValidationError` (including a body that is not a valid envelope), `IntegrityError`, `DataError` and `MissingTenantError`. Everything else is retried 3 times (the topology's retry queues), then dead-lettered. | Agent |
| 2026-11-27 | How does a handler drop a stale event? | It raises `StaleMessage`. The handler runs inside a savepoint, so its writes roll back, while the inbox row commits and the message is acknowledged. `MessageContext.expected_case_version` exposes the envelope's value for SPEC-09. | Agent |
| 2026-11-27 | How does the relay drain every tenant under row-level security? | It serves the tenants in `LANYARD_TENANTS` (comma-separated) and drains each in its own tenant-scoped transaction, using the workflow database role. No new database role is needed. | Agent |
| 2026-11-27 | `write_outbox` and the API role's grants | The API may insert outbox rows but not read them. An `ON CONFLICT` with a target, or `RETURNING`, needs `SELECT`, so the writer uses a bare `ON CONFLICT DO NOTHING` and checks the row count. SPEC-05's TypeScript outbox writer must do the same. | Agent |
| 2026-11-27 | What happens when the relay starts before the broker users or the schema exist? | It retries with backoff instead of exiting, and its heartbeat keeps the container healthy, so `make up` (which runs `rabbitmq-init` after `--wait`) and a later `make migrate` both work in any order. | Agent |
| 2026-11-27 | Object storage client | boto3 in worker threads (`asyncio.to_thread`), using path-style addressing for SeaweedFS. `boto3-stubs[s3]` is a development dependency for strict mypy. | Agent |
| 2026-11-27 | Tests without a pytest asyncio plugin | Async tests run their scenario with `asyncio.run`. Shared test helpers live in `tests/platform_testkit.py` (a unique name, since every package's tests have a `conftest.py`). The broker tests load the real topology from `deploy/rabbitmq/generate_definitions.py` into a fresh vhost per test, with 200 ms retry delays. | Agent |
| 2026-11-27 | Paths outside `packages/py-common/` | Root `pyproject.toml` and `uv.lock` (workspace member and dependencies), `.env.example` (`RABBITMQ_HOST`, `S3_ENDPOINT`, `LANYARD_*`), `deploy/compose/app.yml` (the relay service, rule 11) and a root `.dockerignore` (keeps `node_modules`, `.venv` and `.git` out of every image build context). The relay's `Dockerfile` is `packages/py-common/Dockerfile`. | Agent |
