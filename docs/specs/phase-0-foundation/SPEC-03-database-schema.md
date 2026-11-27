# SPEC-03 · Database schema

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Done | Full · Must (scope A4, A6, P1, P2) | `spec/03-database-schema` |

## Goal

Every table, policy and view from architecture section 16, created by migrations, with demo seed data.

## Depends on

SPEC-02.

## Paths

`packages/db/` (Alembic and seed).

## Context to read

- `docs/architecture.md` §7 (Services and boundaries: database rules)
- `docs/architecture.md` §8 (Case workflow: the seven states)
- `docs/architecture.md` §15 (Human-in-the-loop: the approval table per client)
- `docs/architecture.md` §16 (Data architecture: every table, isolation and personal data)
- `docs/product/prd.md` — "Clients and their rules", "Users and personas", "Key scenarios"
- `docs/product/build-scope.md` — A1, A4, A5, A6, P1, P2

## Builds

- Alembic migrations for all tables in section 16, grouped as in the commit plan.
- Row-level security on `tenant_id`; read views for the API (`api_case_list`, `api_case_detail`, `api_approvals` and the rest).
- An idempotent seed: TalentBridge, Lumio, Orbit and Northbank with settings, rule sets and requirements; a coordinator (Dilini), a compliance lead and an admin with passwords from `.env`.

## Acceptance

