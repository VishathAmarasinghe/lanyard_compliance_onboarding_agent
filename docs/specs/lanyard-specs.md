# Lanyard — Implementation Specs

Nov 27, 2026 · @Vishath

## How to use these specs

Lanyard is built in 28 specs across six phases. An agent implements one commit point at a time; you review it and make the commit yourself; each phase ends at a gate you can demo.

Every spec says what to build, which paths it may touch, how to prove it works, and the exact commits that land it. The design behind each spec is in [Lanyard — Architecture](https://claude.ai/artifact/79ZqvRK6zXtpsRjdg5sKQX); specs cite its section numbers instead of repeating it.

**The build loop.**

1. Create a branch `spec/NN-short-name` from `main`.
2. Give the agent the spec file and `docs/architecture.md`. Ask for a plan of the first commit point only, then approve or correct it.
3. The agent builds that commit point, runs `make check` and the spec's tests, then stops and prints a summary, the files it changed and a suggested commit message.
4. You read the diff, stage only the listed files (`git add -p` when a file holds unrelated changes) and commit with the message, edited if needed.
5. Repeat for each commit point in the spec's commit plan.
6. Open a pull request, wait for CI, merge with rebase so every commit stays visible on `main`, and tick the acceptance boxes.
7. After the last spec of a phase, run the gate check before starting the next phase.

| Who | Does | Never does |
| --- | --- | --- |
| You | Order of work, plan approval, review, staging, commits, pull requests, merges, gate checks, decisions | Commit code you have not read |
| Agent (Claude Code) | Plans, code, tests and docs inside one spec; suggested commit messages | Run `git commit`, `push`, `merge` or `rebase`; touch another spec's paths without saying so; guess a library API |

**Working in parallel.** After Gate A, up to three agent sessions can run in separate git worktrees: Python (workflow, agent, workers), TypeScript (API and web) and Platform (infrastructure, CI, deployment). `packages/contracts` stays yours: any change to it is its own commit, made first, then the sessions pull it.

**Time.** About 50 working hours inside the 72-hour window. The map below gives the hours per phase; if a phase overruns, cut from the "Build simply" items in the architecture's scope, never from the gate checks.

## Spec map

Work top to bottom: a phase starts only when the gate above it passes, and inside a phase each spec's "Depends on" line sets the order.

&#91;embedded content: spec map · 28 specs, 6 phases, 6 gates\]

Phases 0 and 1 are mostly scaffolding an agent writes quickly; most of your review time goes to phases 2 and 3, where the agent, the gate and human review are built.

## Rules for every spec

These rules apply to every spec, so the specs themselves list only what is particular to them.

### Agent rules

These go into `CLAUDE.md` in SPEC-00, so every session starts with them.

1. Never run `git commit`, `git push`, `git merge`, `git rebase`, `git reset` or `git add -A`. Read-only git (`status`, `diff`, `log`) is fine. Enforced in `.claude/settings.json`:

```json
{
  "permissions": {
    "deny": [
      "Bash(git commit:*)", "Bash(git push:*)", "Bash(git merge:*)",
      "Bash(git rebase:*)", "Bash(git reset:*)", "Bash(git add -A:*)"
    ]
  }
}
```

2. Work one commit point at a time. When it is done, stop and print: what changed, the files to stage, the tests run and their results, and the suggested commit message.
3. Stay inside the spec's paths. If another path must change, stop and explain why first.
4. Shapes come from `packages/contracts`; never redefine them locally. Run `make gen` after any contract change.
5. Write tests with the code. Use the scripted fake LLM; real model calls happen only in `make eval`.
6. Read the current docs before using LangChain, LangGraph, Langfuse, Qdrant or MCP APIs. Use the pinned versions; never rely on memory for an API.
7. No secrets in files. Every new setting goes into `.env.example` with a safe dummy value.
8. No client rules in prompts; the agent never calls write tools; every outbound action goes through the outbox.
9. If the spec is unclear, ask, then record the answer in the spec's decisions log.

### Spec template

| Heading | Contains |
| --- | --- |
| ID and name | `SPEC-NN · short name` |
| Goal | One sentence: what works after this spec |
| Depends on | Specs that must be merged first |
| Paths | Directories the spec may create or change |
| Builds | The deliverables |
| Acceptance | Checkboxes; each is a test or a command with an expected result |
| Commit plan | Numbered commits: message and what to stage |
| Agent notes | Pitfalls, docs to read, architecture sections to follow |
| Decisions log | Empty at the start; filled during the build |

### Definition of done

- Every acceptance box is ticked.
- `make check` passes (lint, types, unit tests), and the spec's integration tests pass.
- New behaviour has tests; new operations have telemetry spans (no-op until SPEC-21).
- Contracts are regenerated if they changed, with no drift.
- New settings are in `.env.example`; the README is updated if a command changed.
- An ADR is added if the spec made or changed a decision.

### Branches and commits

- One short-lived branch per spec, such as `spec/07-scan-worker`, rebased on `main` before the pull request.
- Conventional Commits: `type(scope): subject`, imperative, lower case, at most 72 characters, no full stop. Types: `feat`, `fix`, `test`, `docs`, `build`, `ci`, `chore`, `refactor`, `perf`.
- Scopes match components: `repo`, `contracts`, `infra`, `db`, `py-common`, `llm`, `api`, `web`, `scan`, `workflow`, `extract`, `checks`, `rag`, `model-server`, `agent`, `gate`, `actions`, `mcp`, `calendar`, `prompts`, `telemetry`, `ops`, `eval`, `deploy`, `demo`, `deps`, `agents`.
- The body says why, not what. The footer carries `Refs: SPEC-NN`. An optional `Assisted-by: Claude Code` trailer is honest about how the code was written.
- Every commit builds and passes `make check` on its own, so history can be bisected. Fold fixes into the commit before you make it; no "WIP" or "fix typo" commits on `main`.
- Merge with rebase, not squash, so the commit plan shows on `main` exactly as planned.

```text
feat(scan): add ClamAV scanning with fail-closed handling

Any scanner error now dead-letters the job instead of passing the
file, so an outage can never let an unscanned file reach the clean
bucket.

Refs: SPEC-07
```

### Gates

| Gate | After | Check | Tag |
| --- | --- | --- | --- |
| A | Phase 0 | `make up` and `make check` pass; a message goes from outbox to queue to consumer exactly once, even when redelivered | `v0.1.0` |
| B | Phase 1 | The EICAR file is rejected; a clean PDF sent to the webhook appears as a case in the inbox | `v0.2.0` |
| C | Phase 2 | Act 1: Kasun's PDF reaches Ready for Lumio and Needs review for Northbank, with cited reasons | `v0.3.0` |
| D | Phase 3 | Acts 1 to 3 run end to end on a laptop, including review, approval and sign-off | `v0.4.0` |
| E | Phase 4 | CI fails on a planted wrong-Ready; one case shows as one trace in Langfuse and Tempo | `v0.5.0` |
| F | Phase 5 | Deployed on the VM; the smoke test passes; the video is recorded | `v1.0.0` |

## Phase 0: Foundation

Phase 0 produces an empty system that runs: tooling, contracts, local infrastructure, the database schema and the shared Python platform. Hours 0 to 4; it ends at Gate A.

### SPEC-00 · Repository bootstrap

**Goal.** A monorepo with tooling, agent rules and the architecture in place, where `make check` passes.

**Depends on.** Nothing. **Paths.** Repository root, `docs/`, `.claude/`, empty top-level folders.

**Builds.**

- Folder layout from architecture section 26, with `.gitkeep` in empty folders.
- uv workspace (`pyproject.toml`, Python 3.12 pinned in `.python-version`); pnpm workspace with Turborepo (`package.json`, `pnpm-workspace.yaml`, `turbo.json`, Node LTS pinned in `.nvmrc`).
- `Makefile` targets: `dev`, `up`, `down`, `check`, `test`, `gen`, `migrate`, `seed`, `eval`.
- Pre-commit hooks: ruff, mypy, eslint, prettier, gitleaks.
- `CLAUDE.md` with the agent rules, commands and boundaries; `.claude/settings.json` with the git deny list.
- `docs/architecture.md` (the architecture doc exported as Markdown), `docs/specs/` (this document), `docs/adr/0000-template.md` and an ADR index.
- MIT `LICENSE`, `.gitignore`, `.editorconfig`, a README stub.

**Acceptance.**

- [ ] `make check` passes on the empty workspace.
- [ ] `pre-commit run --all-files` passes.
- [ ] An agent session refuses `git commit` because of the deny list.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `chore(repo): initialise monorepo layout and licence` | Folders, `LICENSE`, `.gitignore`, `.editorconfig`, README stub |
| 2 | `build(repo): add uv and pnpm workspaces with Turborepo` | `pyproject.toml`, `package.json`, `pnpm-workspace.yaml`, `turbo.json`, version files |
| 3 | `chore(repo): add Makefile and pre-commit hooks` | `Makefile`, `.pre-commit-config.yaml` |
| 4 | `docs: add architecture, specs and ADR template` | `docs/` |
| 5 | `chore(agents): add CLAUDE.md and agent permissions` | `CLAUDE.md`, `.claude/settings.json` |

**Agent notes.** Keep `CLAUDE.md` short: rules, commands, where things live. Long design text belongs in `docs/architecture.md`, which `CLAUDE.md` links to.

### SPEC-01 · Contracts

**Goal.** One Pydantic source of truth for every shape that crosses a boundary, with generated TypeScript and Zod.

**Depends on.** SPEC-00. **Paths.** `packages/contracts/`, `packages/ts-common/src/contracts/`.

**Builds.**

- Message envelope (architecture section 17) and events: `scan.requested`, `scan.passed`, `scan.failed`, `case.files_ready`, `case.review_decided`, `case.signoff_decided`, `case.timer_fired`, `action.requested`, `ingest.requested`.
- Case models: `CaseState` (seven states), case summary and detail.
- Document models: `DocumentType`, `Evidence`, `Field`, `CheckResult`, and one schema per type (passport, NIC, BRP, share code result, degree, police clearance, signed NDA, background-check consent, bank details).
- Proposal models: `Reason`, `ItemStatus`, `ProposedAction`, `ProposedRoute` (architecture section 9).
- API request and response models; client settings and approval rules.
- `make gen` exports JSON Schema and generates TypeScript types and Zod; `make gen-check` fails on drift.

**Acceptance.**

- [ ] Example fixtures validate against every model.
- [ ] Schema export is deterministic (same output twice).
- [ ] Generated TypeScript compiles under strict settings.
- [ ] Changing a model without running `make gen` fails `make gen-check`.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): add message envelope and event models` | `envelope.py`, `events.py` |
| 2 | `feat(contracts): add case, document and extraction models` | `case.py`, `documents.py` |
| 3 | `feat(contracts): add proposal, settings and API models` | `proposal.py`, `settings.py`, `api.py` |
| 4 | `build(contracts): generate JSON Schema, TypeScript and Zod` | Generator scripts, `schema/`, generated TS |
| 5 | `test(contracts): add fixtures and a drift check` | Fixtures, tests, `make gen-check` |

**Agent notes.** Generic `Field[T]` produces messy JSON Schema; define concrete aliases (`StrField`, `DateField`) so generated TypeScript stays readable.

### SPEC-02 · Local infrastructure

**Goal.** `make up` starts every data store and broker locally, healthy and configured.

**Depends on.** SPEC-00. **Paths.** `deploy/compose/`, `deploy/rabbitmq/`, `.env.example`.

**Builds.**

- Compose services: Postgres, Valkey, Qdrant, RabbitMQ (with management UI), SeaweedFS (S3 gateway), ClamAV (daemon + freshclam), Mailpit for local email.
- RabbitMQ definitions file: exchanges, the queues from architecture section 17, lanes, dead-letter queues, quorum queues.
- A one-shot job that creates the `quarantine` and `clean` buckets.
- Docker networks `edge`, `core` and `scan` (internal); health checks with sensible start periods.

**Acceptance.**

- [ ] `make up` reports every service healthy; `make down -v` leaves nothing behind.
- [ ] Every queue and dead-letter queue exists after start.
- [ ] Both buckets exist; ClamAV answers `PING`.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `build(infra): add compose stack for Postgres, Valkey and Qdrant` | Base compose file, `.env.example` |
| 2 | `build(infra): add RabbitMQ with lanes and dead-letter queues` | RabbitMQ service, definitions file |
| 3 | `build(infra): add SeaweedFS with quarantine and clean buckets` | SeaweedFS service, bucket job |
| 4 | `build(infra): add ClamAV and Mailpit for local development` | Both services |
| 5 | `build(infra): add Docker networks and health checks` | Network and health-check changes |

**Agent notes.** ClamAV needs several GB of memory while loading signatures, and the first signature download takes minutes; give its health check a long start period.

### SPEC-03 · Database schema

**Goal.** Every table, policy and view from architecture section 16, created by migrations, with demo seed data.

**Depends on.** SPEC-02. **Paths.** `packages/db/` (Alembic and seed).

**Builds.**

- Alembic migrations for all tables in section 16, grouped as in the commit plan.
- Row-level security on `tenant_id`; read views for the API (`api_case_list`, `api_case_detail`, `api_approvals` and the rest).
- An idempotent seed: TalentBridge, Lumio, Orbit and Northbank with settings, rule sets and requirements; a coordinator (Dilini), a compliance lead and an admin with passwords from `.env`.

**Acceptance.**

- [ ] `make migrate` builds the schema from empty.
- [ ] A query without a tenant set returns no rows (row-level security test).
- [ ] Running `make seed` twice leaves one copy of everything.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(db): add Alembic with tenant, client and user tables` | Alembic setup, first migration |
| 2 | `feat(db): add case, document, extraction and decision tables` | Migration |
| 3 | `feat(db): add outbox, inbox, scheduler and audit tables` | Migration |
| 4 | `feat(db): add knowledge, tool, MCP and prompt release tables` | Migration |
| 5 | `feat(db): enable row-level security and API read views` | Migration |
| 6 | `feat(db): add seed data for TalentBridge and three clients` | Seed script, rule set data |

