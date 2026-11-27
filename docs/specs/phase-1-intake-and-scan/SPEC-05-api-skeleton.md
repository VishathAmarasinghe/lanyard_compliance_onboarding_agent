# SPEC-05 · API service skeleton

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 1 · Intake and scan | Not started | Simple · Must (scope P1) | `spec/05-api-skeleton` |

## Goal

A Fastify API with login, roles, case reads and live updates, validated end to end by generated Zod schemas.

## Depends on

SPEC-01, SPEC-03.

## Paths

`apps/api/`.

## Context to read

- `docs/architecture.md` §7 (Services and boundaries: what the API must never do)
- `docs/architecture.md` §18 (Frontend and API: endpoints, errors, paging, idempotency)
- `docs/architecture.md` §20 (Security architecture: application controls)
- `docs/product/build-scope.md` — P1, P2

## Builds

- Fastify with the Zod type provider; OpenAPI at `/v1/docs`; problem+json errors; `/healthz` and `/readyz`.
- Kysely over the read views, with types generated from the database.
- `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`: Argon2id, sessions in Postgres, httpOnly cookie, CSRF token, role guard, login rate limit in Valkey.
- `GET /cases` and `GET /cases/{id}`.
- `GET /stream`: Server-Sent Events fed by Postgres `LISTEN/NOTIFY`.
- A TypeScript outbox writer used inside request transactions.

## Acceptance

- [ ] The seeded coordinator logs in; a wrong password is rate-limited after repeated tries.
- [ ] A request with an invalid body gets a 400 problem response.
- [ ] A `NOTIFY` on case change reaches a connected SSE client.
- [ ] Route tests pass against a real Postgres.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): scaffold Fastify app with Zod validation and OpenAPI` | App setup, health routes |
| 2 | `feat(api): add database access through read views` | Kysely setup, generated types |
| 3 | `feat(api): add login, sessions, roles and CSRF protection` | Auth routes, middleware |
| 4 | `feat(api): add case list and detail endpoints` | Case routes |
| 5 | `feat(api): stream case changes with server-sent events` | Stream route, notify listener |
| 6 | `test(api): add route tests against a real Postgres` | Tests |

## Agent notes

The API never holds case logic and never opens file contents (architecture section 7).

## Review additions

**R05-1 · Coordinators see only their clients** (REVIEW G03, scope P1, P2). Every request transaction sets `app.tenant_id` and `app.user_id` with `SET LOCAL`, so the SPEC-03 views return only the user's assigned clients. The SSE stream filters events the same way. Lands in commits 2 and 5.

- [ ] Logged in as the Northbank coordinator, `GET /cases/<Kasun's Lumio case>` returns 404 and the stream never carries a Lumio event.

**R05-2 · API conventions from §18** (REVIEW G44). Every POST accepts an `Idempotency-Key` header (stored in Valkey with the response for 24 hours; a repeat returns the stored response). Lists use cursor paging. `GET /cases` defaults to urgency order: priority, then start date, then time left. Lands in commits 1 and 4.

- [ ] Two identical POSTs with one `Idempotency-Key` produce one effect and the same response.

**R05-3 · The case record as JSON** (REVIEW G04). `GET /cases/{id}/record` returns the `CaseRecord` contract, the structured JSON the brief asks to see, built from the detail view. Lands in commit 4.

- [ ] The record for a seeded case validates against the `CaseRecord` schema.

**R05-4 · Outbox rows from the API** (REVIEW C11). The TypeScript outbox writer inserts with `producer='api'`; the SPEC-04 relay publishes them. Lands in commit 1.

**R05-5 · Container** (RULES rule 11). Add the API `Dockerfile` (non-root, read-only root filesystem) and its `deploy/compose/app.yml` entry on the `edge` and `core` networks. Lands in commit 1.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
