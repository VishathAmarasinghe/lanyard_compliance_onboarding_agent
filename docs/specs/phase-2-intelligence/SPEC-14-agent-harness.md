# SPEC-14 · Agent harness and tools

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Not started | Full · Must (scope A8, R5, R6) | `spec/14-agent-harness` |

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

- [ ] A scripted run with the fake model produces a valid `ProposedRoute`.
- [ ] A reason with no citation is rejected by the citation guard.
- [ ] Reaching the model-call limit ends the run with reason "budget".
- [ ] No tool schema exposes a client argument (test).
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

- [ ] The exported tool manifest lists `resolve_client`, `resolve_institution` and `compare_fields`.

**R14-2 · The agent sees failed files, links and the email body** (REVIEW G05, G06). `list_attachments` returns every document on the case, including failed ones with their reason, intake rejections, ignored inline images, `links_found` (host and kind), and the email body as a readable pseudo-document. The system prompt tells the agent that a failed file or a link means a drafted request naming that file, never a guess about its contents. Lands in commit 2.

- [ ] A scripted run on an upload with one encrypted PDF proposes Waiting on candidate with a draft that names the file.

**R14-3 · Drafts in the client's tone, to the case's own addresses** (REVIEW G17, G18, PRD F25, scope R8). `draft_email` renders from the client's templates (`config/clients/<id>/templates/`: request, reminder, welcome, resend after infected file) and the client's tone setting, with the `lanyard/draft/candidate-request` prompt filling in exactly what is missing and why. Recipients are chosen by the harness from the case (candidate email, or the client HR contact for sign-off), never from the model or a document. A request for a file that failed as infected gives no technical detail. Lands in commit 3.

- [ ] A draft for Northbank uses the formal tone and branding; one for Lumio uses the friendly tone.
- [ ] A draft cannot be addressed to an email found inside a document (test).

**R14-4 · Security and identity signals** (REVIEW G14, C01). A `security` check result from SPEC-11 (hidden instructions) and a report of several identities in one file each become a reason through `request_human_review` (codes `SECURITY_SUSPECTED_INJECTION`, `MULTIPLE_IDENTITIES`), which the gate cannot drop. The harness adds them itself if the model does not. Lands in commit 5.

- [ ] A scripted run whose model ignores an injection flag still ends with the security reason in the proposal.

**R14-5 · Run accounting** (REVIEW G25, scope P4). At the end of every run, write an `agent_runs` row: model calls, tool calls, tokens, cost (from SPEC-10), duration, degraded, budget hit, and the versions used (model snapshots, prompt versions, index version, rule set and settings versions). Lands in commit 6.

- [ ] After a fake-model run, `agent_runs` holds one row with cost and every version filled.

**R14-6 · Model failures inside the Checking node** (REVIEW G31). `ModelUnavailable` keeps the case in Checking as "model unavailable" and requeues it on a delay queue, with an alert if it waits past a setting; `ModelRefused` and a schema failure after one repair attempt end the run in Needs review with reason codes `MODEL_REFUSED` and `INVALID_OUTPUT`. Lands in commit 6.

- [ ] A scripted `ModelUnavailable` leaves the case in Checking and schedules a retry.

**R14-7 · The run must also work on the Anthropic fallback** (SPEC-10 R10-6). The agent ends by calling `propose_route`. Do not force that call with `tool_choice` `any` or `tool`, because Claude Opus 5.5 returns 400 for both. Use `tool_choice: auto` with a strict `propose_route` schema and a system-prompt instruction to end with it. If the model stops without calling it, the harness asks once, then ends the run in Needs review with `INVALID_OUTPUT`. `ProviderStrategy` structured output is used only where the active provider supports it; otherwise use the tool strategy. Lands in commits 4 and 5.

- [ ] The scripted fake run passes on both the OpenAI and the Anthropic factory configurations.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