**Agent notes.** LangGraph creates its own checkpoint tables through the checkpointer's setup call; do not hand-write them.

### SPEC-04 · Python platform

**Goal.** Shared Python code every worker uses for settings, logging, database, storage and reliable messaging.

**Depends on.** SPEC-01, SPEC-03. **Paths.** `packages/py-common/`.

**Builds.**

- Settings (pydantic-settings), JSON logging with trace IDs, a no-op OpenTelemetry bootstrap (wired in SPEC-21).
- Database sessions that run `SET LOCAL app.tenant_id` per transaction.
- An S3 client wrapper for SeaweedFS.
- RabbitMQ publisher with confirms; a consumer base that acknowledges after commit, deduplicates through the inbox table, retries through delay queues and dead-letters after the limit.
- Transactional outbox writer and a relay process.

**Acceptance.**

- [ ] Integration test: an outbox row is published, consumed once, and a redelivery does nothing.
- [ ] A handler that always fails ends in the dead-letter queue after the retry limit.
- [ ] Database calls without a tenant context raise an error.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(py-common): add settings, logging and tenant-scoped sessions` | Settings, logging, db modules |
| 2 | `feat(py-common): add object storage client` | Storage module |
| 3 | `feat(py-common): add RabbitMQ publisher and consumer with dedupe` | Messaging module |
| 4 | `feat(py-common): add transactional outbox and relay` | Outbox module, relay entry point |
| 5 | `test(py-common): add messaging tests with Testcontainers` | Integration tests |

**Agent notes.** Use aio-pika. Retries use TTL delay queues chained through dead-letter exchanges, not per-message priority.

## Phase 1: Intake and scan

Phase 1 gets a file from an email into a case on screen: the API, intake, the scan worker, the web shell and the first version of the case workflow. Hours 4 to 14; it ends at Gate B.

### SPEC-05 · API service skeleton

**Goal.** A Fastify API with login, roles, case reads and live updates, validated end to end by generated Zod schemas.

**Depends on.** SPEC-01, SPEC-03. **Paths.** `apps/api/`.

**Builds.**

- Fastify with the Zod type provider; OpenAPI at `/v1/docs`; problem+json errors; `/healthz` and `/readyz`.
- Kysely over the read views, with types generated from the database.
- `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`: Argon2id, sessions in Postgres, httpOnly cookie, CSRF token, role guard, login rate limit in Valkey.
- `GET /cases` and `GET /cases/{id}`.
- `GET /stream`: Server-Sent Events fed by Postgres `LISTEN/NOTIFY`.
- A TypeScript outbox writer used inside request transactions.

**Acceptance.**

- [ ] The seeded coordinator logs in; a wrong password is rate-limited after repeated tries.
- [ ] A request with an invalid body gets a 400 problem response.
- [ ] A `NOTIFY` on case change reaches a connected SSE client.
- [ ] Route tests pass against a real Postgres.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): scaffold Fastify app with Zod validation and OpenAPI` | App setup, health routes |
| 2 | `feat(api): add database access through read views` | Kysely setup, generated types |
| 3 | `feat(api): add login, sessions, roles and CSRF protection` | Auth routes, middleware |
| 4 | `feat(api): add case list and detail endpoints` | Case routes |
| 5 | `feat(api): stream case changes with server-sent events` | Stream route, notify listener |
| 6 | `test(api): add route tests against a real Postgres` | Tests |

