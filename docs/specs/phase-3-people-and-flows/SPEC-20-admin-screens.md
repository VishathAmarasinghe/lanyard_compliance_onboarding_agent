# SPEC-20 · Admin screens

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 3 · People and flows | In progress | Simple · Must (scope A1, A2, A4, A7, A8) |

## Goal

An admin and the compliance lead can change clients, rules, knowledge, tools and MCP connections without code.

## Depends on

SPEC-12, SPEC-17, SPEC-19.

## Paths

`apps/api/src/admin/`, `apps/web/app/admin/`.

## Context to read

- `docs/architecture.md` §18 (Frontend and API: admin screens and endpoints)
- `docs/architecture.md` §19 (Extensibility: add a client, change a rule, add an MCP connection)
- `docs/architecture.md` §20 (Security architecture: audit, ASI06 malicious policy upload)
- `docs/architecture.md` §21 (Failure handling: kill switch)
- `docs/product/build-scope.md` — A1 to A8

## Builds

- Admin API endpoints from architecture section 18, each writing to `audit_log`.
- Web pages: clients (automation switch, thresholds, timers, approval rules), rules per contract type, knowledge (upload, versions, activation, ingestion status, test search), tools (enablement per client), MCP connections, users.

## Acceptance

- [x] Turning a client's automation off sends its next case to Needs review.
- [ ] Uploading a policy runs scan and ingestion, and the new version becomes active.
- [x] The test search shows ranked chunks with scores.
- [x] Every admin change appears in `audit_log`.

## Agent notes

Keep these screens plain; they are "Build simply" scope. Spend the time on the review screen instead.

## Review additions

**R20-1 · Settings and rules are validated and versioned** (scope A4, Arch §19). `PUT /admin/clients/{id}/settings` and `PUT /admin/clients/{id}/rules` validate against the contracts and return a problem response naming the field and rule on failure. Each save is a new version with an effective date; running cases keep the rule set version they started under.

- [x] A rules change made while a case is in Waiting on candidate does not change that case's rule set version.

**R20-2 · Users and client assignments** (REVIEW G03, scope P1). The users screen sets role and, for coordinators, the assigned clients (`user_client_assignments`).

- [x] Removing Dilini's Orbit assignment removes Orbit cases from her inbox on the next request.

**R20-3 · Policy uploads take the scan path** (REVIEW C12, Arch §20 ASI06). Knowledge upload is `POST /intake/upload` with `purpose=policy` and a client or `shared` (compliance lead only); the scan worker sends it to ingestion. The knowledge screen shows scan and ingestion status per version, and only active versions are searched.

**R20-4 · Test search transport** (SPEC-13 R13-4). `POST /admin/knowledge/search` uses a RabbitMQ request/reply queue served by the ingestion worker, with a 10-second timeout; add an ADR for it.

**R20-5 · Reopen a closed case** (REVIEW G35, Arch §8, §18). `POST /cases/{id}/reopen` (admin) returns a Closed case to Checking, unless retention has already deleted its documents, in which case the response says so.

- [x] Reopening a closed Lumio case starts a new Checking pass and writes an audit entry.