- [x] `make migrate` builds the schema from empty.
- [x] A query without a tenant set returns no rows (row-level security test).
- [x] Running `make seed` twice leaves one copy of everything.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(db): add Alembic with tenant, client and user tables` | Alembic setup, first migration |
| 2 | `feat(db): add case, document, extraction and decision tables` | Migration |
| 3 | `feat(db): add outbox, inbox, scheduler and audit tables` | Migration |
| 4 | `feat(db): add knowledge, tool, MCP and prompt release tables` | Migration |
| 5 | `feat(db): enable row-level security and API read views` | Migration |
| 6 | `feat(db): add seed data for TalentBridge and three clients` | Seed script, rule set data |

## Agent notes

LangGraph creates its own checkpoint tables through the checkpointer's setup call; do not hand-write them.

## Review additions

**R03-1 · Tables the architecture implies but does not list** (REVIEW G01, G02, G03, G25, C11, C13).

| Table | Holds | Lands in |
| --- | --- | --- |
| `user_client_assignments` | Which clients each coordinator may see (`user_id`, `client_id`) | Commit 1 |
| `placements` | One candidate at one client for one role and start date: `candidate_id`, `client_id`, `role`, `contract_type`, `country`, `start_date`, `end_date`, `status` (`active`, `ready`, `started`, `completed`, `withdrawn`), `record` (the final `CaseRecord` JSON written by `save_record`, SPEC-15). `cases.placement_id` references it | Commit 2 |
| `inbound_emails` | The `InboundEmail` contract: message and thread headers, sender, subject, body text, SPF/DKIM, links found, forwarded sender. Unique on (`tenant_id`, `message_id`) | Commit 2 |
| `uploads`, `upload_files` | One upload per email or manual upload; one row per file with `sha256`, `source`, `purpose`, `parent_file_id`, quarantine key, intake rejection reason | Commit 2 |
| `agent_runs` | One row per agent run: `case_id`, `run_id`, model calls, tool calls, tokens in and out, cost, duration, degraded, budget hit, versions used (model snapshots, prompts, index, rule set, settings) | Commit 2 |
| `rtw_checks` | Coordinator-recorded UK right-to-work checks: method, result, reference, checked by, checked at | Commit 2 |
| `field_corrections` | Coordinator corrections: extraction, field path, old value, new value, reason, user | Commit 2 |
| `approvals` | Outbound actions waiting for a person (the `api_approvals` view reads it): `case_id`, action type, payload (the drafted email), status (`pending`, `approved`, `edited`, `rejected`, `sent`), idempotency key, approver, `batch_approval_id` | Commit 3 |
| `signoff_tokens` | Client sign-off links: token hash only, `case_id`, expiry, `used_at` (SPEC-18) | Commit 3 |
| `batch_rows` | One row per roster row: `batch_id`, row number, status (`case_created`, `merged_duplicate`, `flagged`, `invalid`), errors, `case_id` (SPEC-19) | Commit 2 |
| `mailbox_cursors` | The last Gmail `historyId` processed per mailbox, and the watch expiry (SPEC-06 R06-9); written by the API | Commit 3 |
| `outbox.producer` column | One outbox table for both the API and the workflow (`api`, `workflow`) so one relay drains both | Commit 3 |

`cases` also gets `security_flag` (bool) and `rule_set_version` (the version the case started under, Arch §19).

- [x] Every table above exists after `make migrate`, with `tenant_id` and row-level security where it holds tenant data.

**R03-2 · Coordinators see only their clients** (REVIEW G03, scope P1, P2). The API read views join `user_client_assignments`, and a session variable `app.user_id` (set with `SET LOCAL` next to `app.tenant_id`) limits `api_case_list`, `api_case_detail` and `api_approvals` to the user's clients. Admins and the compliance lead see every client. Lands in commit 5.

- [x] A view query as a coordinator assigned only to Lumio returns no Northbank or Orbit rows.

**R03-3 · Database roles per service** (Arch §7). Create one Postgres role per service (`lanyard_api`, `lanyard_workflow`, `lanyard_ingestion`) with grants that match §7: the API reads views and writes only users, sessions, uploads, inbound emails and its outbox rows. Lands in commit 5.

- [x] The API role cannot `UPDATE cases` (test).

**R03-4 · A client is a folder of files** (REVIEW G16, scope A1, A4). The seed reads `config/clients/<client_id>/`:

```text
config/clients/lumio/
├─ settings.yaml        ClientSettings (SPEC-01)
├─ rules.yaml           rule sets and requirements per contract type
└─ templates/           candidate email templates (request, reminder, welcome)
```

Policy documents live in `data/policies/<client_id>/` (Arch §26) and are ingested by SPEC-12; `settings.yaml` lists them. Country and agency layers live in `config/shared/rules.yaml` and `data/policies/shared/`. Each file is validated against the contracts before anything is written; an invalid file stops the seed with the file, field and rule named. The seed upserts by natural key, so re-running it is safe and a fourth client is a new folder plus `make seed` (SPEC-27, Could). Lands in commit 6.

- [x] A settings file with an unknown destination fails `make seed` with a message naming the file and field, and writes nothing.

**R03-5 · Seed content for the acts** (REVIEW G02, G20, scope A6). Commit 6 seeds:

- Users: Dilini (coordinator, Colombo, assigned to Lumio and Orbit), a second coordinator (London, assigned to Northbank), a compliance lead and an admin. Three account roles: `coordinator`, `compliance_lead`, `admin` (REVIEW C09).
- Client settings from the PRD table: Lumio (auto-approval allowed, sheet + Slack, retention 1 year, friendly), Orbit (auto-approval allowed with items pending until day 14, MCP ticket, retention 90 days, formal), Northbank (never automatic, coordinator then client HR sign-off, secure email to HR, deleted 30 days after start, formal, Northbank branding).
- Rule sets: country layer (UK right-to-work check; valid Sri Lankan identity document), agency standard (photo ID, signed contract, bank details, emergency contact), client additions (Orbit: police clearance within 6 months, client NDA; Northbank: right-to-work check, background-check consent, degree verification). A higher layer can add requirements, never remove them.
- Candidates and placements: Kasun Perera at Lumio (start in two weeks), Priya Nair at Northbank (start next Monday), and one Orbit returning contractor with a completed past placement at another client. Start dates are computed relative to the seed date, so the demo never goes stale.
- A separate scenario, `make seed SCENARIO=twist`, adds Kasun's Northbank placement for the same-documents, different-client run. It is kept out of the base seed because two active placements for one sender are, correctly, an ambiguous match (SPEC-09 R09-1); the twist run names its placement explicitly (SPEC-27).
- Identity numbers encrypted with the key from `.env`, plus the keyed hash for matching (Arch §16).
- Candidate and client-contact email addresses come from `.env` (`DEMO_KASUN_EMAIL`, `DEMO_PRIYA_EMAIL`, `DEMO_ORBIT_CONTACT_EMAIL` and the rest), with `@example.test` defaults. For the real-inbox recording, set them to the test Gmail accounts you send from, so sender matching (SPEC-09) finds the placement.

- [x] After `make seed`, the demo placements (Kasun at Lumio, Priya at Northbank, the Orbit returning contractor's past placement) exist with start dates relative to today; `SCENARIO=twist` adds Kasun at Northbank.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | How do the views apply row-level security without giving the API access to the base tables? | The `api_*` views are owned by `lanyard_reader`, a role with no login and no `BYPASSRLS`. Its base-table reads go through the tenant policies, which read the caller's `app.tenant_id`. The API role is granted only the views, plus the tables it writes. Coordinator filtering is in `app.can_see_client()`, a `SECURITY DEFINER` function also owned by `lanyard_reader`. | Agent |
| 2026-11-27 | Who sees a triage case, which has no client yet? | Everyone in the tenant, so any coordinator can pick its placement (PRD B6). | Agent |
| 2026-11-27 | Can the migrations hold the service role passwords? | No. Migrations create the roles without passwords (fixed names `lanyard_api`, `lanyard_workflow`, `lanyard_ingestion`), and `make migrate` sets the passwords from `POSTGRES_*_PASSWORD`. It refuses to run if a `POSTGRES_*_USER` names a different role. | Agent |
| 2026-11-27 | How are enum-like columns constrained? | Text columns with CHECK constraints whose values are written out in each migration, never imported, so a released migration never changes. `test_db_schema.py` fails if any CHECK drifts from its contract enum. | Agent |
| 2026-11-27 | What are the keys of clients and cases? | Clients use the composite key `(tenant_id, id)` with the contract's client slug, and every reference uses both columns, so it can't cross tenants. A case's key is its reference (`TB-2026-0142`, the contract `CaseId`), allocated by `next_case_id()` per tenant and year. Other rows use UUIDv7 keys (Postgres 18). | Agent |
| 2026-11-27 | Tables the architecture and R03-1 do not list | `client_settings_versions` (every saved settings version; cases record the one they used), `email_templates` (the client templates, so workers need no config folder), `client_contacts` (client senders, for matching an email such as Orbit's roster to its client), `case_counters`, and `mcp_tool_grants` (per-client MCP tools with the description hash pinned, architecture §19). | Agent |
| 2026-11-27 | Natural keys for an idempotent seed | Candidates and placements carry the agency's own reference (`external_ref`, for example `PL-0001`), so a re-seed on another day updates the start dates instead of adding rows. Users are keyed on the lower-cased email. | Agent |
| 2026-11-27 | What happens when a seeded rule set changes? | The seed fails, naming the file, unless the version is bumped. A rule set version is immutable because running cases keep the version they started under (architecture §19). Changed client settings get a new settings version automatically. | Agent |
| 2026-11-27 | Grants the architecture doesn't spell out | The API may also insert into `audit_log` (logins are audited, §20) and write `mailbox_cursors` (R03-1). The ingestion worker inserts `knowledge_documents` rows. History in `case_events` and `audit_log` is append-only, enforced by a trigger. | Agent |
| 2026-11-27 | How does the outbox relay (SPEC-04) read every tenant's rows under row-level security? | Not decided here. SPEC-04 can set each configured tenant in turn, or add a relay role. | Agent |
| 2026-11-27 | Lumio's sheet backend values | `.env.example` says `SHEET_BACKEND=xlsx/google`, but the contract's `SheetBackend` is `xlsx/google_sheets`. Lumio's `settings.yaml` uses `google_sheets`; SPEC-15 should settle which one chooses the adapter. | Agent |
| 2026-11-27 | Paths outside `packages/db/` | `config/` (the client folders and shared rules R03-4 requires), root `pyproject.toml` and `uv.lock` (workspace member; `testcontainers` and `types-pyyaml` for development), `Makefile` (`migrate`, `seed`, `test-integration`) and `.env.example` (`POSTGRES_HOST`, identity keys, demo passwords and addresses). Make targets read `.env.example` and then `.env`, so a `.env` copied before this spec still works. | Agent |
| 2026-11-27 | Testcontainers on Docker Desktop | The Ryuk reaper is turned off in the test fixtures (it can't mount Docker Desktop's per-user socket and starts unreliably). The fixtures stop their own containers. | Agent |