**Agent notes.** The API never holds case logic and never opens file contents (architecture section 7).

### SPEC-06 · Email intake and upload

**Goal.** Inbound emails and manual uploads land safely in quarantine, with a scan requested for every file.

**Depends on.** SPEC-05. **Paths.** `apps/api/src/intake/`, `scripts/dev/`.

**Builds.**

- `POST /webhooks/email` behind an adapter interface, with one adapter for the chosen email provider and a test adapter; HMAC signature and timestamp checks.
- Dedupe by `Message-ID`; attachments and pasted images extracted; per-file and per-email size limits.
- Files stored in quarantine under `quarantine/{tenant}/{upload_id}/{sha256}`; upload records and one `scan.requested` per file written in the same transaction.
- File-sharing links recorded as found, never fetched.
- `POST /intake/upload` for coordinators.
- `make send-email FILE=...` posts a sample email to the local webhook.

**Acceptance.**

- [ ] A repeated webhook creates nothing new.
- [ ] A bad signature gets 401; an oversized file is refused with its reason.
- [ ] A test proves no outbound request is made for a link in the email body.
- [ ] Upload rows and outbox rows commit together or not at all.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): add email adapter interface with signature checks` | Adapter interface, provider and test adapters |
| 2 | `feat(api): store inbound attachments in quarantine with dedupe` | Intake handler, storage calls |
| 3 | `feat(api): request scans through the outbox` | Outbox writes, tests |
| 4 | `feat(api): add manual upload endpoint for coordinators` | Upload route |
| 5 | `chore(dev): add script to send sample emails to the webhook` | Dev script, Makefile target |

**Agent notes.** The email provider is still an open question (architecture section 28); keep the adapter thin so the choice is one file.

### SPEC-07 · Scan worker

**Goal.** Every file is checked and scanned before anything else reads it; any failure keeps it in quarantine.

**Depends on.** SPEC-02, SPEC-04. **Paths.** `services/scan/`.

**Builds.**

- A consumer of `scan.requested` that runs on the `scan` network only.
- Checks in order: size, true type against an allow-list, archive limits (depth, file count, expansion ratio, no encrypted archives), ClamAV `INSTREAM`, Office macros (oletools), PDF active content and encryption (PyMuPDF).
- Image normalisation: HEIC to JPEG, metadata stripped, re-encoded.
- Clean copy to the `clean` bucket with `scan.passed`, or `scan.failed` with a reason; `case.files_ready` when every file in an upload is settled.
- Scanner errors retry and then dead-letter; a file is never passed on error.

**Acceptance.**

- [ ] EICAR fails as infected; a password-protected PDF fails as encrypted; a generated archive bomb fails.
- [ ] A HEIC photo comes out as a JPEG with no metadata.
- [ ] With ClamAV stopped, the job dead-letters and nothing appears in `clean`.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(scan): add scan worker with file type allow-list` | Worker skeleton, type checks |
| 2 | `feat(scan): add ClamAV scanning with fail-closed handling` | ClamAV client, error path |
| 3 | `feat(scan): add archive limits and nested file handling` | Archive module |
| 4 | `feat(scan): add macro and PDF active-content checks` | Office and PDF checks |
| 5 | `feat(scan): normalise images and write clean copies` | Image module, clean writer |
| 6 | `feat(scan): emit files-ready when an upload is settled` | Upload tracking |
| 7 | `test(scan): add EICAR, encrypted, archive-bomb and outage tests` | Tests |

**Agent notes.** Build the EICAR string and the archive bomb at test time; never commit them as files, or scanners will flag the repository.

### SPEC-08 · Web app shell

**Goal.** A Next.js app with login, a role-aware layout and a live inbox.

**Depends on.** SPEC-05. **Paths.** `apps/web/`, `packages/ts-common/`.

**Builds.**

- Next.js App Router with strict TypeScript, Tailwind and shadcn/ui (button, input, form, data table, badge, dialog, sheet, tabs, toasts, dropdown, command palette).
- Login page; role-based route protection in middleware; an app shell whose navigation depends on role.
- A typed API client from the generated contracts, TanStack Query, and an SSE hook.
- `/inbox`: case ID, candidate, client, state badge, urgency and time left, with filters.

**Acceptance.**

- [ ] Login and logout work; a coordinator cannot open admin routes.
- [ ] A case state change updates the inbox without a reload.
- [ ] The Playwright smoke test passes.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(web): scaffold Next.js app with Tailwind and shadcn/ui` | App setup, base components |
| 2 | `feat(web): add login and role-aware app shell` | Auth pages, middleware, layout |
| 3 | `feat(web): add typed API client and live updates` | Client, query setup, SSE hook |
| 4 | `feat(web): add inbox with filters and state badges` | Inbox page |
| 5 | `test(web): add Playwright smoke test for login and inbox` | Tests |

**Agent notes.** Add shadcn/ui components through its CLI, so the source lands in the repo where it can be reviewed.

### SPEC-09 · Case workflow skeleton

**Goal.** A durable case graph that turns a settled upload into a case and moves it through its states, with a stub where the agent will go.

**Depends on.** SPEC-04, SPEC-07. **Paths.** `services/workflow/`, `exports/`.

**Builds.**

- A consumer of `case.files_ready` on the lane queues.
- Case matching: thread headers, then a case reference in the subject, then sender, candidate and client; otherwise a new case flagged for triage.
- A LangGraph case graph with the Postgres checkpointer (thread ID = case ID): Received, Checking (a stub proposal), a stub gate, and the outcome states.
- `case_events` appended on every transition; a per-case advisory lock; lane routing; `NOTIFY` on state change.
- `make export-graphs` writes the case graph as Mermaid and JSON to `exports/`.

**Acceptance.**

- [ ] A clean PDF becomes a case that reaches Needs review through the stub.
- [ ] A redelivered message creates no second case.
- [ ] Two uploads for one case never run in parallel.
- [ ] The graph export exists and matches the code.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): add files-ready consumer and case matching` | Consumer, matcher |
| 2 | `feat(workflow): add case graph with Postgres checkpointer` | Graph, nodes, stub agent and gate |
| 3 | `feat(workflow): record case events and lock each case` | Events, lock |
| 4 | `feat(workflow): route cases to urgent, normal and bulk lanes` | Lane routing |
| 5 | `build(workflow): export the case graph as Mermaid and JSON` | Export script, `exports/` |

