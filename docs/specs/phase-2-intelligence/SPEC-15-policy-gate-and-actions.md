# SPEC-15 · Policy gate and actions

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Done | Full · Must (scope R6, R7) | `spec/15-policy-gate-and-actions` |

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

- [x] Rule tests: the gate never upgrades; Northbank never reaches Ready without sign-off; a degraded run never reaches Ready.
- [x] A duplicated action message sends one email.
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

- [x] One test per row above passes; branch coverage of the gate module is 100%.
- [x] Priya's Act 2 fixture ends in Needs review, urgent, with one drafted request waiting for approval.

**R15-2 · Hand-off targets come from settings** (REVIEW G19, PRD F23). On Ready, the actions are the client's configured destinations: Lumio `append_sheet_row` + `notify_slack`; Orbit `update_client_system` (MCP, SPEC-19); Northbank `send_email` to the HR contact (to a test inbox in Mailpit; the "secure email" is TLS to a known address with only the summary fields Northbank may see). `save_record` always runs and writes the final `CaseRecord` to `placements.record`. Lands in commit 3.

- [x] Changing Lumio's destination list in settings changes the actions with no code change.

**R15-3 · Welcome email on Ready** (REVIEW G17, PRD Act 1). Ready also drafts a welcome email from the client's template; like every candidate email it waits for approval. Lands in commit 3.

**R15-4 · Outbound safety in adapters** (REVIEW G18, G33, PRD F24, scope P7).

- `send_email` refuses any recipient that is not the case's candidate email or the client HR contact on file.
- `notify_slack` messages pass through `mask()` and never include salary, pay or identity numbers.
- `append_sheet_row` writes every cell as text and prefixes any value starting with `=`, `+`, `-`, `@`, tab or carriage return so it cannot run as a formula.

Lands in commit 4.

- [x] A Slack payload built from a case with pay and NIC fields contains neither.
- [x] A sheet row with the value `=HYPERLINK("http://x")` is written as inert text.
- [x] `send_email` to an address not on the case raises and sends nothing.

**R15-5 · Lumio's spreadsheet: Google Sheets** (REVIEW G52; decided 2026-11-27). The `append_sheet_row` adapter has two implementations behind one interface, chosen in Lumio's settings: Google Sheets for the demo, and a local XLSX file for tests and CI. Lands in commit 4.

- **Auth.** A Google Cloud service account in the same project as Gmail, with the `spreadsheets` scope. The Lumio sheet is shared with that account's email address only. The key comes from the secret store.
- **No formulas.** Write with `values.append` and `valueInputOption=RAW`, so Sheets never parses a value as a formula. Keep the R15-4 prefix escaping as a second layer.
- **Exactly once.** `values.append` is not idempotent. Every row carries the action's idempotency key in a last column. Before appending on a retry, the adapter searches that column. The written range is stored as the action's external ID.
- **Columns.** Case ID, candidate name, role, start date, status, Ready time and idempotency key. No identity numbers, bank details or pay.

- [x] A retried sheet action after a simulated timeout leaves exactly one row.
- [x] With the XLSX backend selected, the same tests pass without network access.

**R15-8 · Sending email through Gmail** (decided 2026-11-27; see SPEC-06 R06-9). Locally and in tests, `send_email` sends to Mailpit. On the VM, it uses the Gmail API `users.messages.send` from the compliance mailbox.

> **Superseded in part by ADR-0045 (SPEC-28, 2026-11-29):** the static `GMAIL_SEND_CREDENTIALS` credential is gone. The Gmail transport sends from the mailbox connected in Settings → Email, refreshing the sealed token for `gmail.send` only. `ACTIONS_EMAIL_TRANSPORT=auto` sends from it when there is one and through Mailpit when there is none; a mailbox that needs reconnecting dead-letters, never falls back.

- **Credential.** The action runner's credential has the `gmail.send` scope only.
- **Threading.** Each email sets the Gmail `threadId` plus `In-Reply-To` and `References` from the case's last message, so the candidate's reply lands on the same thread and SPEC-09 matches it by thread headers.
- **External ID.** The sent Gmail message ID is the action's external ID, and its `Message-ID` is stored for matching.

Lands in commit 4.

- [x] A reply to a request sent through the Gmail adapter (fake transport) carries headers that SPEC-09 matches to the same case.

**R15-6 · Versions on every decision** (Arch §14, §19). The `decisions` row stores the proposal, the final route, the conditions that changed it, and the versions used (from `agent_runs`), so any decision can be explained after the rules change. Lands in commit 1.

