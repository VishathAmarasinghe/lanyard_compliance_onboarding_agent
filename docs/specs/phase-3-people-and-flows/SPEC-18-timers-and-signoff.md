# SPEC-18 · Timers and client sign-off

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | Done | Simple · Should (scope R9, R11); retention is Must (scope P3) | `spec/18-timers-and-signoff` |

## Goal

Cases wait, remind and escalate on their own, and clients that need sign-off approve through a secure link.

## Depends on

SPEC-16.

## Paths

`services/workflow/scheduler/`, `packages/py-common/calendar/`, `apps/api/src/signoff/`, `apps/web/app/signoff/`.

Added in review: `services/workflow/retention/` (R18-1), `data/reference/` (calendar data file).

## Context to read

- `docs/architecture.md` §8 (Case workflow: timers, urgency in working days)
- `docs/architecture.md` §10 (End-to-end data flows: flow 4, client sign-off)
- `docs/architecture.md` §15 (Human-in-the-loop: escalation triggers, approval table)
- `docs/architecture.md` §16 (Data architecture: retention, audit log kept)
- `docs/architecture.md` §19 (Extensibility: the calendar behind `check_public_holiday`)
- `docs/product/prd.md` — Functional requirements G (Following up), "Case lifecycle and outcomes", "Personal data"

## Builds

- A scheduler loop over `scheduled_jobs` (`FOR UPDATE SKIP LOCKED`) that publishes `case.timer_fired`.
- Reminders, chase limits and review time limits from client settings; urgency counted in working days.
- A working-day calendar module with Sri Lankan public and Poya holidays as a versioned data file (the agent tool on top of it is SPEC-26).
- Sign-off: signed, single-use, expiring tokens (only a hash stored), the sign-off request action, `GET` and `POST /signoff/{token}`, and a minimal `/signoff/[token]` page.

## Acceptance

- [x] With a frozen clock, a reminder fires after the set interval, and the chase limit sends the case to Needs review.
- [x] A used or expired token is refused.
- [x] Northbank's Act 1 case goes through sign-off to Ready.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): add a durable scheduler for case timers` | Scheduler |
| 2 | `feat(workflow): add reminders, chase limits and review time limits` | Timer handlers |
| 3 | `feat(calendar): add working-day calendar with Sri Lankan holidays` | Calendar module, data file |
| 4 | `feat(workflow): add client sign-off with signed single-use links` | Tokens, action, API |
| 5 | `feat(web): add client sign-off page` | Page |

## Agent notes

Timers resume the case thread; no process sleeps while a case waits.

## Review additions

**R18-1 · Retention deletion** (REVIEW G26, scope P3 Must, PRD clients table). A retention job deletes a case's clean files, extracted values and checkpoint payloads when the client's rule says so (Lumio 1 year after close, Orbit 90 days after close, Northbank 30 days after the start date), keeps the audit log and case events (with personal values masked), and moves the case to Closed if it is not already. It runs daily from the scheduler and on demand with `make retention-run [CLIENT=...] [DRY_RUN=1]`. New commit after commit 2: `feat(workflow): delete case documents when retention ends`.

- [x] With a frozen clock past Northbank's limit, `make retention-run` removes the clean files and extraction data for that case, and the audit log still shows the deletion.

**R18-2 · Close Ready cases when the placement starts** (Arch §8, PRD lifecycle). A timer on the start date moves Ready cases to Closed and the placement to `started`. Lands in commit 2.

**R18-3 · Escalation before the start date** (REVIEW G27, PRD G27, Arch §15). A case not Ready 5 working days before its start date (client setting) moves to Needs review with reason `START_DATE_AT_RISK` and a Slack message to the coordinator channel; it also moves to the urgent lane. A review not picked up within its time limit is escalated one level (compliance lead). Lands in commit 2.

- [x] With a frozen clock 5 working days before Kasun's start, a case in Waiting on candidate moves to Needs review with the at-risk reason.

**R18-4 · Orbit's day-14 deadline** (REVIEW G20). The timer scheduled by the gate for an Orbit item marked `pending_allowed_until_day` fires on day 14 after the start; if the item is still missing, the case moves to Needs review with the rule cited. Lands in commit 2.

**R18-5 · Calendar data for both countries** (REVIEW G48). The data file covers Sri Lankan public holidays and Poya days, and England and Wales bank holidays (so Northbank urgency counts working days too), for the current and next year, versioned with a source note. When this lands, SPEC-09's urgency switches from calendar days to working days. Lands in commit 3.

- [x] Working days between two dates skip a known Poya day in Sri Lanka and a known bank holiday in the UK.

**R18-6 · Sign-off details** (Arch §10 flow 4, §15). The sign-off request email to client HR waits for coordinator approval (Northbank: Approve). The sign-off page shows only the case summary and the documents that client may see, never identity numbers in full. Approve moves the case to Ready; reject moves it to Needs review with the HR comment. Both arrive as `case.signoff_decided` through the API outbox. Lands in commits 4 and 5.

- [x] A Northbank HR reject returns the case to Needs review with the comment in history.

**R18-7 · Container** (RULES rule 11). The scheduler loop gets its own `deploy/compose/app.yml` entry (one replica; `SKIP LOCKED` makes a second one safe). Lands in commit 1.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Where are timers scheduled? | Inside `cases.transition`, in the state change's transaction: leaving a state cancels its pending timers, entering one schedules its own (reminder, review timeout, sign-off timeout, start-date escalation, start-date close, Orbit's day-14 deadline). State timers carry the case version, so one for a state the case left is dropped | Agent |
| 2026-11-27 | Calendar data | `data/reference/holidays.yaml` (version `2026.2`): Sri Lankan public and Poya days and England and Wales bank holidays for 2026 and 2027, with sources; `py_common.calendar` reads it (`REFERENCE_DIR`). Workflow urgency, timers and escalations count working days in the placement country | Agent |
| 2026-11-27 | Sign-off tokens | `<token id>.<HMAC-SHA256(secret, 'signoff:'+id)[:32]>`; only the SHA-256 of the token is stored; the action runner rebuilds the link when it sends the approved email; the API checks signature and hash and marks the token used in the statement that accepts the decision (`app.signoff_use`, run as `lanyard_signoff`, a no-login role). The secret is `secret://signoff-link`, shared by workflow, action runner and API | Agent |
| 2026-11-27 | What the sign-off page shows | Client name, candidate, role, start date, a plain-words checklist and the names of the documents that client may see; never identity numbers. Reject needs a comment and returns the case to Needs review with it | Agent |
| 2026-11-27 | Retention | Per case, in one transaction: delete clean files (a new `retention` S3 identity, the only one that may delete in the clean bucket), mark documents deleted, delete extractions and checkpoints, mask personal values in case events (a trigger allows nothing else), close the case, audit. Daily from the scheduler after `SCHEDULER_RETENTION_HOUR` (UTC) and on demand with `make retention-run [CLIENT=] [DRY_RUN=1] [NOW=]` | Agent |
| 2026-11-28 | Scheduler container | `scheduler` service: the workflow image with the `lanyard-scheduler` entrypoint, `WORKFLOW_ROLE=scheduler` for the health check, no broker and no model access (`core` only); timers leave through the outbox | Agent |
| 2026-11-28 | The API's 'starts in N working days' label | Still counts weekends only (it has no country on the case list view); urgency and every timer use the holiday calendar. Aligning the label is left for SPEC-26, which adds `check_public_holiday` on the same calendar | Agent |
