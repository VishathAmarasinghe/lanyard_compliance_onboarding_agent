# SPEC-20 · Admin screens

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | In progress | Simple · Must (scope A1, A2, A4, A7, A8) | `spec/20-admin-screens` |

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

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): add admin endpoints for clients, rules and users` | API routes |
| 2 | `feat(api): add knowledge upload, activation and test search` | API routes |
| 3 | `feat(api): add tool and MCP connection management` | API routes |
| 4 | `feat(web): add admin screens for clients, rules and users` | Pages |
| 5 | `feat(web): add knowledge, tool and MCP admin screens` | Pages |

## Agent notes

Keep these screens plain; they are "Build simply" scope. Spend the time on the review screen instead.

## Review additions

**R20-1 · Settings and rules are validated and versioned** (scope A4, Arch §19). `PUT /admin/clients/{id}/settings` and `PUT /admin/clients/{id}/rules` validate against the contracts and return a problem response naming the field and rule on failure. Each save is a new version with an effective date; running cases keep the rule set version they started under. Lands in commit 1.

- [x] A rules change made while a case is in Waiting on candidate does not change that case's rule set version.

**R20-2 · Users and client assignments** (REVIEW G03, scope P1). The users screen sets role and, for coordinators, the assigned clients (`user_client_assignments`). Lands in commits 1 and 4.

- [x] Removing Dilini's Orbit assignment removes Orbit cases from her inbox on the next request.

**R20-3 · Policy uploads take the scan path** (REVIEW C12, Arch §20 ASI06). Knowledge upload is `POST /intake/upload` with `purpose=policy` and a client or `shared` (compliance lead only); the scan worker sends it to ingestion. The knowledge screen shows scan and ingestion status per version, and only active versions are searched. Lands in commit 2.

**R20-4 · Test search transport** (SPEC-13 R13-4). `POST /admin/knowledge/search` uses a RabbitMQ request/reply queue served by the ingestion worker, with a 10-second timeout; add an ADR for it. Lands in commit 2.

**R20-5 · Reopen a closed case** (REVIEW G35, Arch §8, §18). `POST /cases/{id}/reopen` (admin) returns a Closed case to Checking, unless retention has already deleted its documents, in which case the response says so. Lands in commit 1.

- [x] Reopening a closed Lumio case starts a new Checking pass and writes an audit entry.

**R20-6 · MCP descriptions reviewed before use** (Arch §19). The MCP screen shows each discovered tool's full description for review before it can be allow-listed; a changed hash shows the old and new text side by side. Lands in commit 5.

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
