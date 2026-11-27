# SPEC-26 · Live extension: `check_public_holiday`

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 5 · Ship | Not started | Full · Must (never cut: the live tool extension) | `spec/26-check-public-holiday` |

## Goal

Show how a new tool is added: one small module, its tests and one evaluation case.

## Depends on

SPEC-18, SPEC-23.

## Paths

`tools/check_public_holiday/`, `eval/datasets/`.

Added in review: `docs/extending.md` (R26-4), `exports/` (tool manifest refresh, R26-2).

## Context to read

- `docs/architecture.md` §19 (Extensibility: "Add a tool: `check_public_holiday`", the decorator example and steps)
- `docs/architecture.md` §9 (Agent design: tool registry)
- `docs/product/prd.md` — "Extra — a new tool, live"
- `docs/product/build-scope.md` — "Adding a tool, live", rehearsed backup tools

## Builds

- The tool from architecture section 19, built on the calendar module from SPEC-18, registered with risk `read` and no approval.
- Tests on known Poya dates; one trajectory case whose start date falls after a Poya day.
- Enabled for Lumio and Orbit in the Tools admin screen.

## Acceptance

- [ ] The agent calls the tool when the start date is near a Poya day.
- [ ] The new evaluation case passes.
- [ ] The whole change is one module, its tests and one dataset entry.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(agent): add check_public_holiday tool` | Tool module |
| 2 | `test(agent): add Poya-day tests and an evaluation case` | Tests, dataset entry |

## Agent notes

This spec is kept separate on purpose: its two small commits are what the demo shows as "extending the agent".

## Review additions

**R26-1 · The tool must change a decision** (REVIEW C17, PRD "Extra — a new tool, live"). The architecture's tool counts working days before a start date (urgency); the PRD's demo needs it to flag a start date that falls **on** a Poya day and suggest the next working day. Both come from the same output: `HolidayResult` returns `working_days_until`, `is_holiday`, `holiday_name` and `next_working_day`. The tool description tells the agent to raise reason `START_DATE_ON_HOLIDAY` (citing the tool result) when `is_holiday` is true, so the gate sends the case to Needs review. No gate or prompt change: the reason is a cited code check like any other. Lands in commit 1.

- [ ] Kasun's case, re-run with a start date on a known Poya day, goes from Ready to Needs review with "start date falls on <Poya name>; next working day <date>".
- [ ] The module (decorator, input and output models, function) stays under about 30 lines, with no change to the agent core (scope "Adding a tool, live").

**R26-2 · Enablement is configuration, not code** (scope A8). Enabling the tool for Lumio and Orbit happens in the Tools admin screen (SPEC-20) or their `settings.yaml`, not in this diff. The tool appears in the trace and in the tool manifest; if SPEC-19 R19-5 was built, it also appears in the Lanyard MCP server's tool list. Lands in commit 2 (manifest refresh only).

- [ ] With the tool disabled for Lumio, the same re-run stays Ready.

**R26-3 · Re-running a case for the demo.** The re-run uses the existing reopen path (SPEC-20 R20-5) or `make demo-poya` (SPEC-27), which moves Kasun's start date to the next Poya day and starts a new Checking pass. Nothing in this spec adds a new path.

**R26-4 · Rehearsed backup tools** (scope "Ready for 'add a tool' in the interview"). Not built here: a bank branch-code lookup (a check, using `data/reference/lk-bank-branches.csv` from SPEC-12) and booking a day-one induction slot (an action through an `ActionAdapter`). Write a short note in `docs/extending.md` for each: inputs, outputs, risk, approval, the files it would touch. Lands in commit 2.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