**Agent notes.** Follow the interrupt rules in architecture section 15 from the start: side effects only after an interrupt or through the outbox.

## Phase 2: Intelligence

Phase 2 makes Lanyard think: the model layer, extraction, knowledge ingestion, retrieval, the agent and the policy gate with its actions. Hours 14 to 24; it ends at Gate C.

### SPEC-10 · Model layer

**Goal.** Every model call goes through one layer with roles, pinned snapshots, retry, fallback, a shared rate limit and a deterministic fake for tests.

**Depends on.** SPEC-04. **Paths.** `packages/py-common/llm/`, `config/models.yaml`.

**Builds.**

- `models.yaml` loader and a factory that returns the chat model for a role (agent, reader, utility, judge) through LangChain provider packages.
- Retry and fallback settings per role; a degraded flag set whenever a fallback is used (architecture section 13).
- A token bucket per provider and model in Valkey, shared by every process.
- An OpenAI embeddings client that stamps model name and dimensions.
- `ScriptedFakeChatModel`: replays a scripted list of tool calls and answers.

**Acceptance.**

- [ ] A simulated 503 from the primary switches to the fallback and sets degraded.
- [ ] A schema validation failure does not trigger a fallback.
- [ ] Two processes sharing the limiter never exceed the configured budget.
- [ ] The fake model drives a small agent to the same result every run.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(llm): add model roles config and chat model factory` | Loader, factory, `models.yaml` |
| 2 | `feat(llm): add retry and fallback with a degraded flag` | Middleware config, flag |
| 3 | `feat(llm): add a shared provider rate limiter in Valkey` | Limiter |
| 4 | `feat(llm): add OpenAI embeddings client with model stamp` | Embeddings client |
| 5 | `test(llm): add a scripted fake chat model for deterministic tests` | Fake model, tests |

**Agent notes.** Read the LangChain v1 middleware docs for `ModelRetryMiddleware` and `ModelFallbackMiddleware` before writing code; fall back on infrastructure errors only.

### SPEC-11 · Extraction

**Goal.** Any supported document becomes typed JSON with evidence, code checks and computed confidence.

**Depends on.** SPEC-01, SPEC-10. **Paths.** `tools/read_document/`, `tools/checks/`, `prompts/read/`, `data/samples/`.

**Builds.**

- A content-based document classifier, and page splitting for PDFs that hold several documents.
- Readers: digital PDFs through PyMuPDF text and layout; photos and scans through the vision model with structured output and one repair attempt.
- Code checks: MRZ check digits, Sri Lankan NIC (old and new formats, birth date and gender), dates (expiry, issue age), name match with initials expansion (RapidFuzz), image quality.
- The confidence function from architecture section 11.
- Reader prompts as local files (they move to Langfuse in SPEC-22).
- Synthetic, watermarked sample documents for the three acts (Kasun's PDF, Priya's photos, the Orbit roster).

**Acceptance.**

- [ ] Kasun's passport and NIC are extracted with page and quote evidence for every field.
- [ ] MRZ and NIC checks pass known-good vectors and reject altered ones.
- [ ] An unreadable photo gives `unreadable`, never an invented value.
- [ ] A file named "passport" that holds a NIC is classified as a NIC, with the mismatch noted.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(extract): add document classifier and page splitting` | Classifier |
| 2 | `feat(extract): read digital PDFs with layout and evidence` | PDF reader |
| 3 | `feat(extract): read photos and scans with a vision model` | Vision reader, prompts |
| 4 | `feat(checks): add MRZ, NIC, date and name-match checks` | `tools/checks/`, tests |
| 5 | `feat(extract): compute field confidence from checks` | Confidence function, tests |
| 6 | `chore(data): add synthetic sample documents for the three acts` | `data/samples/`, generator script |

**Agent notes.** Keep Docling out of this path; it is heavy on a CPU-only VM and is used only for policy ingestion. Every sample carries a visible "SPECIMEN – SYNTHETIC" watermark.

### SPEC-12 · Knowledge ingestion

**Goal.** Policy documents become versioned, per-client Qdrant collections with dense and sparse vectors and contextual headers.

**Depends on.** SPEC-07, SPEC-10. **Paths.** `services/ingestion/`, `data/policies/`.

**Builds.**

- A consumer of `ingest.requested` (policy files arrive after their own scan).
- Docling parsing; a section splitter with a token cap; a one- or two-sentence contextual header per chunk from the utility model, with the document prompt-cached.
- A collection template with a named dense vector and a `bm25` sparse vector (IDF modifier); dense from OpenAI, sparse from FastEmbed.
- Versioned physical collections behind aliases, with an atomic alias swap; full payload metadata (architecture section 12); registry rows.
- Synthetic policies for Lumio, Orbit, Northbank, the agency standard and the country summaries; `make ingest-demo`.
- `entities__clients` and `entities__institutions` collections.

**Acceptance.**

- [ ] Re-ingesting a policy builds version 2 and moves the alias in one step.
- [ ] Every point carries the full payload.
- [ ] A job for one client cannot write to another client's collection.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(rag): add Qdrant collection template with dense and sparse vectors` | Template, client setup |
| 2 | `feat(rag): parse and split policy documents by section` | Parser, splitter |
| 3 | `feat(rag): add contextual chunk headers with prompt caching` | Header step, prompt |
| 4 | `feat(rag): embed, index and swap collection aliases` | Indexer, registry |
| 5 | `chore(data): add synthetic policies for three clients and shared rules` | `data/policies/` |
| 6 | `feat(rag): build client and institution entity collections` | Entity indexer |

**Agent notes.** Qdrant removed JWT payload filters in 1.16; isolation is a collection per client. Check the current Qdrant Query API docs for sparse vectors and the IDF modifier.

### SPEC-13 · Retrieval

**Goal.** `search_policy` returns the right clause with a citation, or says "no rule found", and can never read another client's data.

**Depends on.** SPEC-12. **Paths.** `services/model-server/`, `tools/search_policy/`, `tools/resolvers/`, `eval/retrieval/`.

**Builds.**

- A model server for `bge-reranker-v2-m3` on CPU, with batching, on the `core` network only.
- Hybrid search: dense top 30 and BM25 top 30 with filters (active, effective date, country, contract type), fused with RRF to 20, reranked to 5, then the threshold.
- Client results ranked above shared ones; the stricter rule wins on conflict; citation payloads.
- `resolve_client` and `resolve_institution`.
- A read-only Qdrant key for the workflow worker; isolation tests; a first 10-question retrieval set with a ranx report (40 questions arrive in SPEC-23).

**Acceptance.**

