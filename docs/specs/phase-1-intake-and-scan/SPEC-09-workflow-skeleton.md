# SPEC-09 · Case workflow skeleton

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 1 · Intake and scan | Done | Full · Must (scope R3) | `spec/09-workflow-skeleton` |

## Goal

A durable case graph that turns a settled upload into a case and moves it through its states, with a stub where the agent will go.

## Depends on

SPEC-04, SPEC-07.

## Paths

`services/workflow/`, `exports/`.

## Context to read

- `docs/architecture.md` §8 (Case workflow: states, transitions, one run per case)
- `docs/architecture.md` §10 (End-to-end data flows: flow 1 step 6, flow 2)
- `docs/architecture.md` §15 (Human-in-the-loop: interrupt rules)
- `docs/architecture.md` §17 (Messaging: lanes, ordering, expected case version)
- `docs/architecture.md` §22 (Scalability: lanes and worker pools)
- `docs/product/prd.md` — Functional requirements B (Matching), "Case lifecycle and outcomes"

## Builds

- A consumer of `case.files_ready` on the lane queues.
- Case matching: thread headers, then a case reference in the subject, then sender, candidate and client; otherwise a new case flagged for triage.
- A LangGraph case graph with the Postgres checkpointer (thread ID = case ID): Received, Checking (a stub proposal), a stub gate, and the outcome states.
- `case_events` appended on every transition; a per-case advisory lock; lane routing; `NOTIFY` on state change.
- `make export-graphs` writes the case graph as Mermaid and JSON to `exports/`.

## Acceptance

- [x] A clean PDF becomes a case that reaches Needs review through the stub.
- [x] A redelivered message creates no second case.
- [x] Two uploads for one case never run in parallel.
- [x] The graph export exists and matches the code.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): add files-ready consumer and case matching` | Consumer, matcher |
| 2 | `feat(workflow): add case graph with Postgres checkpointer` | Graph, nodes, stub agent and gate |
| 3 | `feat(workflow): record case events and lock each case` | Events, lock |
| 4 | `feat(workflow): route cases to urgent, normal and bulk lanes` | Lane routing |
| 5 | `build(workflow): export the case graph as Mermaid and JSON` | Export script, `exports/` |

## Agent notes

Follow the interrupt rules in architecture section 15 from the start: side effects only after an interrupt or through the outbox.

## Review additions

**R09-1 · Matching against placements** (REVIEW G02, G07, G49, C13). Matching resolves to a **placement**, then to its open case (creating the case the first time documents arrive). Order: thread headers (`In-Reply-To`, `References`) against stored outbound and inbound message IDs; then a case reference (`TB-YYYY-NNNN`) in the subject; then an explicit placement ID from a manual upload; then the sender (or `forwarded_from` when a forward comes from a coordinator or client address) against candidate emails with an active placement. Outcomes:

- exactly one active placement: attach to its case;
- two or more active placements (for example Kasun after `SCENARIO=twist` adds his Northbank placement): a case flagged for triage in Needs review, listing every placement that fits, never a guess;
- none: a triage case with no placement.

Case IDs are generated as `TB-<year>-<4-digit sequence>`. Lands in commit 1.

- [x] A test candidate with two active placements emails with no reference: a triage case lists both placements.
- [x] With the base seed, an email from Kasun's address joins his Lumio case.
- [x] A reply whose `In-Reply-To` matches a drafted request joins that case.

**R09-2 · Record every file, including failures** (REVIEW G05, G06). On `case.files_ready`, write a `documents` row for every file in the upload, passed or failed, with `scan_status` and the failure reason, and read intake-rejected files from `upload_files`. The stub proposal (until SPEC-14) routes a case with any failed file, link found or zero files to Waiting on candidate with a placeholder draft, and everything else to Needs review. Lands in commit 2.

- [x] An upload with one clean PDF and one encrypted PDF shows both documents on the case, the second with reason `encrypted`.

**R09-3 · One more pass and stale events** (REVIEW G30, Arch §8, §17). Files that arrive while a run holds the case lock are recorded and trigger exactly one more Checking pass when the run ends. Every event that carries `expected_case_version` older than the case's version is dropped and logged as stale. Lands in commit 3.

- [x] Three uploads arriving during one run lead to one extra pass, not three.

**R09-4 · Lanes, urgency and fairness** (REVIEW G29, G48, PRD NFR fairness). Urgent when the start date is within the client's urgent window; until SPEC-18 lands, count calendar days, then switch to working days. Roster child cases always go to the bulk lane. Within each lane, a per-client concurrency cap in Valkey (setting) keeps one client's surge from using every worker; the urgent lane keeps reserved consumers. Each lane runs as its own worker pool with its own `deploy/compose/app.yml` entry (RULES rule 11). Lands in commit 4.

- [x] With the per-client cap at 2 and 10 Orbit cases queued on the normal lane, a Lumio case starts before the Orbit queue drains.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | How do files-ready and the lanes fit together? | The intake consumer settles the upload, matches the case and records documents in one transaction, then queues the case on `case.urgent|normal|bulk` through the workflow outbox; lane pools run the graph | Claude (agent) |
| 2026-11-27 | How is one run per case enforced? | A transaction-scoped advisory lock. Uploads no Checking pass has covered (no `checking_started` event lists them) trigger exactly one more pass, and the holder re-checks after releasing the lock | Claude (agent) |
| 2026-11-27 | Interrupts? | Outcome nodes make their (idempotent) state change and hand over to a `wait` node that only calls `interrupt()`; resuming never repeats an effect (architecture section 15) | Claude (agent) |
| 2026-11-27 | Failed files as documents? | The `documents` table holds passed files only (its constraints), so failed and intake-rejected files stay on `upload_files` with their reason and show on the case as failed files | Claude (agent) |
| 2026-11-27 | Checkpoint tables? | Created by `python -m lanyard_workflow.checkpoints setup` with admin rights, from `make migrate`, and granted to the workflow role; the worker never creates tables | Claude (agent) |
| 2026-11-27 | Fairness? | A Valkey sorted-set semaphore with leases per lane and client; over the cap a message is deferred round `<queue>.retry.1` without counting a failure (`BaseConsumer.defer`, py-common) | Claude (agent) |
| 2026-11-27 | Triage cases? | No client, so every coordinator sees them, with the candidate when it is known and the fitting placements in a `triage` event | Claude (agent) |
| 2026-11-27 | Urgency? | Calendar days against `urgent_window_working_days` until the working-day calendar (SPEC-18) | Claude (agent) |
| 2026-11-27 | Replies to our own emails? | `In-Reply-To` and `References` are matched against inbound Message-IDs and against `outbox.external_id`, which the action runner fills when it sends (SPEC-15) | Claude (agent) |
