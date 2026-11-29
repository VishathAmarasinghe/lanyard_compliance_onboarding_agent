# ADR-0046 · A live activity board from records written at the source, and a newest-first inbox

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | Architecture §18, Inbox order (adds an option, keeps the default) |

## Context and problem

Staff cannot see what Lanyard is doing while it does it. The case history shows a case's events once the case exists, but an email that never becomes a case (a duplicate, a rate-limited sender, an unreadable message, a failed intake) leaves only a log line, and the agent's work between "checking started" and "checking finished" is only in Langfuse, which coordinators cannot open. The owner wants a separate screen that shows every arrival and every piece of work Lanyard starts itself, live, through to the moment Lanyard hands it off (SPEC-29).

The Inbox sorts by urgency and time left (architecture §18). A new case with no start date and no deadline (a triage case, for example) sorts last, so the newest arrivals are the hardest to find.

## Decision drivers

- Show emails that never become a case, with the reason.
- Show the agent's steps as they happen, without showing document text, extracted values or model output.
- Each card is visible only to staff who may see its client; tenant isolation stays in the database.
- A card appears only if the work it describes committed.
- Leave the case history, the outbox and the agent untouched in behaviour.

## Considered options

1. **A dedicated activity record (`activity`, `activity_steps`) written where the work happens**, pushed live over the existing `/v1/stream` with its own NOTIFY channel.
2. Build the cards from `inbound_emails` and `case_events`, adding event types for agent steps.
3. Read the OpenTelemetry traces (Tempo) or Langfuse.

## Decision

Option 1.

- The API opens an `email` or `upload` card in the transaction that stores the email or upload, and finishes it as **not accepted** for a duplicate, a rate-limited sender, an unreadable email or a failed intake.
- The workflow adds steps in the transactions that do the work (scanned, matched, agent pass, decided) and finishes every running card of a case when the case's run pauses (the case is handed to a person, the candidate or the client, or ends). A resumed run (a review decision, a timer, a sign-off, a withdrawal) opens its own `recheck` or `timer` card. The action runner opens one `send` card per outbound action.
- The agent's tool calls are recorded by a workflow middleware on a short transaction of their own, so they show while the run is still going. A run that later fails leaves its tool steps, and its card ends Failed.
- Each write sends `pg_notify('lanyard_activity_changed', …)` with IDs only. The API sends `activity.changed` to the streams of users who may see the card.
- Visibility is a view, `api_activity`: `app.can_see_client(client_id)` as for cases, and a card with no case only for compliance leads and admins.
- Cards are a window, not a record: done cards are deleted `ACTIVITY_RETENTION_HOURS` (default 3) after they finish; cards still running after 24 hours are closed as stalled.

The Inbox keeps urgency as its default order and gains **Newest first**. In the urgency order, triage cases come first, because nothing else can happen on them until a person chooses the placement.

## Consequences

- Good: everything that arrives is visible, including what Lanyard refused; the agent is observable inside the app; the same client rule protects cards and cases.
- Good: no extra service; the board costs a few small writes per step.
- Bad: two more tables and a NOTIFY channel; writes in the API, the workflow worker, the scheduler and the action runner must stay in step with the board's vocabulary.
- Bad: tool steps are written outside the pass transaction, so a failed run's tool steps stay visible (the card says Failed).
- Neutral: Langfuse stays the place for prompts, model output and costs; the card links to the trace.

## More information

SPEC-29 (`docs/specs/phase-6-product/SPEC-29-live-activity.md`); architecture §8, §9, §17, §18, §20.
