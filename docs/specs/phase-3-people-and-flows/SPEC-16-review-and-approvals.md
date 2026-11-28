# SPEC-16 · Review and approvals

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | Done | Simple (full behaviour) · Must (scope R10; never cut) | `spec/16-review-and-approvals` |

## Goal

Cases pause for a person's decision, and risky actions wait for approval, both resuming exactly once.

## Depends on

SPEC-15.

## Paths

`services/workflow/review/`, `apps/api/src/review/`.

## Context to read

- `docs/architecture.md` §10 (End-to-end data flows: flow 3, human review)
- `docs/architecture.md` §15 (Human-in-the-loop and escalations: both levels, interrupt rules, approval table, review screen principles, thresholds)
- `docs/architecture.md` §17 (Messaging: `case.review_decided`, expected case version)
- `docs/product/prd.md` — Functional requirements H (Review), "Human control, privacy and compliance", Act 2

## Builds

- A review node that calls `interrupt()` with a review packet (reasons, items, evidence references, degraded flag).
- A consumer of `case.review_decided` that resumes the thread with `Command(resume=decision)`.
- Approval interrupts in the act step for actions whose rule requires it.
- API: `POST /cases/{id}/review`, `GET /approvals`, `POST /approvals/{id}` (approve, edit or reject).
- Decisions stored in `reviews`; corrections saved as dataset candidates (and as Langfuse scores once SPEC-21 lands).

## Acceptance

- [x] Approve sends Lumio to Ready and Northbank to Client sign-off.
- [x] "Ask for more" moves the case to Waiting with a drafted email that waits for approval.
- [x] An edited email is sent once, with the edits.
- [x] A replayed decision message changes nothing; a re-run node repeats no side effect.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): pause cases for review with a review packet` | Review node |
| 2 | `feat(workflow): resume cases from review decisions` | Consumer, resume logic |
| 3 | `feat(workflow): require approval for outbound actions` | Act-step interrupts |
| 4 | `feat(api): add review and approval endpoints` | API routes |
| 5 | `feat(workflow): record corrections as dataset candidates` | Correction capture |

## Agent notes

Follow the LangGraph interrupt rules: no broad `try/except` around `interrupt()`, stable order, side effects after the interrupt.

## Review additions

**R16-1 · Record the UK right-to-work check** (REVIEW G21, PRD human control, Act 2). `POST /cases/{id}/rtw-check` (coordinator or compliance lead) stores the coordinator's result of the official online check (method, date, result, reference) in `rtw_checks` and in case history, then resumes the case for a fresh gate pass. Lanyard never performs the check. Lands in commits 2 and 4.

- [x] After Priya's share code arrives and the coordinator records a passing check, her case moves on to Client sign-off.

**R16-2 · Correct an extracted value** (REVIEW G22, PRD H29). `POST /cases/{id}/corrections` changes one field, stores old and new values with the reason in `field_corrections` and case history, re-runs the code checks that depend on the field and a gate pass without re-reading the documents. Lands in commits 2 and 4.

- [x] Correcting a misread date of birth clears the conflict reason and records the change with the reviewer's name.

**R16-3 · Triage and unknown documents** (PRD B6, edge cases). Review decisions `assign_placement` (the coordinator picks the placement for an unmatched or ambiguous email; the case then runs Checking) and `set_document_type` (the coordinator names an `unknown` document; it is re-read with that schema). Lands in commit 2.

- [x] A triage case for Kasun's two placements, assigned to Lumio, continues as his Lumio case.

**R16-4 · Batch approval of drafted requests** (REVIEW G23, C03, PRD H31, Act 3). `POST /approvals/batch` approves a list of pending approvals that are all candidate requests rendered from a template (not sign-off requests, not client-system writes). Each item is still previewed in the UI; each gets its own `approvals` status and audit entry; the batch counts as one coordinator touch in metrics. Per-reason case review is never batched. Lands in commit 4.

- [x] Batch-approving every drafted Orbit roster request sends each email exactly once; a batch that includes a sign-off request is refused.

**R16-5 · Withdraw, reject and close** (REVIEW G35, Arch §8). Review decision `withdraw` (candidate withdrew) and `reject` move the case to Closed with a reason; Client sign-off `reject` (SPEC-18) returns to Needs review. Lands in commit 2.

**R16-6 · Sampled audit of automatic approvals** (REVIEW G37, Arch §15, Should). A setting per client (Lumio 5%) puts a random sample of automatically Ready cases into an audit queue for a reviewer after the fact; it does not block Ready. The result is a measured wrong-Ready signal. Lands in commit 5, or cut if behind.

- [x] With the sample rate at 100%, every automatic Ready appears in the audit queue.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | How does a paused case resume exactly once? | The review node calls `interrupt()` with a packet of IDs, codes and plain words (never document values). The `workflow-decisions` consumer drops stale routing decisions by expected case version, records the decision in `reviews` in its own transaction, then resumes the thread with a signal that carries only IDs (`CaseRunner.deliver`); the node applies it keyed, so a redelivery or a re-run repeats nothing | Agent |
| 2026-11-27 | Where do action approvals live: a graph interrupt per action, or a table? | A pending `approvals` row written by the act step (the gate or a person's route) in the same transaction as the route; `DecideApproval` releases, edits or refuses it under its row lock. A case never blocks on an email, and many approvals can wait at once (architecture §15: an approval request from the act step) | Agent |
| 2026-11-27 | Which facts are never stale? | Right-to-work checks, corrections and approval decisions apply whatever the case version (they record facts); review routes and assignments are checked against the expected version | Agent |
| 2026-11-27 | An edited email | Recipients cannot change (scope P7); the edit replaces subject and body, the draft and the edit are both kept, and the edited version goes to the outbox once | Agent |
| 2026-11-27 | Corrections | `POST /cases/{id}/corrections` re-runs the code checks that depend on the field and a gate pass without re-reading documents; old and new values and the reason go to `field_corrections` and history; every correction and decision is also a dataset candidate (masked) for SPEC-23 | Agent |
| 2026-11-27 | What may be batch-approved? | Only pending `send_email` approvals rendered from a template and marked batchable (candidate requests and reminders); sign-off requests, client hand-offs and client-system writes are refused by the API (422) and cannot be selected in the UI. Each item keeps its own approval status and audit entry; the batch is one `approval.batch` audit entry (one coordinator touch) | Agent |
| 2026-11-27 | R16-6 sampled audit | Built: `audit_sample_rate` per client (Lumio 0.05); a sampled automatic Ready gets an `audit_samples` row; `/audit-samples` lists them and takes a verdict. It never blocks Ready | Agent |
| 2026-11-28 | MCP write tools and `HumanInTheLoopMiddleware` | The agent is never given MCP tools (rule 8: the agent never calls write tools); `update_client_system` runs as an outbox action with its own approval rule, so the middleware has nothing to guard. Recorded for SPEC-19 R19-3 | Agent |
