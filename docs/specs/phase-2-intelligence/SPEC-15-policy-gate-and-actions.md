# SPEC-15 · Policy gate and actions

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Not started | Full · Must (scope R6, R7) | `spec/15-policy-gate-and-actions` |

## Goal

Code decides every route, and every outbound action happens exactly once.

## Depends on

SPEC-14.

## Paths

`services/workflow/gate/`, `services/workflow/actions/`.

## Context to read

- `docs/architecture.md` §8 (Case workflow: policy gate rules, exactly-once actions)
- `docs/architecture.md` §15 (Human-in-the-loop: the approval table per client, escalation triggers)
- `docs/architecture.md` §19 (Extensibility: `ActionAdapter`)
- `docs/architecture.md` §21 (Failure handling and resilience: degraded mode, kill switch)
- `docs/product/prd.md` — Functional requirements E (Deciding), F (Acting), "Human control, privacy and compliance", the edge-case table
- `docs/product/build-scope.md` — R6, R7

## Builds

- The gate rules from architecture section 8: allowed transitions, Ready conditions, downgrade only, clear failures to Waiting with a drafted request.
- Actions written to the outbox with idempotency keys; an action runner consuming `action.requested`.
- Adapters: `save_record`, `notify_slack` (webhook, faked locally), `append_sheet_row` (Lumio), `send_email` (Mailpit locally), and a stub for `update_client_system` (done in SPEC-19).

## Acceptance

