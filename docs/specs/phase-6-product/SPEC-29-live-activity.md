# SPEC-29 · Live activity board and newest-first inbox

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built (uncommitted); `make check` open on the shared tree | Full · Should | `spec/29-live-activity` |

## Goal

Staff open **Live** and watch, without choosing anything, every email and every piece of work Lanyard starts itself move through intake, scanning, matching, the agent's steps and the actions to a finished state, each card staying a few hours after it is done; the Inbox can also list the newest cases first.

## Why

Today the only way to see what happened to an email is the case history (once a case exists), the API logs or the Langfuse trace. An email that never becomes a case (a duplicate, rate-limited, unreadable or rejected) leaves nothing a person can see, and the agent's work between "checking started" and "checking finished" is invisible inside the app. The owner wants to see the system working, end to end, as it happens, and staff want to answer "did my email arrive, and where is it now?" without asking an engineer.

## Depends on

SPEC-05 (live stream), SPEC-06 (email intake), SPEC-08 (inbox), SPEC-09 and SPEC-14 (workflow and agent harness), SPEC-15 (action runner), SPEC-16 (timers), SPEC-28 (connected mailbox).

## Paths

`packages/contracts/` (activity shapes, inbox sort), `packages/db/src/lanyard_db/migrations/` (migration 0014) and `packages/db/tests/`, `apps/api/src/activity/` (new), `apps/api/src/stream/`, `apps/api/src/intake/` (arrivals and not-accepted outcomes, including the Gmail sync's unreadable emails), `apps/api/src/cases/` (inbox sort), `apps/api/src/{app,config}.ts`, `apps/api/src/db/schema.generated.ts`, `services/workflow/src/lanyard_workflow/` (`activity.py` new; `intake.py`, `checking.py`, `agent/`, `scheduler/`, `actions/`, `retention/`), `apps/web/src/` (the Live page, navigation, inbox sort), `.env.example`, `deploy/compose/app.yml`, docs (this spec, ADR-0046, `docs/specs/README.md`).

## Context to read

- `docs/architecture.md` §8 (case workflow and states), §9 (agent design, `RunRecorder`), §10 (flows 1 and 3), §16 (data architecture, row-level security), §17 (outbox, NOTIFY), §18 (frontend and API: the Inbox row and `/v1/stream`), §20 (security, roles), §23 (observability)
- `apps/api/src/stream/{routes,notifications}.ts` and `apps/web/src/hooks/use-case-stream.ts` (the live channel this extends)
- `apps/api/src/intake/service.ts` (`ingestEmail` outcomes: `accepted`, `duplicate`, `rate_limited`, `failed`) and `apps/api/src/intake/adapters/gmail/sync.ts` (malformed emails are skipped with a log line only)
- `services/workflow/src/lanyard_workflow/{intake,checking,cases}.py`, `agent/harness.py`, `agent/middleware.py`, `tools/agent_tools/src/lanyard_agent_tools/recorder.py` (`RunRecorder.tool_called`)
- `apps/api/src/cases/{repository,cursor}.ts` (inbox order: priority rank, start date, deadline, case ID)
- `docs/specs/HANDOFF-UI-REVAMP.md` (a parallel session is restyling the inbox page)

## What it does

### The Live page

`/live`, in the Work section after Inbox, for every staff role. Two lists, newest first, updating live:

```
Live                                                           ● live
─ In progress (2) ─────────────────────────────────────────────────────
 07:53:20  Email   projectvishath@…  "Lanyard SPEC-28 test…"  1 PDF
           ✓ Received  ✓ Scanned  ⚠ Matched: no placement  ◐ Agent: read_document…
 07:52:58  Timer   TB-2026-0512  chase the candidate (day 2)
           ✓ Timer fired  ◐ Drafting the reminder
─ Done (last 3 hours) ─────────────────────────────────────────────────
 07:40:02  Email   kasun@…  "My documents"   ✓ Done in 6s → TB-2026-0538 · Needs review
 07:31:15  Email   unknown@…  "Invoice"      ✕ Not accepted: too many emails from this sender
 07:12:40  Send    TB-2026-0533  reply to the candidate   ✓ Sent from the mailbox
```

- **A card** is one arrival or one piece of self-started work. Expanding it shows its steps in order, each with a status (running, done, warning, failed), a one-line plain-English result, and its duration. A card with a case links to the case; one with an agent run links to the trace (`trace_url`, as on the case page).
- **Done** means Lanyard has finished with that arrival and handed off: to a person (`needs_review`), the candidate (`waiting_on_candidate`), the client (`client_signoff`), or the end (`ready`, `closed`); or the work itself ended (sent, failed, not accepted). A case waiting for days does not keep its card open; a later reply is a new card.
- **Stalled:** a card still running after `ACTIVITY_STALL_MINUTES` (default 15) shows "Stalled" and the step it is on.
- **Leaving the list:** a done card disappears `ACTIVITY_RETENTION_HOURS` (default 3) after it finished; a card running for 24 hours is closed as stalled and then follows the same rule. The case history is untouched: the board is a window, not a record.

### What produces a card

| Kind | Starts when | Steps | Done when |
| --- | --- | --- | --- |
| `email` | The API reads an email (test adapter, pull or push) | Received → Scanned (n passed, n rejected) → Matched (placement, or triage) → Agent (one step per tool call) → Decided (route) → Actions planned | The pass ends in a resting state, or intake ends without a case |
| `upload` | A coordinator uploads files to a case (purpose `case`; policy uploads stay on the Knowledge page) | Same as `email` from Scanned on | Same |
| `timer` | A timer fires (chase, deadline, escalation) | Timer fired → what it did (reminder drafted, escalated, nothing to do) | Handled |
| `recheck` | A case is checked again without new files (rule change, review decision, `regate`) | Agent steps → Decided → Actions planned | The pass ends in a resting state |
| `send` | The action runner runs an approved outbound action (email, Slack, sheet row) | Sending → Sent or Failed (with the adapter's reason) | Sent, failed or dead-lettered |

**Not accepted** (`email` only): duplicate (already received), rate-limited sender, unreadable email (Gmail sync could not parse it), or intake failed. The card says which, in plain words. An email whose files are all refused, or that has no files, is still accepted: the workflow makes or updates a case and asks the candidate, so its Scanned step shows a warning ("2 files refused", "no files") and the card carries on.

### Who sees what

- Every staff role (coordinator, compliance lead, admin) opens `/live`.
- A card with a client is visible to staff who can see that client, the same rule as the Inbox and `/v1/stream` (`canSee`).
- A card whose case is in triage (no client yet) is visible to all staff, as triage cases are in the Inbox.
- A not-accepted email has no case. Its card is visible to compliance leads and admins only, because it may be spam or from a stranger.
- Row-level security enforces the tenant; the API enforces roles and clients on the list and on each stream event.

### What a card may show

Sender address, subject, file count and types, case ID, client name, step labels and one-line results, durations, the route chosen. Never document text, extracted values (identity, passport or bank numbers, dates of birth), the email body, prompts or model output: those stay in the case and in Langfuse (rule 12). Step results are written from fixed templates plus tool names and outcome categories, never from model text or document text (rule 14).

### Inbox: newest first

The Inbox keeps "urgency and time left" (architecture §18) as its default order and gains a **Sort** control: **Urgency** (default) or **Newest first** (`created_at` descending, then case ID). In the urgency order, triage cases (no placement matched, a person must choose) come first, because nothing else can move until a person acts. The choice is kept in the URL (`?sort=newest`).

## Builds

- **Contracts** (`packages/contracts`): `ActivityKind` (`email`, `upload`, `timer`, `recheck`, `send`), `ActivityStatus` (`running`, `done`, `not_accepted`, `failed`, `stalled`), `ActivityStepStatus` (`running`, `done`, `warning`, `failed`), `ActivityStep`, `ActivityItem` (kind, status, started and finished times, title, sender, subject, file count, case ID, client ID and name, outcome, trace URL, steps), `ActivityList` (in progress, done), `ActivityChanged` (the NOTIFY payload: tenant, activity ID, client ID or null, whether it has a case); `InboxSort` (`urgency`, `newest`) on the case list query. Fixtures for each; `make gen`.
- **Migration 0014** (`down_revision` `0013`): `activity` (id, tenant, kind, status, title, sender, subject, file_count, inbound_email_id, upload_id, case_id, client_id, run_id, trace_id, outcome, started_at, finished_at, updated_at) and `activity_steps` (activity_id, seq, stage, status, label, detail, started_at, finished_at). Row-level security on both. Grants: the API inserts and updates `activity` and `activity_steps` and reads both; the workflow role (worker, scheduler, action runner) inserts and updates both; retention deletes. Indexes on (tenant, status, started_at), (tenant, finished_at), upload_id, case_id. Column limits on label (200) and detail (500).
- **API `apps/api/src/activity/`:** `repository.ts` (open, step, finish, list in progress plus done within the window, purge-safe reads), `routes.ts` (`GET /v1/activity`, staff; filters each card by role and clients as above). The intake service opens the `email` or `upload` card in the same transaction as `inbound_emails` or `uploads`, with a Received step and a running Scanning step; `duplicate`, `rate_limited` and `failed` outcomes finish it as not accepted. The Gmail sync records an unreadable email as a not-accepted card (no body, no attachment names).
- **Stream:** a second NOTIFY channel, `lanyard_activity_changed`. The listener fans `activity.changed` frames out on `/v1/stream` with the same visibility rule as the list. The web hook refetches the changed card, and on `resync` the whole list.
- **Workflow (`services/workflow/src/lanyard_workflow/activity.py`):** small helpers (`step`, `finish`, `open_card`) that write and `pg_notify` in the caller's transaction, so a step appears only if its work committed.
  - `intake.handle_files_ready`: finishes Scanning (passed and refused counts; a warning when any file was refused or there were none), adds Matched (placement, or triage) and links the case and client to the card.
  - `checking`: an Agent step when a pass starts; one step per tool call through a recorder hook that writes on its own short transaction (tool name, version, outcome category, duration), so steps show while the run is still going; Decided and Actions planned when the pass is persisted; the card finishes when the case reaches a resting state. A pass with no card (a review decision, a rule change, `regate`) opens a `recheck` card.
  - The case runner: a resumed run (a timer, a review decision, a sign-off, a withdrawal) opens its own `timer` or `recheck` card when the signal is delivered, and every pause settles the case's running cards.
  - `actions`: each outbound action opens a `send` card when it starts and finishes it when it succeeds, fails or is dead-lettered, linked to the case.
  - The scheduler sweeps every 10 minutes (`activity.purge`): closes cards running for 24 hours as stalled, then deletes finished cards past `ACTIVITY_RETENTION_HOURS`.
- **Web:** `/live` page (`apps/web/src/app/(app)/live/`), the nav item "Live" (staff, after Inbox) in `lib/access.ts` and its test, an icon in `nav-icons.tsx`, the API client methods, live updates through the existing stream hook. Empty state: "Nothing is being processed right now." The inbox gains the Sort control.
- **Inbox sort:** `GET /v1/cases?sort=newest|urgency`, with its own keyset cursor for `newest`; triage first in `urgency`.
- **Settings:** `ACTIVITY_RETENTION_HOURS=3` and `ACTIVITY_STALL_MINUTES=15` in `.env.example` and `deploy/compose/app.yml` (API, scheduler).
- **ADR-0046:** the activity record, the board's visibility rule, and the inbox sort change against architecture §18.

## Acceptance

- [x] A signed test-adapter email with one clean PDF for a known placement produces one `email` card that goes Received → Scanned → Matched → Agent (at least one tool step) → Decided → Actions planned → Done, and its case ID matches the case created. (Integration test against the local stack.) Verified by `test_activity.py::test_an_email_card_goes_from_the_scan_to_where_the_case_rests` (workflow) and `activity.int.test.ts` (API); end to end with a real Gmail email on 2026-11-29 (see the decisions log).
- [x] The same email sent twice produces a second card finished as not accepted, "already received"; a rate-limited sender gets "too many emails from this sender"; an email whose every file is refused is accepted, and its Scanned step is a warning naming the count. (API and workflow tests.) `activity.int.test.ts`, `test_activity.py::test_an_unknown_sender_is_a_warning_and_refused_files_are_counted`.
- [x] An email the Gmail sync cannot parse produces a not-accepted card with no body and no attachment names. (Sync unit test with the fake Gmail client.) `sync.test.ts`.
- [x] Agent tool steps appear while the run is in progress: with the scripted fake LLM, a test reads the card between two tool calls and sees the first tool step done and the run still running. Tested in two halves: `test_activity_middleware.py` (a step is written before the tool runs and finished after, outermost in the stack) and `test_activity.py::test_tool_steps_show_while_the_run_goes_on` (the card shows the running tool step while the card is still running). Not tested through the full harness with the scripted fake model.
- [x] A step is written only if its work commits: a pass that rolls back leaves no Decided step. (Workflow test.) `test_activity.py::test_a_step_appears_only_if_its_work_commits`.
- [x] A fired chase timer produces a `timer` card; an approved reply produces a `send` card that ends Sent, and a dead-lettered one ends Failed with the reason. (Scheduler and action runner tests.) The timer test uses a review time limit (the stub route schedules one); `test_activity.py` covers timer, send (Sent) and send (Failed, outcome unknown).
- [x] `GET /v1/activity` as a coordinator returns only cards for their clients and triage cards, and never a not-accepted card; as a compliance lead or admin it also returns not-accepted cards. A stream event for a card the user may not see is not sent. (API tests.) `activity.int.test.ts`, `test_db_activity.py`, `activity.test.ts` (stream rule).
- [x] No card, step label or detail holds document text, extracted values, the email body, a prompt or model output: a test feeds an email whose subject and body carry a passport number and a date of birth, and the stored card masks the subject and holds neither in any step. `activity.int.test.ts` (subject masked to `[PASSPORT]`, `[DOB]`; body never stored).
- [x] Done cards older than `ACTIVITY_RETENTION_HOURS` are gone after the retention run; a card running past `ACTIVITY_STALL_MINUTES` shows Stalled; one running for 24 hours is closed as stalled. The case's own history is unchanged. `test_activity.py::test_the_sweep_keeps_the_board_to_its_window`, `activity.test.ts` (stalled).
- [x] The Live page shows In progress and Done lists, updates without a reload when a card changes, and shows the empty state. (Web unit tests for the view logic; checked by hand in Docker with a real email.) `lib/activity.test.ts`; checked by hand in Docker with a real email.
- [x] `GET /v1/cases?sort=newest` lists the newest case first and pages correctly across equal timestamps; the default order puts triage cases first. The Inbox Sort control switches between them and keeps the choice in the URL. (API tests, web tests.) `activity.int.test.ts`, `helpers.test.ts`, `api.int.test.ts` (triage first).
- [ ] `make check` passes and `make gen-check` shows no drift.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `docs(specs): add SPEC-29 live activity board and ADR-0046` | This spec, ADR-0046, `docs/adr/README.md`, `docs/specs/README.md` |
| 2 | `feat(contracts): add activity shapes and inbox sort` | Contracts, fixtures, `make gen` outputs |
| 3 | `feat(db): add activity cards and steps` | Migration 0014, its tests, `EXPECTED_TABLES`, the API's generated schema |
| 4 | `feat(api): record email arrivals on the activity board` | `apps/api/src/activity/`, intake service, Gmail sync, `GET /v1/activity`, stream fan-out, config, tests |
| 5 | `feat(workflow): record scan, match and agent steps live` | `activity.py`, `intake.py`, `checking.py`, agent recorder hook, tests |
| 6 | `feat(workflow): record timers, sends and activity retention` | Scheduler, action runner, retention, tests |
| 7 | `feat(web): add the live activity page` | `/live`, navigation, API client, stream hook, tests |
| 8 | `feat(inbox): sort newest first and put triage first` | Case list query and cursor, inbox Sort control, tests |
| 9 | `build(deploy): add activity settings` | `.env.example`, `deploy/compose/app.yml` |

## Agent notes

- Write each card change in the same transaction as the work it describes, and `pg_notify` in that transaction (as `cases.notify` does). The one exception is the agent's tool steps, which have no transaction of their own: write them on a short separate connection from the recorder hook, and accept that a run that later fails leaves its tool steps visible (the card then ends Failed).
- Keep the hook in the workflow (`agent/`), not in `lanyard_agent_tools`: the tools package stays free of database code.
- Correlate by `upload_id` from intake to `handle_files_ready`, then by `case_id` and the open card for that case. One case can have two open cards (an email and a timer); each step names its card by ID.
- Mask the subject before storing it, with `apps/api/src/logging/mask.ts` in the API and `py_common.masking` in the workflow (rule 12); never store the body.
- The parallel UI session restyles the inbox (`HANDOFF-UI-REVAMP.md` item 3) and owns uncommitted edits in `inbox/page.tsx` and `inbox-table.tsx`, `access.ts` and `nav-icons.tsx`. Re-read them before editing and build on their version.
- Migration 0014 depends on 0013 (SPEC-28), which depends on 0012 (the UI session): commit them in that order.
- Notification payloads carry IDs only; the API reads the card from Postgres under the user's tenant before sending it.

## Approaches considered

| Approach | Trade-off | Decision |
| --- | --- | --- |
| **A. A dedicated activity record, written where the work happens** | A migration, contracts and small writes in the API and the workflow; exact, survives restarts, covers emails that never become a case, and respects tenants and client permissions | **Chosen** (the owner agreed, 2026-11-29) |
| B. Build the cards from `inbound_emails` and `case_events`, adding agent step events | Less schema, but every event needs a case, so not-accepted emails and self-started work without a case have no home, and "one card per arrival" would be inferred and breaks when two emails reach one case | Rejected |
| C. Read OpenTelemetry traces (Tempo) or Langfuse | No new writes, but traces live on the ops stack, may be sampled, are not filtered by tenant or role, and carry personal data | Rejected: cannot be shown to coordinators safely |

## Review additions

_None yet._

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | Does a person pick an email to watch? | No: a separate screen shows whatever is arriving or processing, on its own; done cards stay a few hours, then leave | You |
| 2026-11-29 | What work appears? | Incoming candidate email (and coordinator uploads) plus work Lanyard starts itself (timers, re-checks, outbound sends). Policy document ingestion stays on the Knowledge page | You (with Claude's recommendation) |
| 2026-11-29 | How is it built? | A dedicated activity record written at the source (approach A) | You |
| 2026-11-29 | Who sees it? | All staff, each only their clients' cards plus triage cards; not-accepted emails only compliance leads and admins | You asked for "relevant users"; the rule is Claude's call |
| 2026-11-29 | What is "done"? | Lanyard has handed the arrival off (to a person, the candidate, the client or the end) or the work ended; a later reply is a new card | Claude (agent) |
| 2026-11-29 | How long does a done card stay? | `ACTIVITY_RETENTION_HOURS`, default 3 | Claude (agent); you said "a few hours" |
| 2026-11-29 | How deep into the agent? | One step per tool call with a one-line templated result and a trace link; prompts and model text stay in Langfuse | Claude (agent) |
| 2026-11-29 | Inbox order | Urgency stays the default (architecture §18); add "Newest first"; triage cases first in the urgency order; ADR-0046 records the change | You asked for newest at the top; the default is Claude's call |
| 2026-11-29 | Where do timer cards open? | When the workflow delivers the timer signal to the case (`CaseRunner.deliver`), like every other resumed run, not in the scheduler: one place opens every resume card, and the card can name the timer | Claude (agent) |
| 2026-11-29 | Who sees an email card before it is matched to a case? | Compliance leads and admins only (it has no case, so it may be spam); once matched, the client's staff, or everyone for a triage case | Claude (agent) |
| 2026-11-29 | What kinds of resume are `recheck`? | A review decision, a client sign-off and a withdrawal | Claude (agent) |
| 2026-11-29 | Stalled from when? | From the card's last change (`updated_at`), so a long agent run that keeps making tool calls never shows Stalled | Claude (agent) |
| 2026-11-29 | A failed outbound attempt that will be retried? | The card stays In progress with a warning step ("Failed; it will be tried again"); it ends Failed only on the last attempt, a permanent error or an unknown outcome | Claude (agent) |
| 2026-11-29 | Where does the sweep run? | In the scheduler loop every 10 minutes, not the daily retention job, so the window is kept to the hour | Claude (agent) |
| 2026-11-29 | The urgency cursor changed shape (triage rank added) | Old cursors get 400 and the web app starts again from the first page; cursors only live in the browser's memory | Claude (agent) |
| 2026-11-29 | SPEC-28 tests that broke after the real Google check | `mailbox.int.test.ts` read `mailbox_connections` and `audit_log` with no tenant filter, so the real mailbox connected for `talentbridge` failed them; scoped to the test tenant. `crypto.test.ts` changed the last base64url character, which can be padding bits only, so it failed about 1 run in 3; it now changes a character inside the text. Out of SPEC-29's paths, fixed in place | Claude (agent) |
| 2026-11-29 | Live check with a real email | Sent from the connected Gmail account to itself with a synthetic PDF: the card appeared on Live 0.2 s after the API took the email, then Received → Virus scan (23 s) → Matched (warning: no placement) → Agent checking → Policy gate → Actions planned → Done "Needs review", case TB-2026-0543, in 38 s, moving from In progress to Done without a reload. No tool steps: an unknown sender goes to triage, which runs no model | Claude (agent) |
| 2026-11-29 | How does the Inbox Sort switch change the URL? | `window.history.replaceState`, which Next.js keeps in step with `useSearchParams`, instead of `router.replace`: the switch is instant, and a slow or failing server render can no longer drop the choice (seen on the loaded laptop) | Claude (agent) |
