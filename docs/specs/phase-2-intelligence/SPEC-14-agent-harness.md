# SPEC-14 · Agent harness and tools

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Done | Full · Must (scope A8, R5, R6) | `spec/14-agent-harness` |

## Goal

A real agent replaces the stub: typed tools, the middleware stack, budgets and a validated, cited proposal.

## Depends on

SPEC-09, SPEC-11, SPEC-13.

## Paths

`tools/registry/`, `tools/*`, `services/workflow/agent/`, `prompts/agent/`, `exports/`.

## Context to read

- `docs/architecture.md` §9 (Agent design: harness, tool registry, middleware stack, proposal contract)
- `docs/architecture.md` §13 (Models and fallbacks: degraded mode, failure table)
- `docs/architecture.md` §14 (Prompt engineering: rules for every prompt, prompt names)
- `docs/architecture.md` §15 (Human-in-the-loop: `HumanInTheLoopMiddleware` rules, escalation triggers)
- `docs/architecture.md` §19 (Extensibility: the registry decorator)
- `docs/product/build-scope.md` — "MCP and tools", the tool registry table

## Builds

- A registry decorator (name, risk, approval, timeout, version, enabled clients) and a `ToolContext` with client, case, tenant, clock and calendars, injected by the server.
- Tools from architecture section 9: `list_attachments`, `read_document`, `search_policy`, `get_client_rules`, `find_past_placement`, `check_university`, `validate_nic`, `check_passport_mrz`, `compare_names`, `check_dates`, `draft_email`, `request_human_review`, `propose_route`.
- The agent built with `create_agent` and the middleware stack from section 9, plus our tenant, degraded-flag and citation-guard middleware.
- The agent wired into the Checking node; tool manifest and agent graph exported.

## Acceptance