- [ ] Rule tests: the gate never upgrades; Northbank never reaches Ready without sign-off; a degraded run never reaches Ready.
- [ ] A duplicated action message sends one email.
- [ ] Gate C passes with real models.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(gate): add policy gate with downgrade-only routing` | Gate module |
| 2 | `test(gate): add rule tests for every client and degraded runs` | Tests |
| 3 | `feat(actions): write actions to the outbox with idempotency keys` | Action writer |
| 4 | `feat(actions): add action runner with record, Slack, sheet and email adapters` | Runner, adapters |

## Agent notes

The gate is the most important code in the repository: aim for full branch coverage.

## Review additions

**R15-1 · Gate rules the source spec does not list** (REVIEW G06, G14, G20, G21, C01, C08). Add these to the gate, each with a rule test in commit 2. Lands in commit 1.

| Condition | Gate outcome |
| --- | --- |
| Any file failed as corrupt, encrypted, unsupported, too large or archive limit; a file-sharing link instead of a file; zero files | Waiting on candidate, with a drafted request naming each file and the accepted formats |
| A file failed as infected | That file is ignored for checks; Slack security alert to the coordinator channel; a neutral resend request (no technical detail); security event in case history |
| A security reason (hidden instructions) | Needs review as a security issue; every outbound action is frozen except `save_record` |
| Several identities in one file | Needs review, listing the identities |
| A UK placement without a recorded right-to-work check (`rtw_checks`) | Never Ready: Needs review with reason `RTW_CHECK_NOT_RECORDED` (the coordinator performs and records it, SPEC-16) |
| Northbank degree verification | Always a coordinator item; never satisfied by `check_university` alone |
| Orbit item marked `pending_allowed_until_day` | May be Ready with that item pending; a timer for the deadline is scheduled (fired by SPEC-18) |
| A rule clearly failed (BRP instead of a share code; expired document; police clearance older than 6 months) | Waiting on candidate, with a drafted request quoting the rule |
| `unknown` document type, or "no rule found" | Needs review |

When several rows apply, the safest route wins: Needs review over Waiting on candidate over Client sign-off over Ready. Drafted requests from every Waiting row are still created and wait for approval. Priya in Act 2 hits both "BRP instead of a share code" and "right-to-work check not recorded", so her case is Needs review, marked urgent, with a drafted request, as the PRD describes.

- [ ] One test per row above passes; branch coverage of the gate module is 100%.
- [ ] Priya's Act 2 fixture ends in Needs review, urgent, with one drafted request waiting for approval.

**R15-2 · Hand-off targets come from settings** (REVIEW G19, PRD F23). On Ready, the actions are the client's configured destinations: Lumio `append_sheet_row` + `notify_slack`; Orbit `update_client_system` (MCP, SPEC-19); Northbank `send_email` to the HR contact (to a test inbox in Mailpit; the "secure email" is TLS to a known address with only the summary fields Northbank may see). `save_record` always runs and writes the final `CaseRecord` to `placements.record`. Lands in commit 3.

- [ ] Changing Lumio's destination list in settings changes the actions with no code change.

**R15-3 · Welcome email on Ready** (REVIEW G17, PRD Act 1). Ready also drafts a welcome email from the client's template; like every candidate email it waits for approval. Lands in commit 3.

**R15-4 · Outbound safety in adapters** (REVIEW G18, G33, PRD F24, scope P7).

- `send_email` refuses any recipient that is not the case's candidate email or the client HR contact on file.
- `notify_slack` messages pass through `mask()` and never include salary, pay or identity numbers.
- `append_sheet_row` writes every cell as text and prefixes any value starting with `=`, `+`, `-`, `@`, tab or carriage return so it cannot run as a formula.

Lands in commit 4.

- [ ] A Slack payload built from a case with pay and NIC fields contains neither.
- [ ] A sheet row with the value `=HYPERLINK("http://x")` is written as inert text.
- [ ] `send_email` to an address not on the case raises and sends nothing.

**R15-5 · Lumio's spreadsheet: Google Sheets** (REVIEW G52; decided 2026-11-27). The `append_sheet_row` adapter has two implementations behind one interface, chosen in Lumio's settings: Google Sheets for the demo, and a local XLSX file for tests and CI. Lands in commit 4.

- **Auth.** A Google Cloud service account in the same project as Gmail, with the `spreadsheets` scope. The Lumio sheet is shared with that account's email address only. The key comes from the secret store.
- **No formulas.** Write with `values.append` and `valueInputOption=RAW`, so Sheets never parses a value as a formula. Keep the R15-4 prefix escaping as a second layer.
- **Exactly once.** `values.append` is not idempotent. Every row carries the action's idempotency key in a last column. Before appending on a retry, the adapter searches that column. The written range is stored as the action's external ID.
- **Columns.** Case ID, candidate name, role, start date, status, Ready time and idempotency key. No identity numbers, bank details or pay.

- [ ] A retried sheet action after a simulated timeout leaves exactly one row.
- [ ] With the XLSX backend selected, the same tests pass without network access.

**R15-8 · Sending email through Gmail** (decided 2026-11-27; see SPEC-06 R06-9). Locally and in tests, `send_email` sends to Mailpit. On the VM, it uses the Gmail API `users.messages.send` from the compliance mailbox.

- **Credential.** The action runner's credential has the `gmail.send` scope only.
- **Threading.** Each email sets the Gmail `threadId` plus `In-Reply-To` and `References` from the case's last message, so the candidate's reply lands on the same thread and SPEC-09 matches it by thread headers.
- **External ID.** The sent Gmail message ID is the action's external ID, and its `Message-ID` is stored for matching.

Lands in commit 4.

- [ ] A reply to a request sent through the Gmail adapter (fake transport) carries headers that SPEC-09 matches to the same case.

**R15-6 · Versions on every decision** (Arch §14, §19). The `decisions` row stores the proposal, the final route, the conditions that changed it, and the versions used (from `agent_runs`), so any decision can be explained after the rules change. Lands in commit 1.

**R15-7 · Container** (RULES rule 11). The action runner gets its own `Dockerfile` and `deploy/compose/app.yml` entry on `core` and `egress`. Lands in commit 4.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Lumio's spreadsheet backend? | Google Sheets via a service account, `valueInputOption=RAW`, idempotency key column; XLSX backend for tests; ADR-033 | You |
| 2026-11-27 | Outbound email on the VM? | Gmail API `users.messages.send` with a `gmail.send`-only credential, threaded replies; Mailpit locally | You |