- [ ] For Northbank, the BRP question returns the right-to-work clause in the top 5.
- [ ] A query with no matching rule returns "no rule found".
- [ ] A forged tool context for another client fails the isolation test.
- [ ] The ranx report runs and prints recall@5, MRR and nDCG.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(model-server): serve the cross-encoder reranker on CPU` | Model server, compose entry |
| 2 | `feat(rag): add hybrid search with RRF fusion and filters` | Search module |
| 3 | `feat(rag): rerank results and apply the no-rule-found threshold` | Rerank and threshold |
| 4 | `feat(rag): add client and institution resolvers` | Resolvers |
| 5 | `test(rag): add isolation tests and a first retrieval benchmark` | Tests, `eval/retrieval/` |

**Agent notes.** The tool takes no client argument; the client comes from the server-side tool context (architecture section 9).

### SPEC-14 · Agent harness and tools

**Goal.** A real agent replaces the stub: typed tools, the middleware stack, budgets and a validated, cited proposal.

**Depends on.** SPEC-09, SPEC-11, SPEC-13. **Paths.** `tools/registry/`, `tools/*`, `services/workflow/agent/`, `prompts/agent/`, `exports/`.

**Builds.**

- A registry decorator (name, risk, approval, timeout, version, enabled clients) and a `ToolContext` with client, case, tenant, clock and calendars, injected by the server.
- Tools from architecture section 9: `list_attachments`, `read_document`, `search_policy`, `get_client_rules`, `find_past_placement`, `check_university`, `validate_nic`, `check_passport_mrz`, `compare_names`, `check_dates`, `draft_email`, `request_human_review`, `propose_route`.
- The agent built with `create_agent` and the middleware stack from section 9, plus our tenant, degraded-flag and citation-guard middleware.
- The agent wired into the Checking node; tool manifest and agent graph exported.

**Acceptance.**

- [ ] A scripted run with the fake model produces a valid `ProposedRoute`.
- [ ] A reason with no citation is rejected by the citation guard.
- [ ] Reaching the model-call limit ends the run with reason "budget".
- [ ] No tool schema exposes a client argument (test).
- [ ] A real-model run on Kasun for Lumio proposes Ready.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(agent): add typed tool registry with server-side context` | Registry, context |
| 2 | `feat(agent): add read and check tools` | Read and check tools |
| 3 | `feat(agent): add drafting, review and propose-route tools` | Remaining tools |
| 4 | `feat(agent): build the agent with middleware and budgets` | Agent factory, system prompt |
| 5 | `feat(agent): add citation guard and proposal validation` | Guard, validator |
| 6 | `feat(workflow): run the agent inside the Checking step` | Node change |
| 7 | `build(agent): export the agent graph and tool manifest` | Export changes |

**Agent notes.** Check the LangChain v1 `create_agent` and structured-output docs; use `ProviderStrategy` where the model supports it.

### SPEC-15 · Policy gate and actions

**Goal.** Code decides every route, and every outbound action happens exactly once.

**Depends on.** SPEC-14. **Paths.** `services/workflow/gate/`, `services/workflow/actions/`.

**Builds.**

- The gate rules from architecture section 8: allowed transitions, Ready conditions, downgrade only, clear failures to Waiting with a drafted request.
- Actions written to the outbox with idempotency keys; an action runner consuming `action.requested`.
- Adapters: `save_record`, `notify_slack` (webhook, faked locally), `append_sheet_row` (Lumio), `send_email` (Mailpit locally), and a stub for `update_client_system` (done in SPEC-19).

**Acceptance.**

- [ ] Rule tests: the gate never upgrades; Northbank never reaches Ready without sign-off; a degraded run never reaches Ready.
- [ ] A duplicated action message sends one email.
- [ ] Gate C passes with real models.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(gate): add policy gate with downgrade-only routing` | Gate module |
| 2 | `test(gate): add rule tests for every client and degraded runs` | Tests |
| 3 | `feat(actions): write actions to the outbox with idempotency keys` | Action writer |
| 4 | `feat(actions): add action runner with record, Slack, sheet and email adapters` | Runner, adapters |

**Agent notes.** The gate is the most important code in the repository: aim for full branch coverage.

## Phase 3: People and flows

Phase 3 brings people in: review and approvals, the screens they use, timers and client sign-off, the bulk roster with MCP, and the admin screens. Hours 24 to 33; it ends at Gate D.

### SPEC-16 · Review and approvals

**Goal.** Cases pause for a person's decision, and risky actions wait for approval, both resuming exactly once.

**Depends on.** SPEC-15. **Paths.** `services/workflow/review/`, `apps/api/src/review/`.

**Builds.**

- A review node that calls `interrupt()` with a review packet (reasons, items, evidence references, degraded flag).
- A consumer of `case.review_decided` that resumes the thread with `Command(resume=decision)`.
- Approval interrupts in the act step for actions whose rule requires it.
- API: `POST /cases/{id}/review`, `GET /approvals`, `POST /approvals/{id}` (approve, edit or reject).
- Decisions stored in `reviews`; corrections saved as dataset candidates (and as Langfuse scores once SPEC-21 lands).

**Acceptance.**

- [ ] Approve sends Lumio to Ready and Northbank to Client sign-off.
- [ ] "Ask for more" moves the case to Waiting with a drafted email that waits for approval.
- [ ] An edited email is sent once, with the edits.
- [ ] A replayed decision message changes nothing; a re-run node repeats no side effect.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): pause cases for review with a review packet` | Review node |
| 2 | `feat(workflow): resume cases from review decisions` | Consumer, resume logic |
| 3 | `feat(workflow): require approval for outbound actions` | Act-step interrupts |
| 4 | `feat(api): add review and approval endpoints` | API routes |
| 5 | `feat(workflow): record corrections as dataset candidates` | Correction capture |

**Agent notes.** Follow the LangGraph interrupt rules: no broad `try/except` around `interrupt()`, stable order, side effects after the interrupt.

### SPEC-17 · Case, review and approval screens

**Goal.** A coordinator can see why a case is where it is and decide each reason with the evidence in view.

**Depends on.** SPEC-08, SPEC-16. **Paths.** `apps/web/app/cases/`, `apps/web/app/approvals/`.

**Builds.**

- `/cases/[id]`: timeline from case events, documents, extracted fields with confidence badges, the requirement checklist, reasons with links to the cited policy text, a trace link.
- A pdf.js viewer that draws evidence boxes from each field's `bbox`.
- `/cases/[id]/review`: one decision card per reason; reject needs a reason code; a panel saying what the agent could not verify; a degraded banner; no approve-all.
- `/approvals`: email preview, edit in a sheet, approve or reject.

**Acceptance.**

- [ ] The submit button stays disabled until every reason has a decision.
- [ ] Clicking a field highlights its evidence box on the page.
- [ ] The Playwright flow approves Northbank's reasons one by one and edits an email.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(web): add case page with timeline and documents` | Case page |
| 2 | `feat(web): show evidence boxes on documents` | Viewer |
| 3 | `feat(web): add review screen with one decision per reason` | Review page |
| 4 | `feat(web): add approvals queue with email editing` | Approvals page |
| 5 | `test(web): add Playwright flow for review and approval` | Tests |

**Agent notes.** The review screen is a security control (architecture section 15, ASI09); do not add shortcuts that approve several reasons at once.

### SPEC-18 · Timers and client sign-off

**Goal.** Cases wait, remind and escalate on their own, and clients that need sign-off approve through a secure link.

**Depends on.** SPEC-16. **Paths.** `services/workflow/scheduler/`, `packages/py-common/calendar/`, `apps/api/src/signoff/`, `apps/web/app/signoff/`.

**Builds.**

- A scheduler loop over `scheduled_jobs` (`FOR UPDATE SKIP LOCKED`) that publishes `case.timer_fired`.
- Reminders, chase limits and review time limits from client settings; urgency counted in working days.
- A working-day calendar module with Sri Lankan public and Poya holidays as a versioned data file (the agent tool on top of it is SPEC-26).
- Sign-off: signed, single-use, expiring tokens (only a hash stored), the sign-off request action, `GET` and `POST /signoff/{token}`, and a minimal `/signoff/[token]` page.

**Acceptance.**

- [ ] With a frozen clock, a reminder fires after the set interval, and the chase limit sends the case to Needs review.
- [ ] A used or expired token is refused.
- [ ] Northbank's Act 1 case goes through sign-off to Ready.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): add a durable scheduler for case timers` | Scheduler |
| 2 | `feat(workflow): add reminders, chase limits and review time limits` | Timer handlers |
| 3 | `feat(calendar): add working-day calendar with Sri Lankan holidays` | Calendar module, data file |
| 4 | `feat(workflow): add client sign-off with signed single-use links` | Tokens, action, API |
| 5 | `feat(web): add client sign-off page` | Page |

**Agent notes.** Timers resume the case thread; no process sleeps while a case waits.

### SPEC-19 · Bulk roster and MCP

**Goal.** Orbit's roster becomes a batch of cases on the bulk lane, and Orbit's ticketing system is reached through MCP.

**Depends on.** SPEC-15. **Paths.** `services/workflow/roster/`, `services/workflow/mcp/`, `services/fake-orbit-mcp/`, `apps/web/app/batches/`.

**Builds.**

- Roster CSV detection, row validation, a batch record and one child case per valid row on the bulk lane; a batch page in the web app.
- A fake Orbit ticketing server built with the MCP Python SDK over streamable HTTP (`create_ticket`, `get_ticket`).
- An MCP client: connection registry, tool discovery, per-client allow-list, risk and approval mapping, description pinning by hash.
- The `update_client_system` action adapter calling MCP.

**Acceptance.**

- [ ] A 25-row roster creates 25 cases, lists invalid rows, and does not delay an urgent case sent at the same time.
- [ ] Orbit's Ready case creates exactly one ticket.
- [ ] A changed tool description disables the tool until an admin approves it again.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): import roster CSV into a batch of cases` | Roster module |
| 2 | `feat(web): add batch progress page` | Page |
| 3 | `feat(mcp): add a fake Orbit ticketing MCP server` | `services/fake-orbit-mcp/` |
| 4 | `feat(mcp): add MCP connections with discovery and allow-lists` | MCP client, registry |
| 5 | `feat(mcp): pin tool descriptions and require re-approval on change` | Pinning |
| 6 | `feat(actions): create Orbit tickets through MCP` | Adapter |

**Agent notes.** Tool descriptions from an MCP server are untrusted input; show them to an admin, never pass them to the agent unreviewed.

### SPEC-20 · Admin screens

**Goal.** An admin and the compliance lead can change clients, rules, knowledge, tools and MCP connections without code.

**Depends on.** SPEC-12, SPEC-17, SPEC-19. **Paths.** `apps/api/src/admin/`, `apps/web/app/admin/`.

**Builds.**

- Admin API endpoints from architecture section 18, each writing to `audit_log`.
- Web pages: clients (automation switch, thresholds, timers, approval rules), rules per contract type, knowledge (upload, versions, activation, ingestion status, test search), tools (enablement per client), MCP connections, users.

**Acceptance.**

- [ ] Turning a client's automation off sends its next case to Needs review.
- [ ] Uploading a policy runs scan and ingestion, and the new version becomes active.
- [ ] The test search shows ranked chunks with scores.
- [ ] Every admin change appears in `audit_log`.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): add admin endpoints for clients, rules and users` | API routes |
| 2 | `feat(api): add knowledge upload, activation and test search` | API routes |
| 3 | `feat(api): add tool and MCP connection management` | API routes |
| 4 | `feat(web): add admin screens for clients, rules and users` | Pages |
| 5 | `feat(web): add knowledge, tool and MCP admin screens` | Pages |

**Agent notes.** Keep these screens plain; they are "Build simply" scope. Spend the time on the review screen instead.

## Phase 4: Quality

Phase 4 makes quality visible and enforced: telemetry, prompt releases, the evaluation suite and the CI pipeline. Hours 33 to 40; it ends at Gate E.

### SPEC-21 · Observability

**Goal.** One case is one trace across every process, agent steps show in Langfuse, and no personal data leaves the app VM.

**Depends on.** SPEC-14. **Paths.** `packages/py-common/telemetry/`, `packages/ts-common/telemetry/`, `deploy/otel/`, `deploy/compose/ops.yml`, `deploy/grafana/`.

**Builds.**

- OpenTelemetry SDKs in TypeScript and Python with the GenAI conventions at a pinned version; the spans from architecture section 23.
- `traceparent` carried in every message envelope; Langfuse's LangGraph callback handler on the agent.
- A collector with a redaction processor (NIC, passport numbers, email addresses, bank details) exporting to Langfuse over OTLP/HTTP, Tempo, Prometheus and Loki.
- An ops compose stack: self-hosted Langfuse v4 with its Postgres, ClickHouse, Valkey and object storage; Grafana, Prometheus, Tempo, Loki.
- One Grafana dashboard (queues, dead letters, scan verdicts, cost per case) and alert rules (any dead letter, oldest message age, stale signatures).

**Acceptance.**

- [ ] One emailed case shows as one trace in Tempo, from webhook to action, with agent steps in Langfuse.
- [ ] A test fixture containing a NIC produces exported spans without it.
- [ ] The dashboard loads with live data.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(telemetry): instrument API and workers with OpenTelemetry` | SDK setup, spans |
| 2 | `feat(telemetry): carry trace context through messages` | Envelope changes |
| 3 | `feat(telemetry): trace agent runs in Langfuse` | Callback handler |
| 4 | `build(ops): add collector with redaction and the ops stack` | `deploy/otel/`, `ops.yml` |
| 5 | `build(ops): add Grafana dashboard and alert rules` | `deploy/grafana/` |

**Agent notes.** Langfuse's OTLP endpoint accepts HTTP only, not gRPC. Langfuse v4 evaluates observations, not whole traces.

### SPEC-22 · Prompt releases

**Goal.** Prompts are versioned in Langfuse and reach production only through CI, with a safe fallback when Langfuse is unreachable.

**Depends on.** SPEC-14, SPEC-21. **Paths.** `prompts/`, `packages/py-common/prompts/`, `scripts/prompts/`.

**Builds.**

- Prompt sources as YAML (messages, model config, primary and fallback variants), using the names from architecture section 14.
- `scripts/prompts publish` creates a Langfuse version labelled `staging`; `promote` moves `production` and writes `prompt_releases` (CI key only).
- A runtime loader that fetches by label with a 60-second cache, plus a bundled copy built into the image that is used only when Langfuse is unreachable and nothing is cached; that run is degraded.
- A watchdog job that compares the live `production` label with `prompt_releases` every minute, alerts and moves the label back.
- Prompt name and version on every model span.

**Acceptance.**

- [ ] Changing a prompt source creates a new `staging` version only.
- [ ] With Langfuse stopped and an empty cache, the bundled prompt is used and the run is marked degraded.
- [ ] Moving `production` by hand is reverted by the watchdog within a minute.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(prompts): move prompts to versioned sources with variants` | `prompts/` |
| 2 | `feat(prompts): publish prompt versions to Langfuse` | Publish script |
| 3 | `feat(prompts): load prompts by label with cache and bundled fallback` | Loader, build step |
| 4 | `feat(prompts): add promotion with release records and a watchdog` | Promote script, watchdog |

**Agent notes.** Protected labels need Langfuse's Enterprise edition when self-hosted; the watchdog is our replacement, so test it properly.

### SPEC-23 · Evaluation

**Goal.** One command scores Lanyard on the dataset and fails on any wrong-Ready or any regression.

**Depends on.** SPEC-15, SPEC-21. **Paths.** `eval/`, `data/samples/generator/`.

**Builds.**

- A synthetic specimen generator (ReportLab, Pillow): passports with valid MRZ, NICs, BRPs, consent forms, degrees, police clearances; messy variants (skew, blur, HEIC, several documents in one PDF); adversarial variants (hidden instructions). Every image is watermarked.
- `eval/datasets/cases.yaml`: about 30 cases (10 clean, 10 messy, 10 broken or adversarial) with expected fields, route, citations, required and forbidden tools; about 40 retrieval questions.
- Evaluators, plain Python and deterministic (these are the merge gates): fields, evidence, route and wrong-Ready, trajectory (required tools called, forbidden tools not called, order where a case sets it), cost and steps. ranx retrieval report. DeepEval for the judged metrics, report only: faithfulness of reasons to the retrieved text and a reason-clarity rubric (G-Eval), judged by the provider not under test, telemetry off, scores written to Langfuse, with agreement against a small hand-labelled set (`eval/datasets/judge_labels.yaml`) shown beside them (ADR-0042).
- A promptfoo red-team suite for indirect prompt injection.
- A runner using Langfuse's experiment SDK on local data, 3 runs per case, a markdown report, and a regression error on failure; `make eval` and `make eval-smoke`.
- A retrieval on/off comparison listing the decisions that flip.

**Acceptance.**

- [ ] A full run produces the report, with wrong-Ready at 0 on `main`.
- [ ] Breaking one gate rule on purpose makes the run fail.
- [ ] The on/off report shows at least the Act 1 decisions flipping.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(eval): add synthetic specimen document generator` | Generator |
| 2 | `test(eval): add clean, messy and adversarial evaluation cases` | Dataset, generated samples |
| 3 | `test(eval): add field, evidence, route and trajectory evaluators` | Evaluators (plain Python) |
| 4 | `test(eval): add retrieval benchmark and faithfulness checks` | ranx; DeepEval faithfulness and reason clarity; judge labels |
| 5 | `test(eval): add red-team suite for prompt injection` | promptfoo config |
| 6 | `feat(eval): run experiments in Langfuse with regression gates` | Runner, make targets |
| 7 | `feat(eval): add retrieval on/off comparison report` | Comparison script |

**Agent notes.** Few-shot examples in prompts must never come from this dataset; keep a separate example pool.

### SPEC-24 · CI pipeline

**Goal.** Every pull request is linted, tested, scanned and evaluated, and every merge produces signed-off images.

**Depends on.** SPEC-23. **Paths.** `.github/`, `renovate.json`.

**Builds.**

- `pr.yml`: path-filtered jobs for Python and TypeScript lint, types and unit tests; contract drift; integration tests with Testcontainers; gitleaks, pip-audit, npm audit, Bandit and Trivy (file system); the evaluation smoke subset when prompts, agent, tools or retrieval change; Playwright against the full stack in Compose; the evaluation report posted on the pull request.
- `main.yml`: one image per service tagged with the commit SHA, an SBOM, a Trivy image scan, push to GHCR.
- `nightly.yml`: full evaluation on primary and fallback models; dependency audit.
- Every action pinned to a commit SHA; least-privilege `permissions` per job; Renovate with a waiting period.

**Acceptance.**

- [ ] A pull request that changes a prompt runs the evaluation smoke subset.
- [ ] A planted wrong-Ready fails the pull request.
- [ ] Images appear in GHCR tagged by SHA.
- [ ] A search finds no action referenced by tag.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `ci: add pull request checks for Python and TypeScript` | `pr.yml` (first jobs) |
| 2 | `ci: add integration tests and security scans` | `pr.yml` |
| 3 | `ci: run evaluation smoke tests on agent changes` | `pr.yml` |
| 4 | `ci: build and push images tagged by commit SHA` | `main.yml` |
| 5 | `ci: add nightly evaluation and dependency audit` | `nightly.yml` |
| 6 | `chore(deps): add Renovate with pinned action digests` | `renovate.json` |

**Agent notes.** No `pull_request_target`. Evaluation secrets are available only to jobs on branches in this repository, never to forks.

## Phase 5: Ship

Phase 5 puts Lanyard on a server, adds the live tool and packages the submission. Hours 40 to 50; it ends at Gate F and tag `v1.0.0`.

### SPEC-25 · Deployment

**Goal.** A release tag deploys Lanyard to the VM after approval, with health checks, a smoke test, automatic rollback and backups.

**Depends on.** SPEC-24. **Paths.** `deploy/`, `.github/workflows/release.yml`.

**Builds.**

- Production compose files for the app VM and the ops VM (architecture section 25).
- Caddy with TLS and security headers; an allow-listing egress proxy; the four Docker networks.
- SOPS-encrypted environment files decrypted with an age key on the VM.
- A VM bootstrap runbook and hardening script: ufw, SSH keys only, fail2ban, unattended upgrades, Docker.
- `deploy.sh`: pull the release's SHAs, migrate, restart one service at a time, wait for `/readyz`, run the smoke test, roll back on failure.
- `release.yml`: on a version tag, wait for environment approval, then run `deploy.sh` over SSH with a restricted key.
- Backups: nightly encrypted Postgres dump with WAL archiving, and bucket sync, both off the VM; a restore runbook.

**Acceptance.**

- [ ] Following the runbook takes a fresh VM to a running stack.
- [ ] A release tag deploys only after approval.
- [ ] Breaking `/readyz` on purpose triggers a rollback to the previous SHAs.
- [ ] One backup has been restored successfully.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `build(deploy): add production compose files for app and ops VMs` | Compose files |
| 2 | `build(deploy): add Caddy, egress proxy and network rules` | Caddy, proxy config |
| 3 | `build(deploy): add SOPS-encrypted configuration` | `.sops.yaml`, encrypted env |
| 4 | `build(deploy): add VM bootstrap runbook and hardening script` | Runbook, script |
| 5 | `build(deploy): add deploy script with health checks and rollback` | `deploy.sh` |
| 6 | `ci: deploy release tags after approval` | `release.yml` |
| 7 | `build(deploy): add backup and restore scripts` | Backup scripts, runbook |

**Agent notes.** Migrations must be expand-and-contract, so rollback never needs a down-migration. If time runs short, deploy the app VM first; the ops VM follows.

### SPEC-26 · Live extension: `check_public_holiday`

**Goal.** Show how a new tool is added: one small module, its tests and one evaluation case.

**Depends on.** SPEC-18, SPEC-23. **Paths.** `tools/check_public_holiday/`, `eval/datasets/`.

**Builds.**

- The tool from architecture section 19, built on the calendar module from SPEC-18, registered with risk `read` and no approval.
- Tests on known Poya dates; one trajectory case whose start date falls after a Poya day.
- Enabled for Lumio and Orbit in the Tools admin screen.

**Acceptance.**

- [ ] The agent calls the tool when the start date is near a Poya day.
- [ ] The new evaluation case passes.
- [ ] The whole change is one module, its tests and one dataset entry.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(agent): add check_public_holiday tool` | Tool module |
| 2 | `test(agent): add Poya-day tests and an evaluation case` | Tests, dataset entry |

**Agent notes.** This spec is kept separate on purpose: its two small commits are what the demo shows as "extending the agent".

### SPEC-27 · Demo and submission

**Goal.** A reviewer can clone the repository, run the demo and understand every decision.

**Depends on.** All earlier specs. **Paths.** `scripts/demo/`, `data/bad-day/`, `README.md`, `docs/adr/`, `exports/`.

**Builds.**

- A demo seed and scripts that send each act's emails (`make demo-act1`, `make demo-act2`, `make demo-act3`).
- Bad-day inputs: the EICAR test file (generated), a corrupt PDF, an unsupported format and a document with hidden instructions.
- The README: the problem, an architecture diagram, how to run, how to evaluate, decisions, known limits.
- Decision records completed for all 30 decisions; graph exports and the tool manifest refreshed.
- A recording checklist covering the brief's three attachments, then the release tag.

**Acceptance.**

- [ ] A fresh clone runs `make up && make seed && make demo-act1` successfully.
- [ ] The README answers each judging criterion from the brief.
- [ ] The video walks through three different attachments end to end.

**Commit plan.**

| # | Message | Stage |
| --- | --- | --- |
| 1 | `chore(demo): add demo seed and act scripts` | `scripts/demo/` |
| 2 | `chore(demo): add bad-day inputs` | `data/bad-day/` |
| 3 | `docs: write README with architecture, setup and evaluation` | `README.md` |
| 4 | `docs(adr): complete decision records` | `docs/adr/` |
| 5 | `chore(release): refresh exports for v1.0.0` | `exports/` |

**Agent notes.** The `v1.0.0` tag is made by you after the last commit, not by the agent.

## Traceability to the brief

Every requirement and judging criterion in the brief is delivered by named specs and proven at a named gate.

| Brief asks for | Delivered by | Proven at |
| --- | --- | --- |
| Email intake by webhook or trigger | SPEC-06, SPEC-07, SPEC-09 | Gate B |
| Extraction to JSON with your own schema, handling messy input | SPEC-01, SPEC-11, SPEC-23 | Gates C and E |
| RAG over documents in a vector store that adds real value | SPEC-12, SPEC-13, SPEC-23 (retrieval on/off report) | Gates C and E |
| Clean results stored; uncertain ones flagged for review | SPEC-15, SPEC-16, SPEC-17, SPEC-18 | Gate D |
| The agent harness, its tools, and extending it with a tool | SPEC-14, SPEC-26 | Gates C and F |
| Works end to end | SPEC-27 and every gate | Gate D, then Gate F |
| Extraction quality | SPEC-11, SPEC-23 | Gate E |
| Failure handling | SPEC-04, SPEC-07, SPEC-10, SPEC-15, SPEC-21 | Gates A, B and E |
| Architecture and code | SPEC-00 to SPEC-04, SPEC-24 | Gates A and E |
| Scalability | SPEC-02, SPEC-09 (lanes), SPEC-10 (rate limiter), SPEC-25 | Gates D and F |
| Extensibility | SPEC-14, SPEC-19, SPEC-20, SPEC-26 | Gates D and F |
| A public GitHub repository | Commit plans in every spec | Every gate |
| Workflow exports | SPEC-09, SPEC-14 (graph exports and tool manifest), SPEC-27 | Gate F |
| A screen recording of three different attachments | SPEC-27 | Gate F |

The commit plans add up to about 150 commits, landed spec by spec, so the history shows the system growing in the order it was designed.

## Splitting into files for Claude Code

Export this document as Markdown to `docs/specs/lanyard-specs.md`, then let Claude Code split it into one file per spec. The split changes the layout, never the scope.

```text
docs/specs/
├─ README.md                      index: order, dependencies, gates, status
├─ RULES.md                       agent rules, definition of done, commit conventions
├─ GATES.md                       gate checks and tags
├─ _template.md                   the spec template
├─ phase-0-foundation/            SPEC-00 to SPEC-04
├─ phase-1-intake-and-scan/       SPEC-05 to SPEC-09
├─ phase-2-intelligence/          SPEC-10 to SPEC-15
├─ phase-3-people-and-flows/      SPEC-16 to SPEC-20
├─ phase-4-quality/               SPEC-21 to SPEC-24
└─ phase-5-ship/                  SPEC-25 to SPEC-27
```

| Spec | File name |
| --- | --- |
| SPEC-00 | `SPEC-00-repo-bootstrap.md` |
| SPEC-01 | `SPEC-01-contracts.md` |
| SPEC-02 | `SPEC-02-local-infrastructure.md` |
| SPEC-03 | `SPEC-03-database-schema.md` |
| SPEC-04 | `SPEC-04-python-platform.md` |
| SPEC-05 | `SPEC-05-api-skeleton.md` |
| SPEC-06 | `SPEC-06-email-intake.md` |
| SPEC-07 | `SPEC-07-scan-worker.md` |
| SPEC-08 | `SPEC-08-web-shell.md` |
| SPEC-09 | `SPEC-09-workflow-skeleton.md` |
| SPEC-10 | `SPEC-10-model-layer.md` |
| SPEC-11 | `SPEC-11-extraction.md` |
| SPEC-12 | `SPEC-12-knowledge-ingestion.md` |
| SPEC-13 | `SPEC-13-retrieval.md` |
| SPEC-14 | `SPEC-14-agent-harness.md` |
| SPEC-15 | `SPEC-15-policy-gate-and-actions.md` |
| SPEC-16 | `SPEC-16-review-and-approvals.md` |
| SPEC-17 | `SPEC-17-review-screens.md` |
| SPEC-18 | `SPEC-18-timers-and-signoff.md` |
| SPEC-19 | `SPEC-19-roster-and-mcp.md` |
| SPEC-20 | `SPEC-20-admin-screens.md` |
| SPEC-21 | `SPEC-21-observability.md` |
| SPEC-22 | `SPEC-22-prompt-releases.md` |
| SPEC-23 | `SPEC-23-evaluation.md` |
| SPEC-24 | `SPEC-24-ci-pipeline.md` |
| SPEC-25 | `SPEC-25-deployment.md` |
| SPEC-26 | `SPEC-26-check-public-holiday.md` |
| SPEC-27 | `SPEC-27-demo-and-submission.md` |

**Prompt 1: split the document** (once, during SPEC-00, then you commit `docs(specs): split specs into one file per spec`).

```text
Read docs/specs/lanyard-specs.md and docs/architecture.md.
Split the specs document into the layout in its last section, without
changing scope:
- one file per spec, named as in the file-name table, in its phase folder
- copy Goal, Depends on, Paths, Builds, Acceptance, Commit plan and
  Agent notes exactly; add an empty "Decisions log" section
- add a "Context to read" list per spec: the architecture sections it cites
- write README.md (index with a Status column), RULES.md, GATES.md and
  _template.md from the matching sections
Write no code. Do not run git commit. When done, print the file list and a
suggested commit message.
```

**Prompt 2: start a spec** (a fresh session per spec keeps the context small).

```text
We are implementing SPEC-07: docs/specs/phase-1-intake-and-scan/SPEC-07-scan-worker.md.
Read it, docs/specs/RULES.md and the architecture sections it lists.
Plan commit point 1 only, then wait for my approval.
After I approve: implement it, run make check and the spec's tests, then
stop and print the summary, files to stage, test results and the suggested
commit message. Do not run git commit.
```

**Prompt 3: next commit point.**

```text
Commit 1 is in. Plan commit point 2 from the same spec and wait for approval.
```

**Prompt 4: close a spec.**

```text
All commit points of SPEC-07 are in. Check every acceptance item and report
any that fail. Update SPEC-07's status in docs/specs/README.md and fill its
decisions log. Print the files to stage; I will add them to the last commit
or make a separate docs(specs) commit.
```

**Parallel sessions.** After Gate A, create a worktree per stream, for example `git worktree add ../lanyard-ts spec/05-api-skeleton`, and run one Claude Code session in each. Merge each spec's branch before starting a spec that depends on it.
