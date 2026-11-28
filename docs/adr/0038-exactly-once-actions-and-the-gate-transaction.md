# ADR-0038 · One gate transaction, and exactly-once actions through a claim table

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

Architecture §8 says the gate decides, the state changes and the actions go to the outbox in the same transaction, and that a retry can never send twice. The outbox makes publishing exactly-once, but the action runner still calls outside systems (email, Slack, Google Sheets) that are not idempotent, and a worker can crash between the call and recording it. SPEC-09's graph also split the state change from the gate across nodes.

## Decision drivers

- A route never changes without its actions, and an action is never written without its route.
- An outside effect happens at most once; when we cannot know, a person decides.
- Duplicated or replayed messages are harmless.

## Considered options

1. The outcome nodes move the case and write actions after the gate node; the runner relies on the inbox alone.
2. The gate node decides, records the decision, moves the case and writes every action in one transaction; the runner claims each action in an `action_runs` row before acting.

## Decision

Option 2.

- **Gate.** `gate.apply` runs under the case's row lock: `decide` (pure), the `decisions` row (keyed by case and pass, with conditions, the gate's item statuses and every version used), the transition, then approvals (actions that need a person) and outbox rows (automatic actions), and deadline timers. The outcome nodes only confirm the state. A re-run finds its decision row and does nothing.
- **Runner.** Under a transaction-scoped advisory lock on the idempotency key: `succeeded` means nothing to do; `pending` or `failed` is claimed as `running` (committed) before the adapter runs; a row found `running` with nobody holding the lock means an earlier attempt may have acted, so the adapter reconciles (the spreadsheet searches its key column) or the action is marked `unknown` and dead-lettered. Success is recorded with the external ID, the sent email's Message-ID on its outbox row (thread matching), and a case event.
- Adapters say whether the outside world may have been touched: `NotPerformed` (safe to retry), a permanent error before any call (dead-lettered), anything else unknown.

## Consequences

- **Good:** a duplicated message sends one email; a timed-out sheet append leaves one row; no silent double sends.
- **Bad:** an email whose send timed out is never retried automatically: a person checks and resends. A new table (`action_runs`, migration 0007).

## Confirmation

`services/workflow/tests/test_actions_integration.py` (a duplicated message sends one email; an unknown outcome is dead-lettered, never resent; Gmail threading back to the case), `test_actions_units.py` (the sheet retry after a timeout, XLSX and Google), `test_agent_pipeline.py` (re-running a case writes nothing twice).

## Links

- `docs/architecture.md` §8, §15, §17, §19
- SPEC-15; ADR-008, ADR-018, ADR-031, ADR-033