**R15-7 · Container** (RULES rule 11). The action runner gets its own `Dockerfile` and `deploy/compose/app.yml` entry on `core` and `egress`. Lands in commit 4.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Where does the state change happen? | In the gate node: decide, record the decision, transition, write the actions and timers in one transaction under the case lock; the outcome nodes only confirm the state (ADR-0038). Decisions are keyed by case and pass, so a re-run does nothing | Agent |
| 2026-11-27 | How is exactly-once kept for non-idempotent outside systems? | `action_runs` (migration 0007): an advisory lock on the key, a committed `running` claim before the adapter runs, success recorded with the external ID; a crash mid-call is reconciled (the sheet's key column) or marked `unknown` and dead-lettered. Never sent twice (ADR-0038) | Agent |
| 2026-11-27 | The external ID of a sent email: Gmail's ID or the Message-ID? | Both: `action_runs.external_id` is Gmail's message ID (R15-8), `action_runs.message_id` the Message-ID, and `outbox.external_id` the Message-ID, which SPEC-09's thread matching already reads | Agent |
| 2026-11-27 | Does the gate trust the agent's item statuses? | No: each required item is assessed in code on the readings (document type, key fields read, confidence, expiry, issue age, signed, integrity checks, required checks run, coordinator records). An agent "satisfied" the code does not confirm is `ITEM_STATUS_DISAGREES` (Needs review); an agent `not_accepted` with a cited rule is a clear rule failure (Waiting, with a request quoting it) | Agent |
| 2026-11-27 | Confidence thresholds for Northbank | Thresholds guard automatic approval, so they apply only to clients that allow it (architecture §15: Northbank ignores them); without valid settings Ready is blocked instead | Agent |
| 2026-11-27 | Ready-only conditions and candidate requests | Conditions that only block Ready (settings missing, automation off, no rule set, no policy text retrieved, no auto-approval) apply only to a route that is still Ready or Client sign-off, so they never turn a candidate request into a review | Agent |
| 2026-11-27 | A coordinator-verified item | Satisfied by the coordinator's record (a permitted `rtw_checks` row for the UK right-to-work item; an approve or edit decision naming the requirement in `reviews`); without one it is a coordinator item, and a UK placement without a recorded check is never Ready | Agent |
| 2026-11-27 | Who drafts the candidate request when the agent did not? | The gate's actions, from the client's template and the gate's request items (each refused file with the accepted formats, each missing or not-accepted item, a neutral resend for an infected file); the agent's own draft is used when it wrote one. Every candidate email waits for approval | Agent |
| 2026-11-27 | `save_record` on which routes? | Every decision (automatic, never frozen): the placement's record reflects the case's current route and state; on Ready it is the final record (R15-2) | Agent |
| 2026-11-27 | `update_client_system` before SPEC-19 | Planned only when the client's MCP connection is registered; the adapter refuses as not configured (dead-lettered, alerting) instead of pretending a ticket was made | Agent |
| 2026-11-27 | Client sign-off requests | Not drafted here: the sign-off email needs the signed, single-use link (SPEC-18) | Agent |
| 2026-11-27 | Slack safety | Messages are built from the case reference, client, role and dates only; `mask()` plus a redaction of pay, salary, account, NIC, passport and date-of-birth labels and money amounts run before sending. Locally Slack is faked (logged) | Agent |
| 2026-11-27 | The action runner's image | `services/workflow/Dockerfile.actions` (the workflow package, entrypoint `lanyard-actions`), compose `action-runner` on `core` and `egress` (R15-7) | Agent |
| 2026-11-27 | Out-of-path changes | `packages/db` (migration 0007 `action_runs` and the schema test), `services/workflow/src/lanyard_workflow/{graph,checking,stub,lanes}.py`, two SPEC-09 assertions (exact event list; the placeholder `request_drafted` draft is now a pending approval), `deploy/compose/app.yml`, `.env.example`, `Makefile` (`gate-coverage`) | Agent |
| 2026-11-27 | Lumio's spreadsheet backend? | Google Sheets via a service account, `valueInputOption=RAW`, idempotency key column; XLSX backend for tests; ADR-033 | You |
| 2026-11-27 | Outbound email on the VM? | Gmail API `users.messages.send` with a `gmail.send`-only credential, threaded replies; Mailpit locally | You |
| 2026-11-28 | SPEC-23 found a Sri Lankan passport could never be Ready: `lk.identity` accepts a NIC or a passport but lists `validate_nic`, and the gate required it whatever document arrived (RC4 in `docs/specs/phase-4-quality/SPEC-23-root-causes.md`) | `TYPE_CHECKS` and `required_checks()` in `gate/rules.py`: `validate_nic` and `check_passport_mrz` are type-specific, and the check required is the one for the document received. Also a test for the R16-2 `cleared_checks` lines, which had left `make gate-coverage` at 99% since SPEC-16; coverage 100% again. Open (RC9): a failed check returned by a tool call is not seen by the gate, only checks on extractions | Agent (SPEC-23, approved) |
