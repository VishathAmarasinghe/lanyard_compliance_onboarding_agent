# SPEC-02 · Local infrastructure

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Not started | Simple · Must | `spec/02-local-infrastructure` |

## Goal

`make up` starts every data store and broker locally, healthy and configured.

## Depends on

SPEC-00.

## Paths

`deploy/compose/`, `deploy/rabbitmq/`, `.env.example`.

## Context to read

- `docs/architecture.md` §6 (Technology stack)
- `docs/architecture.md` §16 (Data architecture: object storage buckets)
- `docs/architecture.md` §17 (Messaging: the queue table, quorum queues, dead letters)
- `docs/architecture.md` §20 (Security architecture: network zones)
- `docs/architecture.md` §25 (CI/CD and deployment)

## Builds

- Compose services: Postgres, Valkey, Qdrant, RabbitMQ (with management UI), SeaweedFS (S3 gateway), ClamAV (daemon + freshclam), Mailpit for local email.
- RabbitMQ definitions file: exchanges, the queues from architecture section 17, lanes, dead-letter queues, quorum queues.
- A one-shot job that creates the `quarantine` and `clean` buckets.
- Docker networks `edge`, `core` and `scan` (internal); health checks with sensible start periods.

## Acceptance

- [ ] `make up` reports every service healthy; `make down -v` leaves nothing behind.
- [ ] Every queue and dead-letter queue exists after start.
- [ ] Both buckets exist; ClamAV answers `PING`.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `build(infra): add compose stack for Postgres, Valkey and Qdrant` | Base compose file, `.env.example` |
| 2 | `build(infra): add RabbitMQ with lanes and dead-letter queues` | RabbitMQ service, definitions file |
| 3 | `build(infra): add SeaweedFS with quarantine and clean buckets` | SeaweedFS service, bucket job |
| 4 | `build(infra): add ClamAV and Mailpit for local development` | Both services |
| 5 | `build(infra): add Docker networks and health checks` | Network and health-check changes |

## Agent notes

ClamAV needs several GB of memory while loading signatures, and the first signature download takes minutes; give its health check a long start period.

## Review additions

**R02-1 · Retry delay queues** (Arch §17). The SPEC-04 consumer retries through TTL delay queues chained by dead-letter exchanges. Declare them here with the other queues: for each consumer queue, `<queue>.retry.1`, `.retry.2`, `.retry.3` with growing TTLs, then `<queue>.dlq`. Lands in commit 2.

- [ ] The definitions file declares the retry chain for every consumer queue.

**R02-2 · App compose file** (REVIEW G36). Create `deploy/compose/app.yml`, included by `make up`, with no services yet. Later specs add one service each (RULES rule 11). `make up` starts infrastructure plus whatever app services exist. Lands in commit 5.

- [ ] `make up` works with an empty `app.yml` and with one dummy service added.

**R02-3 · Separate store credentials** (Arch §7, §20). `.env.example` defines a credential per service per store (for example `POSTGRES_API_USER`, `POSTGRES_WORKFLOW_USER`, `QDRANT_READ_KEY`, `QDRANT_WRITE_KEY`, `S3_SCAN_*`, `S3_API_*`), all with dummy values. Roles and grants are created in SPEC-03. Lands in commit 1.

**R02-4 · Ingestion and egress networks** (Arch §20). Add the `egress` network now (unrestricted locally; the allow-listing proxy arrives in SPEC-25) so workers that call model providers join it from the start. Lands in commit 5.

**R02-5 · Provider settings in `.env.example`** (decisions of 2026-11-27). Add dummy values for:

- `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`;
- `EMAIL_MODE` (`test`, `pull` or `push`), `GMAIL_MAILBOX`, `GMAIL_PUBSUB_TOPIC`, `GMAIL_PUBSUB_SUBSCRIPTION` and `GMAIL_PUSH_AUDIENCE`;
- the Gmail read and send credential references, kept separate (`GMAIL_READ_CREDENTIALS`, `GMAIL_SEND_CREDENTIALS`);
- `GOOGLE_SHEETS_CREDENTIALS`, `LUMIO_SHEET_ID` and `SHEET_BACKEND` (`google` or `xlsx`);
- `SLACK_WEBHOOK_URL`.

Defaults keep everything local: `EMAIL_MODE=test`, `SHEET_BACKEND=xlsx`, Mailpit for sending. Lands in commit 1.

- [ ] `make up` with the unchanged `.env.example` needs no Google, OpenAI or Anthropic account.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