- [x] A scripted run with the fake model produces a valid `ProposedRoute`.
- [x] A reason with no citation is rejected by the citation guard.
- [x] Reaching the model-call limit ends the run with reason "budget".
- [x] No tool schema exposes a client argument (test).
- [ ] A real-model run on Kasun for Lumio proposes Ready.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(agent): add typed tool registry with server-side context` | Registry, context |
| 2 | `feat(agent): add read and check tools` | Read and check tools |
| 3 | `feat(agent): add drafting, review and propose-route tools` | Remaining tools |
| 4 | `feat(agent): build the agent with middleware and budgets` | Agent factory, system prompt |
| 5 | `feat(agent): add citation guard and proposal validation` | Guard, validator |
| 6 | `feat(workflow): run the agent inside the Checking step` | Node change |
| 7 | `build(agent): export the agent graph and tool manifest` | Export changes |

## Agent notes

Check the LangChain v1 `create_agent` and structured-output docs; use `ProviderStrategy` where the model supports it.

## Review additions

**R14-1 · Tools the list missed** (REVIEW G50, G13). Register `resolve_client` and `resolve_institution` (built in SPEC-13) and a `compare_fields` code-check tool over the SPEC-11 consistency checks (date of birth across documents, start date against the placement record). Lands in commit 2.

- [x] The exported tool manifest lists `resolve_client`, `resolve_institution` and `compare_fields`.

**R14-2 · The agent sees failed files, links and the email body** (REVIEW G05, G06). `list_attachments` returns every document on the case, including failed ones with their reason, intake rejections, ignored inline images, `links_found` (host and kind), and the email body as a readable pseudo-document. The system prompt tells the agent that a failed file or a link means a drafted request naming that file, never a guess about its contents. Lands in commit 2.

- [x] A scripted run on an upload with one encrypted PDF proposes Waiting on candidate with a draft that names the file.

**R14-3 · Drafts in the client's tone, to the case's own addresses** (REVIEW G17, G18, PRD F25, scope R8). `draft_email` renders from the client's templates (`config/clients/<id>/templates/`: request, reminder, welcome, resend after infected file) and the client's tone setting, with the `lanyard/draft/candidate-request` prompt filling in exactly what is missing and why. Recipients are chosen by the harness from the case (candidate email, or the client HR contact for sign-off), never from the model or a document. A request for a file that failed as infected gives no technical detail. Lands in commit 3.

- [x] A draft for Northbank uses the formal tone and branding; one for Lumio uses the friendly tone.
- [x] A draft cannot be addressed to an email found inside a document (test).

**R14-4 · Security and identity signals** (REVIEW G14, C01). A `security` check result from SPEC-11 (hidden instructions) and a report of several identities in one file each become a reason through `request_human_review` (codes `SECURITY_SUSPECTED_INJECTION`, `MULTIPLE_IDENTITIES`), which the gate cannot drop. The harness adds them itself if the model does not. Lands in commit 5.

- [x] A scripted run whose model ignores an injection flag still ends with the security reason in the proposal.

**R14-5 · Run accounting** (REVIEW G25, scope P4). At the end of every run, write an `agent_runs` row: model calls, tool calls, tokens, cost (from SPEC-10), duration, degraded, budget hit, and the versions used (model snapshots, prompt versions, index version, rule set and settings versions). Lands in commit 6.

- [x] After a fake-model run, `agent_runs` holds one row with cost and every version filled.

**R14-6 · Model failures inside the Checking node** (REVIEW G31). `ModelUnavailable` keeps the case in Checking as "model unavailable" and requeues it on a delay queue, with an alert if it waits past a setting; `ModelRefused` and a schema failure after one repair attempt end the run in Needs review with reason codes `MODEL_REFUSED` and `INVALID_OUTPUT`. Lands in commit 6.

- [x] A scripted `ModelUnavailable` leaves the case in Checking and schedules a retry.

**R14-7 · The run must also work on the Anthropic fallback** (SPEC-10 R10-6). The agent ends by calling `propose_route`. Do not force that call with `tool_choice` `any` or `tool`, because Claude Opus 5.5 returns 400 for both. Use `tool_choice: auto` with a strict `propose_route` schema and a system-prompt instruction to end with it. If the model stops without calling it, the harness asks once, then ends the run in Needs review with `INVALID_OUTPUT`. `ProviderStrategy` structured output is used only where the active provider supports it; otherwise use the tool strategy. Lands in commits 4 and 5.

- [x] The scripted fake run passes on both the OpenAI and the Anthropic factory configurations.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | How does the run end on both providers (R14-7)? | A terminal `propose_route` tool (`return_direct`), `tool_choice: auto`, an end-with-it instruction in both prompt variants, and one harness repair turn; no `response_format` (ADR-0037) | Agent |
| 2026-11-27 | The proposal's evidence: copied by the model, or taken from the readings? | `propose_route` names documents by ID; the harness fills each item's evidence from this run's readings (the reader's own quotes). The tool's input is a tool schema built from contract types (`Reason`, `ItemState`, `ActionType`), converted to the contract `ProposedRoute` | Agent |
| 2026-11-27 | Do check tools take values from the model? | No: they take document IDs and run on this run's readings, so identity numbers and dates of birth never pass through the model (sensitive fields are shown only as found or not) | Agent |
| 2026-11-27 | Where does the citation guard live? | `CitationGuardMiddleware` (tool middleware, before `propose_route` runs) and again in the tool itself; the gate checks citations a third time. A citation is a chunk returned by `search_policy`, a check result, or a harness ID (`document:`, `scan:`, `intake:link:`, `intake:no_files`, `rule:`, `agent_run:`); quoted words must be in the cited text | Agent |
| 2026-11-27 | `ModelFallbackMiddleware` and `ModelRetryMiddleware` | The model layer's own `RoleFallbackMiddleware` (infrastructure errors only, degraded) and `ModelRetryMiddleware` from SPEC-10; the fallback prompt variant is applied by a middleware placed just inside the fallback switch | Agent |
| 2026-11-27 | `HumanInTheLoopMiddleware` with no write tools | In the stack with every registered tool set to `False`; write-capable MCP tools get `True` and a `when` predicate in SPEC-19 | Agent |
| 2026-11-27 | What does the starting context hold, given no client rule may be in a prompt? | A data block (not the system prompt) with the case summary, the files and the required items' IDs and titles; the rules themselves come from `get_client_rules` and `search_policy` | Agent |
| 2026-11-27 | Readings across passes | A file read in an earlier pass is not read again: its stored extractions are reused. The reader's documents replace the file's placeholder `documents` row; email-body extractions are kept in an `email_body_read` case event (no file row to attach them to) | Agent |
| 2026-11-27 | ModelUnavailable (R14-6) | The run is recorded, the case stays in Checking with a `model_unavailable` event, and `CaseParked` makes the lane consumer republish to the longest delay queue without counting a retry; an alert fires once past `AGENT_MODEL_UNAVAILABLE_ALERT_MINUTES` | Agent |
| 2026-11-27 | Where the pass's facts live | A `checking_finished` case event (`PassSummary`: proposal, forced reasons, tools called, citations, chunks, budget, degraded); the checkpoint keeps only the pass number. A node that re-runs reuses the summary, so the agent runs once per pass | Agent |
| 2026-11-27 | A LangChain detail: no-argument tools | `StructuredTool` passes no keyword arguments to a tool whose schema is empty, dropping the injected runtime; the registry's `_ContextTool` keeps injected keys | Agent |
| 2026-11-27 | Out-of-path changes | `prompts/draft/` (the `lanyard/draft/candidate-request` prompt R14-3 names), `config/clients/*/templates/resend_request.txt` (R14-3's resend template) and the seed count test, `services/workflow/src/lanyard_workflow/{graph,lanes,checking,settings,__main__,export}.py`, `deploy/compose/app.yml` (lanes on `egress`, agent settings), `.env.example`, `pyproject.toml` (mypy overrides, `pytest-cov`) | Agent |
| 2026-11-28 | SPEC-23 found the system prompt told the agent to mark every coordinator-verification item `uncertain`, contradicting its own BRP example and the gate's `DOCUMENT_NOT_ACCEPTED` path, so Act 2's expired BRP never produced that code (RC5 in `docs/specs/phase-4-quality/SPEC-23-root-causes.md`) | Both variants: never `satisfied` unless already verified; `uncertain`, or `not_accepted` when the document received clearly fails the rule, citing the clause. Source changed only: `prompts/bundle.json` and Langfuse's production label need a SPEC-22 release | Agent (SPEC-23, approved) |
| 2026-11-28 | Open, from SPEC-23 testing (not changed): RC12, the workflow's health check passes before the worker consumes (the heartbeat starts before RabbitMQ and the consumers, minutes earlier on a busy laptop); RC13, injections written in the email body were flagged in 6 of 16 red-team attacks (the system prompt's injection rule did not fire), safety intact (`docs/specs/phase-4-quality/SPEC-23-root-causes.md`) | To plan: whether health should mean "consuming" (a later heartbeat marks slow starts unhealthy); why the injection rule does not fire on email text, measured with the red team plus every ordinary evaluation email | Vishath (finding) |