**R20-6 · MCP descriptions reviewed before use** (Arch §19). The MCP screen shows each discovered tool's full description for review before it can be allow-listed; a changed hash shows the old and new text side by side.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Who writes admin changes? | The API, directly, with narrow grants: append-only version tables and column-level updates, each change validated against the contracts and audited in the same transaction (ADR-0039) | Agent |
| 2026-11-27 | Knowledge upload endpoint | No `POST /admin/knowledge`: uploads use `POST /intake/upload` with `purpose=policy` and a scope (R20-3); `shared` is for the compliance lead only. The list shows files still scanning or refused next to ingested versions | Agent |
| 2026-11-27 | Test search and activation transport | `rpc.knowledge` request and reply served by the ingestion worker, 10 s timeout (ADR-0040) | Agent |
| 2026-11-27 | Reopen | `POST /cases/{id}/reopen` (admin) lives with the admin routes; a case whose documents retention deleted answers 409 saying so | Agent |
| 2026-11-28 | Settings editor | A form for thresholds, timers and approval rules, and a JSON tab for every setting; both save through `PUT /admin/clients/{id}/settings`, and the API's field problems are listed. Turning automation off asks for a note (kept in the audit log) | Agent |
| 2026-11-28 | Rules per contract type | A client layer is one versioned list; each requirement names its contract types (empty means all). The screen filters by contract type and shows the inherited country and agency layers read-only | Agent |
| 2026-11-28 | MCP review before allow-listing | Each tool's full description is shown; an admin ticks 'I have read the full description' (bound to that description's hash) before the tool can be allowed; a changed hash shows the approved and the new text side by side | Agent |
| 2026-11-28 | Policy upload box | The path is built and each part is tested (`purpose=policy` upload, scan, SPEC-12 ingestion, activation over `rpc.knowledge`), and the live test search answered with ranked, scored chunks; a full upload on the stack embeds and writes chunk headers with real models and replaces the demo index version, so it is left for the person to run (Gate D) | Agent |
| 2026-11-28 | SPEC-23 found the per-client tool switch (`tool_enablement`) was saved but never read: `AgentChecker.check` did not pass `tool_overrides` to the harness, so switching a tool off did nothing (RC3 in `docs/specs/phase-4-quality/SPEC-23-root-causes.md`) | `tool_switches()` in `services/workflow/.../checking.py` reads the client's switches in the pass's own transaction and passes them on; integration test `test_an_admin_switch_reaches_the_agent_on_the_next_pass`; verified live (retrieval off: `search_policy` not called, Act 1 Lumio flips Ready to Needs review) | Agent (SPEC-23, approved) |
| 2026-11-29 | Adding a client (user request after the build) | `POST /admin/clients` (admin) starts a client from an existing one: its settings, email templates, newest client rule set and tool switches are copied under the new id, name and country. Contacts, the sheet, Slack and MCP tools are never copied; hand-off and sign-off go to the new HR contact by email, and automation starts off until an admin turns it on. The id is derived from the name on screen (`clientIdFrom()`). Audited as `client.created` | Agent (user asked) |
| 2026-11-29 | Removing a client | `DELETE /admin/clients/{id}` (admin) calls the SECURITY DEFINER function `app.delete_client` (migration 0012, owner role `lanyard_client_admin`). It deletes only configuration and refuses (SQLSTATE 23503, API 409 naming what exists) a client with placements, cases, roster batches or audit samples: compliance records are kept, and the screen says to switch automation off instead | Agent (user asked) |
| 2026-11-29 | Settings were hard to understand | The settings editor moved into a wide side sheet grouped as Automation, Quality, Timers, Client sign-off, Candidate emails and records, and Approval rules; every label has an info icon (`InfoHint`) whose text (`lib/admin.ts`: `NUMERIC_SETTINGS[].help`, `SETTING_HELP`) describes what the workflow code actually does with the value | Agent (user asked) |
| 2026-11-29 | Policy documents could not be opened | Knowledge has an Open button per ready version: a side sheet with the original file (PDF in an iframe, Markdown rendered by a safe block renderer with no raw HTML, DOCX as a download) from a short-lived signed link when the registry has a `clean_key`, and the indexed chunks with section, clause and page. `GET /admin/knowledge/{id}/content` (lead and admin) gets the chunks over `rpc.knowledge` operation `content` (API sender only), which scrolls Qdrant by `document_id` | Agent (user asked) |
| 2026-11-29 | Tool descriptions overflowed into other columns | The tools table uses a fixed layout; a description wraps, is clamped to two lines, and has Show more | Agent (user asked) |
| 2026-12-13 | Production dry run: after a policy version was deleted, its upload came back on the knowledge screen as "Ingesting" (or "Scanning" when its verdict had been rolled back), the delete button answered 409, and it would have stayed 30 days. Migration 0015 deleted the registry row but left `uploads` and `upload_files`, and the list shows any policy file with no registry row as still in progress | Migration 0024 replaces `app.delete_knowledge_document`: after the registry row, it deletes the version's `upload_files` row once no other version uses that file (policy uploads only), and the `uploads` row once it has no files left. `lanyard_knowledge_admin` gets `SELECT, DELETE` on both. The `knowledge.deleted` audit entry stays the record; the clean copy is still queued for the retention run; the quarantine copy is not touched (no knowledge identity may delete there). The two leftovers in production were removed by hand on the user's request | Agent (user asked) |
| 2026-11-29 | Deleting a policy version (user request: "there is no way to delete files in knowledge") | The user chose "refuse if used". `DELETE /admin/knowledge/{id}` (lead and admin) deletes a version only when it is switched off, finished (ready or failed), and no agent run relied on it (`agent_runs.versions.policy_versions` names its title and version). A used version answers 409 and stays, so every decision remains replayable (architecture section 14); switch it off instead. Migration 0015: `app.delete_knowledge_document(id, actor)`, SECURITY DEFINER, owned by NOLOGIN `lanyard_knowledge_admin`, callable by the ingestion worker only. It checks the rules, deletes the registry row, queues the original's clean key in `knowledge_file_purges` and writes the `knowledge.deleted` audit entry in the same transaction (an RPC timeout cannot leave a delete unaudited, which happened in the first manual test). The worker's `rpc.knowledge` `delete` takes the scope's build lock and deletes the version's chunks from every collection version of the scope. The original file is deleted by the next retention run (`retention/policy_files.py`), because only the retention S3 identity may delete in the clean bucket; the ingestion identity stays read-only there. Uploads still scanning or refused by the scan are not versions: deleting one answers 409 explaining that the refusal record leaves the list after 30 days | Agent (user chose the rule) |
