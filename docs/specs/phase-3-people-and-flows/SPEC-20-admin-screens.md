# SPEC-20 · Admin screens

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | Not started | Simple · Must (scope A1, A2, A4, A7, A8) | `spec/20-admin-screens` |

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

- [ ] Turning a client's automation off sends its next case to Needs review.
- [ ] Uploading a policy runs scan and ingestion, and the new version becomes active.
- [ ] The test search shows ranked chunks with scores.
- [ ] Every admin change appears in `audit_log`.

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

- [ ] A rules change made while a case is in Waiting on candidate does not change that case's rule set version.

**R20-2 · Users and client assignments** (REVIEW G03, scope P1). The users screen sets role and, for coordinators, the assigned clients (`user_client_assignments`). Lands in commits 1 and 4.

- [ ] Removing Dilini's Orbit assignment removes Orbit cases from her inbox on the next request.

**R20-3 · Policy uploads take the scan path** (REVIEW C12, Arch §20 ASI06). Knowledge upload is `POST /intake/upload` with `purpose=policy` and a client or `shared` (compliance lead only); the scan worker sends it to ingestion. The knowledge screen shows scan and ingestion status per version, and only active versions are searched. Lands in commit 2.

**R20-4 · Test search transport** (SPEC-13 R13-4). `POST /admin/knowledge/search` uses a RabbitMQ request/reply queue served by the ingestion worker, with a 10-second timeout; add an ADR for it. Lands in commit 2.

**R20-5 · Reopen a closed case** (REVIEW G35, Arch §8, §18). `POST /cases/{id}/reopen` (admin) returns a Closed case to Checking, unless retention has already deleted its documents, in which case the response says so. Lands in commit 1.

- [ ] Reopening a closed Lumio case starts a new Checking pass and writes an audit entry.

**R20-6 · MCP descriptions reviewed before use** (Arch §19). The MCP screen shows each discovered tool's full description for review before it can be allow-listed; a changed hash shows the old and new text side by side. Lands in commit 5.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
