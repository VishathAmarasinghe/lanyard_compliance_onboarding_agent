# SPEC-03 · Database schema

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Not started | Full · Must (scope A4, A6, P1, P2) | `spec/03-database-schema` |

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

- [ ] `make migrate` builds the schema from empty.
- [ ] A query without a tenant set returns no rows (row-level security test).
- [ ] Running `make seed` twice leaves one copy of everything.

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

- [ ] Every table above exists after `make migrate`, with `tenant_id` and row-level security where it holds tenant data.

**R03-2 · Coordinators see only their clients** (REVIEW G03, scope P1, P2). The API read views join `user_client_assignments`, and a session variable `app.user_id` (set with `SET LOCAL` next to `app.tenant_id`) limits `api_case_list`, `api_case_detail` and `api_approvals` to the user's clients. Admins and the compliance lead see every client. Lands in commit 5.

- [ ] A view query as a coordinator assigned only to Lumio returns no Northbank or Orbit rows.

**R03-3 · Database roles per service** (Arch §7). Create one Postgres role per service (`lanyard_api`, `lanyard_workflow`, `lanyard_ingestion`) with grants that match §7: the API reads views and writes only users, sessions, uploads, inbound emails and its outbox rows. Lands in commit 5.

- [ ] The API role cannot `UPDATE cases` (test).

**R03-4 · A client is a folder of files** (REVIEW G16, scope A1, A4). The seed reads `config/clients/<client_id>/`:

```text
config/clients/lumio/
├─ settings.yaml        ClientSettings (SPEC-01)
├─ rules.yaml           rule sets and requirements per contract type
└─ templates/           candidate email templates (request, reminder, welcome)
```

Policy documents live in `data/policies/<client_id>/` (Arch §26) and are ingested by SPEC-12; `settings.yaml` lists them. Country and agency layers live in `config/shared/rules.yaml` and `data/policies/shared/`. Each file is validated against the contracts before anything is written; an invalid file stops the seed with the file, field and rule named. The seed upserts by natural key, so re-running it is safe and a fourth client is a new folder plus `make seed` (SPEC-27, Could). Lands in commit 6.

- [ ] A settings file with an unknown destination fails `make seed` with a message naming the file and field, and writes nothing.

**R03-5 · Seed content for the acts** (REVIEW G02, G20, scope A6). Commit 6 seeds:

- Users: Dilini (coordinator, Colombo, assigned to Lumio and Orbit), a second coordinator (London, assigned to Northbank), a compliance lead and an admin. Three account roles: `coordinator`, `compliance_lead`, `admin` (REVIEW C09).
- Client settings from the PRD table: Lumio (auto-approval allowed, sheet + Slack, retention 1 year, friendly), Orbit (auto-approval allowed with items pending until day 14, MCP ticket, retention 90 days, formal), Northbank (never automatic, coordinator then client HR sign-off, secure email to HR, deleted 30 days after start, formal, Northbank branding).
- Rule sets: country layer (UK right-to-work check; valid Sri Lankan identity document), agency standard (photo ID, signed contract, bank details, emergency contact), client additions (Orbit: police clearance within 6 months, client NDA; Northbank: right-to-work check, background-check consent, degree verification). A higher layer can add requirements, never remove them.
- Candidates and placements: Kasun Perera at Lumio (start in two weeks), Priya Nair at Northbank (start next Monday), and one Orbit returning contractor with a completed past placement at another client. Start dates are computed relative to the seed date, so the demo never goes stale.
- A separate scenario, `make seed SCENARIO=twist`, adds Kasun's Northbank placement for the same-documents, different-client run. It is kept out of the base seed because two active placements for one sender are, correctly, an ambiguous match (SPEC-09 R09-1); the twist run names its placement explicitly (SPEC-27).
- Identity numbers encrypted with the key from `.env`, plus the keyed hash for matching (Arch §16).
- Candidate and client-contact email addresses come from `.env` (`DEMO_KASUN_EMAIL`, `DEMO_PRIYA_EMAIL`, `DEMO_ORBIT_CONTACT_EMAIL` and the rest), with `@example.test` defaults. For the real-inbox recording, set them to the test Gmail accounts you send from, so sender matching (SPEC-09) finds the placement.

- [ ] After `make seed`, the demo placements (Kasun at Lumio, Priya at Northbank, the Orbit returning contractor's past placement) exist with start dates relative to today; `SCENARIO=twist` adds Kasun at Northbank.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
