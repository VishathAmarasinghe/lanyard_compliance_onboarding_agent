# SPEC-27 · Demo and submission

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 5 · Ship | Not started | Simple · Must (scope P6) | `spec/27-demo-and-submission` |

## Goal

A reviewer can clone the repository, run the demo and understand every decision.

## Depends on

All earlier specs.

## Paths

`scripts/demo/`, `data/bad-day/`, `README.md`, `docs/adr/`, `exports/`.

Added in review: `Makefile` (demo targets, R27-1), `docs/recording-checklist.md` (R27-4), `config/clients/` and `data/policies/` (fourth client, R27-3, Could).

## Context to read

- `docs/architecture.md` §2 (Context and scope: the three acts and the bad day)
- `docs/architecture.md` §27 (Architecture decision records: the 30 decisions)
- `docs/product/prd.md` — "Key scenarios", "Release scope" and "Demo cut (72-hour build)", the video running order
- `docs/product/build-scope.md` — "Definition of done", "Alignment with the brief and the role"
- `docs/product/brief.md`

## Builds

- A demo seed and scripts that send each act's emails (`make demo-act1`, `make demo-act2`, `make demo-act3`).
- Bad-day inputs: the EICAR test file (generated), a corrupt PDF, an unsupported format and a document with hidden instructions.
- The README: the problem, an architecture diagram, how to run, how to evaluate, decisions, known limits.
- Decision records completed for all 30 decisions; graph exports and the tool manifest refreshed.
- A recording checklist covering the brief's three attachments, then the release tag.

## Acceptance

- [ ] A fresh clone runs `make up && make seed && make demo-act1` successfully.
- [ ] The README answers each judging criterion from the brief.
- [ ] The video walks through three different attachments end to end.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `chore(demo): add demo seed and act scripts` | `scripts/demo/` |
| 2 | `chore(demo): add bad-day inputs` | `data/bad-day/` |
| 3 | `docs: write README with architecture, setup and evaluation` | `README.md` |
| 4 | `docs(adr): complete decision records` | `docs/adr/` |
| 5 | `chore(release): refresh exports for v1.0.0` | `exports/` |

## Agent notes

The `v1.0.0` tag is made by you after the last commit, not by the agent.

## Review additions

**R27-1 · Every demo step has a command** (REVIEW G45, PRD video running order). Dates are recomputed from today on every run, so "starts in two weeks" and "starts Monday" stay true.

| Command | Does |
| --- | --- |
| `make demo-reset` | Clears cases and re-seeds with dates relative to today |
| `make demo-act1` | Kasun's one-PDF email to the compliance inbox, for Lumio |
| `make demo-twist` | `make seed SCENARIO=twist`, then the same PDF uploaded naming Kasun's Northbank placement, so matching is explicit, not ambiguous |
| `make demo-act2` | Priya's photos and offer; then `make demo-act2-reply` sends her reply with the share code on the same thread |
| `make demo-act3` | Orbit's roster from the delivery manager's address |
| `make demo-bad-day` | One email each: no attachment, corrupt PDF, password-protected PDF, unsupported format, ZIP, hidden instructions, EICAR (generated at run time) |
| `make demo-poya` | Moves Kasun's start date to the next Poya day and re-runs his case (SPEC-26) |

Lands in commits 1 and 2.

- [ ] Each command above runs on a fresh `make up && make seed` and ends in the route the PRD describes.

**R27-5 · Real emails for the recording** (PRD demo cut "Real inbox, real emails"; Gmail decided 2026-11-27). Every act command takes `DEMO_MODE=test` (the default: posts through the test adapter, no accounts needed) or `DEMO_MODE=real`. In `real` mode the act email is sent from the matching test Gmail account to the compliance mailbox, and the stack runs with `EMAIL_MODE=pull`, so the video shows a real email arriving. The test accounts are the addresses in `.env` (SPEC-03 R03-5). The twist and `demo-poya` stay manual uploads in both modes, because they name a placement. Lands in commit 1.

- [ ] `DEMO_MODE=real make demo-act1` delivers through Gmail and reaches the same route as test mode.

**R27-2 · README results and an honest scope split** (PRD "Demo cut", scope DoD). The README includes the SPEC-23 report's numbers (wrong-Ready, field accuracy clean vs messy, with vs. without knowledge, cross-client leakage, every security case blocked or flagged, cost per placement, straight-through rate per client), and states openly what is built in full, built simply, stubbed or out, with reasons. It also covers the scenario, key decisions (linking the ADRs), how to run, how to evaluate, how to extend (a client, a rule, a tool, an MCP connection), and known limits. Lands in commit 3.

- [ ] Every row of the brief's "What we're looking at" list has a README section that answers it.

**R27-3 · Fourth client live** (REVIEW G42, scope A1, Could; cut line 2). `config/clients/<new>/` plus `data/policies/<new>/`, then `make seed && make ingest-demo`; its evaluation cases pass before its automation switch is turned on. No code change. Rehearse it; record it only if time allows.

**R27-4 · Recording checklist** (PRD video running order, scope DoD). A `docs/recording-checklist.md` with the 8-step running order (problem and pitch; Act 1 and the twist; Act 2 with review and approval; Act 3; the bad-day clip; adding the public-holiday tool live; results; how it scales and what is next), the commands for each step, what must be on screen (the case record JSON with source, confidence and status; the cited rule; the trace), and the submission checks: public repository, clean history, video linked in the README, submitted at least 2 hours before the deadline. Lands in commit 3.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
