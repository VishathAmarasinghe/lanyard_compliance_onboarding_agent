# SPEC-02 · Local infrastructure

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Done | Simple · Must | `spec/02-local-infrastructure` |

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

- [x] `make up` reports every service healthy; `make down -v` leaves nothing behind.
- [x] Every queue and dead-letter queue exists after start.
- [x] Both buckets exist; ClamAV answers `PING`.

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

- [x] The definitions file declares the retry chain for every consumer queue.

**R02-2 · App compose file** (REVIEW G36). Create `deploy/compose/app.yml`, included by `make up`, with no services yet. Later specs add one service each (RULES rule 11). `make up` starts infrastructure plus whatever app services exist. Lands in commit 5.

- [x] `make up` works with an empty `app.yml` and with one dummy service added.

**R02-3 · Separate store credentials** (Arch §7, §20). `.env.example` defines a credential per service per store (for example `POSTGRES_API_USER`, `POSTGRES_WORKFLOW_USER`, `QDRANT_READ_KEY`, `QDRANT_WRITE_KEY`, `S3_SCAN_*`, `S3_API_*`), all with dummy values. Roles and grants are created in SPEC-03. Lands in commit 1.

**R02-4 · Ingestion and egress networks** (Arch §20). Add the `egress` network now (unrestricted locally; the allow-listing proxy arrives in SPEC-25) so workers that call model providers join it from the start. Lands in commit 5.

**R02-5 · Provider settings in `.env.example`** (decisions of 2026-11-27). Add dummy values for:

- `OPENAI_API_KEY` and `ANTHROPIC_API_KEY`;
- `EMAIL_MODE` (`test`, `pull` or `push`), `GMAIL_MAILBOX`, `GMAIL_PUBSUB_TOPIC`, `GMAIL_PUBSUB_SUBSCRIPTION` and `GMAIL_PUSH_AUDIENCE`;
- the Gmail read and send credential references, kept separate (`GMAIL_READ_CREDENTIALS`, `GMAIL_SEND_CREDENTIALS`);
- `GOOGLE_SHEETS_CREDENTIALS`, `LUMIO_SHEET_ID` and `SHEET_BACKEND` (`google` or `xlsx`);
- `SLACK_WEBHOOK_URL`.

Defaults keep everything local: `EMAIL_MODE=test`, `SHEET_BACKEND=xlsx`, Mailpit for sending. Lands in commit 1.

- [x] `make up` with the unchanged `.env.example` needs no Google, OpenAI or Anthropic account.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Image versions | Postgres 18.7 (not 19.0, released days earlier), Valkey 9.2.1, Qdrant v1.20.2, RabbitMQ 4.4.1, SeaweedFS 4.55, ClamAV 1.5.5, Mailpit v1.34.0, curl 8.23.0 for one-shot jobs; exact tags, never `latest` | Agent, reported |
| 2026-11-27 | ClamAV image | `clamav/clamav-debian`: the ClamAV project's multi-arch build. `clamav/clamav` (Alpine) is amd64-only and would run emulated on Apple silicon | Agent, reported |
| 2026-11-27 | Host access to stores on a laptop | `dev-ports.yml` (local only) publishes ports on 127.0.0.1 and adds a `devhost` network, because containers on internal networks cannot publish ports. Production (SPEC-25) never loads it | Agent, reported |
| 2026-11-27 | Postgres host port | 5433 by default (inside Docker it stays 5432): a local Postgres held 5432 on this machine, and that is common | Agent, reported |
| 2026-11-27 | `make down -v` | Impossible: `-v` is Make's own `--version` flag. `make down` keeps data; `make down-v` deletes every volume | Agent, reported |
| 2026-11-27 | Makefile outside SPEC-02's paths | Edited, because the acceptance needs `make up` and `make down`: adds `up`, `down`, `down-v`, `ps`, `logs`, `infra-check`, `rabbitmq-definitions` | Agent, reported |
| 2026-11-27 | One-shot jobs and `up --wait` | `rabbitmq-init` and `create-buckets` are in the `init` profile; `make up` waits for health, then runs them with `compose run --rm`, because `--wait` treats a finished job as a failure | Agent, reported |
| 2026-11-27 | Queue topology | Generated from one list (`deploy/rabbitmq/generate_definitions.py`, `--check` for drift) into `definitions.json`, imported by the init job. Retries publish to `<queue>.retry.<n>` through the default exchange (5 s, 30 s, 2 min TTL) and dead-letter back; rejected messages dead-letter at-least-once to `<queue>.dlq`; quorum delivery limit 10 as a safety net | Agent, reported |
| 2026-11-27 | Events with no consumer (`scan.passed`, `scan.failed`) | The `lanyard` exchange's alternate exchange sends them to `unrouted` (max 10,000, oldest dropped), so no publish is silently lost | Agent, reported |
| 2026-11-27 | Who owns RabbitMQ topology? | The definitions file. Service users have `configure: ^$`, so SPEC-04 consumers must declare queues passively (or not at all), never with their own arguments | Agent, reported |
| 2026-11-27 | Per-service credentials (R02-3) | RabbitMQ users `lanyard_relay`, `lanyard_scan`, `lanyard_workflow`, `lanyard_ingestion` (no API user: the API only writes outbox rows); Valkey ACL users per service with `-@admin -@dangerous`, default user off; S3 identities scoped per bucket (the API may write quarantine and read clean, to sign download URLs); Qdrant write and read-only keys. Postgres roles come in SPEC-03 | Agent, reported |
| 2026-11-27 | The `edge` network | Declared, but Compose creates a network only when a service joins it; it appears when SPEC-05 attaches the API | Agent, reported |
| 2026-11-27 | Follow-up for SPEC-04 | Prove per-queue RabbitMQ permissions over AMQP (for example, `lanyard_scan` cannot consume `case.urgent`); the management API check here returns 401 because service users have no management login | Agent, reported |
