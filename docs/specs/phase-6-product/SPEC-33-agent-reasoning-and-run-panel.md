# SPEC-33 · The agent thinks out loud: ReAct habits, a saved run trail, and how it is shown

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built (uncommitted), tests deferred | Full · Should | `spec/33-agent-reasoning` |

## Goal

The case agent works as a real ReAct agent: it plans, reads each result, decides what to do next and checks itself before it proposes. Every run's trail is **saved**, whether or not anyone is watching:
- its thoughts
- each tool step
- the required-items checklist, ticked by code
- the proposal
- the gate's verdict

Staff see the trail as the agent thinking and acting in two places:
- live on the **Live** board
- in a new **Agent steps** tab on the case page, next to Values and Checklist

## Why

The agent already runs a ReAct loop (LangChain `create_agent`, model → tools → observation → model) on reasoning models (`gpt-6.1-sol`, Claude Opus 5.5 as fallback). To the owner and to staff it still looks like a pipeline, and the traces show why.

**What the traces show** (local Langfuse, 2026-11-29; the latest agent run, trace `034898c5…`):
- 7 model calls in 54 s.
  - The third model call fired 3 `read_document` and 5 `search_policy` at once.
  - The fifth fired `validate_nic`, `check_dates`, `compare_names`, `compare_fields` and `resolve_client` at once.
- Across the 151 agent runs stored, `find_past_placement` was called 9 times and `resolve_institution` never.

The model follows the prompt's fixed order in large batches, with no visible reasoning between them.

**Why that happens:**

1. **Nothing the model thinks is kept anywhere.**
   - `py_common.llm.factory` calls OpenAI through Chat Completions with `reasoning_effort` only, which returns no reasoning.
   - Langfuse holds no model text at all: the collector sends Langfuse our own GenAI spans, which carry no content, and the LangChain callback's content spans go to Tempo only (`deploy/otel/collector.yaml`, `filter/langfuse`). Of 1,644 stored generations, 12 have any output.
   - The Live board shows only tool names (ADR-0046: "no prompts or model output").
2. **The prompt is a script.** "How to work" in `prompts/agent/system.yaml` lists six steps in a fixed order, and "Do not answer in plain text" discourages visible text between tool calls.
3. **The branching tools are not in the steps.** `find_past_placement`, `resolve_client` and `resolve_institution` are used only when the model picks them from their descriptions.

**What the owner asked for (2026-11-29):**
- an agent that at each decision asks itself "is this the right decision, is this enough"
- the trail saved, because Lanyard works when nobody is watching
- the trail shown as thinking and acting, both live on the Live board and on the case page as a tab beside Values and Checklist
- the implementation checked against the LangChain docs and the Langfuse traces

Loopwix's *Build with AI* builder agent is the reference for the habits and the look.

## Depends on

SPEC-10 (model layer), SPEC-14 (agent harness), SPEC-17 (case page), SPEC-21 (observability), SPEC-22 (prompt releases), SPEC-23 (evaluation), SPEC-29 (Live board, stream pattern), SPEC-31 (knowledge test agent's "What I did" trail, ADR-0048).

## Paths

- `packages/contracts/` (run event shapes, `make gen` outputs)
- `packages/db/src/lanyard_db/migrations/` (the next free migration: 0020 if SPEC-32's 0019 lands first) and `packages/db/tests/`
- `packages/py-common/src/py_common/llm/` (`config.py`, `factory.py`, usage and ledger where the Responses API changes the message shape), `packages/py-common/src/py_common/telemetry/` (the thought on the generation span) and their tests
- `config/models.yaml` (agent role only)
- `prompts/agent/system.yaml`, `prompts/examples/agent-system.yaml`, `prompts/bundle.json` (regenerated)
- `services/workflow/src/lanyard_workflow/agent/` (new `events.py`, `checklist.py`; `harness.py`, `middleware.py`), `services/workflow/src/lanyard_workflow/{checking,gate,retention}/` (the gate verdict event, purge with the case)
- `apps/api/src/agent-runs/` (new), `apps/api/src/activity/` (the card's run ID), `apps/api/src/stream/`, `apps/api/src/{app,config}.ts`, `apps/api/src/db/schema.generated.ts`
- `apps/web/src/components/agent-run/` (new, the shared trail), `apps/web/src/components/ai/` (reasoning, task, plan, queue), `apps/web/src/app/(app)/cases/[id]/` (the Agent steps tab), `apps/web/src/app/(app)/live/` (the trail on agent cards), `apps/web/src/lib/api/client.ts`, `apps/web/src/hooks/`
- `eval/` (report only: the prompt comparison; no change to the gates)
- `.env.example`, `deploy/compose/app.yml`
- docs: this spec, ADR-0052, `docs/adr/README.md`, `docs/specs/README.md`

## Context to read

- `docs/architecture.md` §9 (agent design, harness, middleware), §13 (models and fallbacks), §14 (prompt engineering and versioning), §16 (data, retention), §18 (frontend and API, `/v1/stream`), §20 (security: injection, roles), §23 (observability: what reaches Langfuse)
- ADR-0037 (terminal `propose_route`, citation guard, one repair), ADR-0046 (Live board; this spec makes an exception to its "no model output" rule for the agent trail), ADR-0048 (the knowledge test agent's step trail, the closest pattern already in Lanyard)
- Current code:
  - `services/workflow/src/lanyard_workflow/agent/{harness,middleware,prompts}.py`
  - `tools/agent_tools/src/lanyard_agent_tools/recorder.py`
  - `services/workflow/src/lanyard_workflow/knowledge_chat/store.py` (steps on short transactions with `pg_notify`)
  - `packages/py-common/src/py_common/llm/factory.py`, `packages/py-common/src/py_common/telemetry/{langfuse,genai}.py`
  - `deploy/otel/collector.yaml`
  - `apps/web/src/app/(app)/cases/[id]/case-view.tsx` (tabs: Values, Checklist, Reasons, History, Versions and cost)
  - `apps/web/src/app/(app)/live/`
  - `apps/web/src/components/ai/chain-of-thought.tsx`, `apps/web/src/app/(app)/admin/knowledge/knowledge-test-drawer.tsx`
- **Loopwix**, the reference (`/Users/vishathamarasinghe/Documents/Codings/AI Agents/loopwix/`):
  - `loopwix-ai-workflow-builder.md` §5 ("This is ReAct, not a scripted pipeline"), §6, §7.6 ("How you work (ReAct habits)"), §8 (layout), §11 (one stream, typed events)
  - `loopwix-backend/packages/prompts/models.yaml` (`use_responses_api: true`, `reasoning_summary: auto`)
  - `loopwix-backend/packages/database/prisma/schema.prisma` (`BuildEventType.reasoning` saved so a reopened session keeps its thoughts; `showThinkingProcess` enforced on the server)
  - `loopwix-backend/services/ai-engine/lib/{message_text,status_labels}.py` (reasoning blocks kept out of plain text)
  - `loopwix-frontend/dashboard/src/components/workflows/designer/build-chat-panel.tsx` (`describeToolCall`, `SILENT_TOOL_NAMES`, "Thinking… / Thought briefly" bubbles, grouped "N updates" blocks)
  - `loopwix-frontend/dashboard/src/components/ai/{reasoning,task,plan,queue}.tsx`

### Checked against the pinned libraries (2026-11-29)

Read from the installed sources (rule 6). Re-read before writing each commit.

| Library | What was checked | What it means here |
| --- | --- | --- |
| `langchain-openai` 1.8.5 | `use_responses_api`; `reasoning={"effort": …, "summary": "auto" \| "concise" \| "detailed"}`; `store` (defaults to **True** on the Responses API); `include=["reasoning.encrypted_content"]`; `output_version` defaults to `"responses/v1"`, which puts reasoning summaries in `AIMessage.content` as `{"type": "reasoning", "summary": [{"text": …}]}` | Set the effort **inside** `reasoning`: `reasoning_effort` is folded into `reasoning` only when `reasoning` is absent. Set `store=False` explicitly. |
| `langchain-openai` 1.8.5, request building | With `store=False`, earlier reasoning items are dropped from the next request unless they carry `encrypted_content` | `include=["reasoning.encrypted_content"]` is required with `store=False`, or the model loses its reasoning between the run's turns |
| `langchain-core` 1.8.5 | `AIMessage.content_blocks` translates provider blocks into the standard `{"type": "reasoning", "reasoning": text}`. The Anthropic translator maps `thinking` blocks to it | One extractor for both providers: read `content_blocks`, never provider-specific shapes |
| `langchain-anthropic` 1.7.13 | When `effort` is set and `thinking` is not, it sends `thinking={"type": "adaptive", "display": "summarized"}` for Opus 5.5. The default display is `"omitted"`, and thinking cannot be turned off on Opus 5.5 | The factory already passes `effort`, so the fallback already returns summarised thinking. Never set `thinking` explicitly (that would drop `display`) |
| `langchain` 1.5.2 middleware | `awrap_model_call(request, handler)` returns a `ModelResponse` (`.result: list[BaseMessage]`), an `AIMessage` or an `ExtendedModelResponse`; `awrap_tool_call(request, handler)` returns a `ToolMessage` or `Command` | The event middleware must handle all three model return shapes. Inner middleware (the model layer's) may return a bare `AIMessage` |
| Langfuse v4 (local, events-only mode) | `/api/public/traces` and `/observations` are not served; traces arrive over OTLP only. The collector's `filter/langfuse` keeps only spans with `gen_ai.operation.name` or `langfuse.observation.type`, and those carry no message content | Thoughts reach Langfuse only if we put them, masked, on our own `chat` generation span (build 4). The collector's redaction then masks them a second time |

## What it does

### 1. The agent's habits (the prompt)

`lanyard/agent/system` gets a new version. The **hard constraints stay word for word**. The rest changes in three ways.

**"How to work" becomes a goal plus habits, not a numbered order.** Following Loopwix §7.6:
- The goal: before proposing, every required item is decided, with evidence and a cited clause or check.
- The habits:
  - Start with `list_attachments` and `get_client_rules`, then make a short plan: which document should cover which item, and what is already missing.
  - After each result, decide what it means and what to do next. Don't run a fixed list.
  - Batch only calls that don't depend on each other.
  - When something is surprising, find out why before deciding:
    - an unreadable field → is another document covering it?
    - names disagree → `compare_names`, then `find_past_placement` if it may be a returning candidate
    - a signed form names a company → `resolve_client`
    - an unknown university → `resolve_institution`
  - The checks an item names (`validate_nic`, `check_passport_mrz`, `check_dates`, `check_university`, `compare_fields`) are still required, and the gate and the evaluation still check that they ran.

**Short notes at decision points.** The agent writes one or two plain sentences next to its tool calls at four moments:
- the plan
- what a surprising result means
- whether the evidence for an item is enough
- the final check

It does not write a note on every call. "Do not answer in plain text" becomes "Never end with a text answer; the run ends only with `propose_route`." Notes are not reasons: anything a reviewer must rely on still goes into `propose_route` with citations.

**A self-check before `propose_route`.** The agent asks itself:
- Is every `requirement_id` decided?
- Does each `satisfied` rest on a reading and a check, not on belief?
- Is anything `uncertain` that I am calling `satisfied`?
- Is the route the safest one the evidence allows?
- Does each reason cite an ID from this run?

The citation guard and the gate still enforce this in code. The self-check is there to cut rejected proposals and repairs.

The fallback variant gets the same changes in its shorter wording. The example pool gains one branching example: a name mismatch that `compare_names` passes as initials, and one that goes to review. Its IDs are not in `eval/datasets/` (the SPEC-22 rule).

### 2. Real reasoning from the model

- **OpenAI**, agent role only. `config/models.yaml` gains `use_responses_api: true`, `reasoning_summary: auto` and `store: false` on the agent role's primary. The factory builds:

  ```python
  ChatOpenAI(
      use_responses_api=True,
      reasoning={"effort": "medium", "summary": "auto"},
      store=False,
      include=["reasoning.encrypted_content"],
  )
  ```

  It no longer passes `reasoning_effort` for this role. OpenAI keeps nothing, and the encrypted reasoning carries the model's thinking across the run's turns.
- **Anthropic**, fallback. No change. With `effort` set, `langchain-anthropic` already asks for summarised adaptive thinking.
- **Reader and utility roles stay on Chat Completions.** The knowledge test agent (ADR-0048) uses the agent role's model layer, so it gets the same settings. Its own trail is unchanged.
- **Existing behaviour must hold:** token and cost accounting (`RunLedger`; the Responses API reports reasoning tokens inside output tokens), refusal detection, the fallback switch, prompt caching, and `propose_route` parsing. Every reader of `AIMessage.content` must cope with a list of blocks (Loopwix `message_text.py`).

### 3. The saved run trail

Every agent run writes an ordered list of **events** to `agent_run_events`:
- in every checking pass: email, upload, re-check, timer, decision
- whether or not anyone is watching
- whatever the display setting

The trail is part of the case's record of how it was checked, and it is the only place the thoughts are kept.

| Kind | Written when | Holds |
| --- | --- | --- |
| `plan` | The first note of the run | The note, masked |
| `thought` | A model response carries reasoning (`content_blocks` of type `reasoning`) | The text, masked, ≤ `AGENT_THOUGHT_MAX_CHARS` |
| `note` | A model response carries text next to its tool calls | The note, masked |
| `tool` | A tool call starts (written) and ends (the same row, updated) | Tool name, a templated label ("Reading passport", "Searching policy: police clearance age limit"), the batch it came in (the model call's seq), outcome category (ok, warning, failed, no_rule_found), duration, the IDs it produced (`chunk_id`, `check_id`, `draft_id`). Never the raw result |
| `checklist` | A reading, check or policy search touches a requirement | `requirement_id` and its state (not started, looking, evidence found, problem found), from code (below) |
| `rejected` | The citation guard rejects a proposal | The problems, as the guard wrote them |
| `repair` | The harness asks again (ADR-0037) | Fixed text |
| `proposal` | `propose_route` is accepted | Route, item statuses, reasons with citations |
| `gate` | The gate decides | Final route, kept or made safer, and the conditions that made it safer |
| `end` | The run ends | Outcome (proposed, budget, invalid_output, model_refused, model_unavailable), model calls, tool calls, cost, degraded, fallback used |

- **Masking at the source (rule 12):** every `thought`, `note` and `plan` passes through `py_common.masking` before it is stored. Identity numbers and dates of birth are already hidden from the agent, but names, emails and phone numbers are not.
- **Model text is untrusted (rule 14).** A note can quote a document, so it is stored and shown as plain text:
  - no Markdown
  - no links: URLs are written as text with the scheme removed
  - labelled *"The agent's own words. It may quote documents."*
- **The checklist comes from code, not from the model.** `agent/checklist.py` works out each requirement's live state from the `RunRecorder`:
  - readings of an accepted document type
  - the checks the requirement names, and their outcomes
  - a retrieved clause for it

  The model's statuses appear only in the `proposal` event, and the final ticks come from the `gate` event. This is Loopwix's "canvas progress is inferred, not reported by the LLM".
- **Writes:** each event is written on its own short transaction with `pg_notify('lanyard_agent_run_changed', …)` (IDs only), as in `knowledge_chat/store.py`. Events show while the run goes on. A run that fails later keeps its events, and its `end` event says how it ended.
  - A failed event write is logged and counted (`lanyard_agent_run_events_failed_total`), and the run carries on. The trail never changes the run's result.
- **Caps:** at most `AGENT_RUN_EVENTS_MAX` events per run (default 400). Then one truncation event is written and the run carries on.
- **Retention:** the trail lives as long as the case's agent runs and is deleted with them by the retention job (architecture §16). It is not tied to the Live board's 3-hour window.
- **Langfuse:** each `thought` and `note`, masked, is also set as the output of our own `chat` generation span (`langfuse.observation.output`), so the trace shows the thinking beside the model call. The collector's redaction masks it again before it leaves the app VM. `AGENT_TRACE_THOUGHTS` (default `true`) turns this off. Saving the trail does not depend on it.

### 4. Who sees it

- Anyone who may open the case (`app.can_see_client`, the case page's rule) sees its trail, on the case page and on the Live board. A coordinator who can open the case already sees its documents, values and reasons, so the masked thoughts show nothing more.
- An agent run always has a case, so on the Live board the trail follows the card's case. Cards without a case (not accepted) have no trail.
- `AGENT_SHOW_THOUGHTS` (default `true`) is checked **on the server**, like Loopwix's `showThinkingProcess`. When it is `false`:
  - `thought`, `note` and `plan` events come back without text
  - the view shows "Thought" markers, tool steps, checklist, proposal and gate
  - the trail is still saved in full

### 5. How it is shown

One component, `components/agent-run/agent-run-trail.tsx`, draws a run's trail in both places. It follows Loopwix's build chat.

**What the trail shows:**
- **Thoughts:** a collapsible bubble, *Thinking…* while it streams, *Thought briefly* when it's done, collapsing itself (Loopwix `reasoning.tsx`). Plans and notes show as plain lines.
- **Tool steps:** one line each, a bold verb plus detail, from a fixed `describeToolCall`-style map:
  - Reading
  - Checking MRZ
  - Checking the NIC
  - Checking dates
  - Comparing names
  - Comparing dates of birth
  - Searching policy
  - Looking up past placements
  - Matching the client
  - Matching the university
  - Drafting the request
  - Asking for review
  - Proposing

  `list_attachments` and `get_client_rules` are shown once as "Looking at the files and rules". Tool calls from one model call are grouped into one collapsible **"N steps at once"** block (Loopwix `task.tsx`), so the trail shows what the agent decided together.
- **Checklist:** the required items as a queue (Loopwix `plan.tsx`, `queue.tsx`), ticking from `checklist` events and settling on the `gate` event.
- **Repairs and rejections** show as a warning line ("The proposal cited something this run did not retrieve; asked to fix it"). Budget, refusal and unavailable endings show as an end card with the reason, and they link to the trace.
- **Read-only.** Nothing in the trail looks like or acts as an approval.

**On the case page: a new "Agent steps" tab**, after Checklist (Values · Checklist · **Agent steps** · Reasons · History · Versions and cost):

```
Values   Checklist   Agent steps   Reasons   History   Versions and cost
──────────────────────────────────────────────────────────────────────
Pass 2 · Lumio · 29 Nov 07:24 · 54 s · 7 model calls     [Pass 1 ▾]  Trace ↗
Required items                                    ✓ 3 of 4 · 1 problem
  ✓ Identity (passport)  ✓ Right to work  ✕ Police clearance  ✓ Signed NDA
──────────────────────────────────────────────────────────────────────
Plan  Passport and NIC cover identity; no police clearance on the case.
Looking at the files and rules                                    ✓
▸ 8 steps at once: Reading 3 documents, Searching policy ×5      13.0s
Thought briefly ⌄
  The MRZ passes, but the offer says "K. Perera". Checking whether
  that is the same person before deciding identity.
▸ 5 steps at once: NIC, dates, names, dates of birth, client       ✓
Note  Police clearance is required and missing; the candidate can
      send it, so I am drafting a request.
Drafting the request                                              ✓
Thought briefly ⌄
──────────────────────────────────────────────────────────────────────
Proposal   Waiting on candidate · 1 reason · draft ready
Gate       Waiting on candidate (kept)
```

- Opens on the latest pass. A pass selector lists the earlier runs, and the tab updates live while a pass runs.
- Empty states:
  - "The agent has not run on this case" (a triage case, or the stub checker)
  - "This pass ran before agent steps were recorded" (older runs)

**On the Live board.** A card with an agent run (an `email`, `upload` or `recheck` card) shows the trail inside its **Agent** step, live, as thinking and acting:
- the current thought bubble streaming
- the latest tool steps
- the checklist count

The card shows the latest few entries, with **Open agent steps** linking to the case's tab. When a card leaves the board after `ACTIVITY_RETENTION_HOURS`, the trail stays on the case. The card's other steps (Received, Scanned, Matched, Decided, Actions planned) are unchanged. The SPEC-29 per-tool activity steps are still written, and the card shows the trail in their place when the run has one.

## Builds

- **Contracts** (`packages/contracts`):
  - `AgentRunEventKind`
  - `AgentRunEvent`: seq, kind, created and updated times, model call seq, label, text (nullable), tool name, outcome category, duration, IDs produced, `requirement_id`, checklist state, and payloads for proposal, gate and end
  - `ChecklistState`
  - `AgentRunSummary`: run ID, case ID, pass, status, started, duration, model calls, trace URL
  - `AgentRunEvents`: a summary plus its events
  - `AgentRunChanged`: the NOTIFY payload (tenant, run ID, case ID, client ID, last seq)
  - `ActivityItem.run_id` exposed if not already

  Fixtures for each; `make gen`.
- **Migration:** `agent_run_events`
  - Columns: run_id, tenant, case_id, client_id, seq, kind, model_call_seq, label ≤ 200, text ≤ `AGENT_THOUGHT_MAX_CHARS`, tool, outcome, duration_ms, ids (jsonb, capped), requirement_id, state, payload (jsonb), created_at, updated_at. Primary key (run_id, seq).
  - Row-level security.
  - Grants: the workflow role inserts and updates; the API reads through a view filtered by `app.can_see_client`; retention deletes with the agent run.
  - Index on (tenant, case_id, run_id, seq).
- **Model layer:**
  - `ModelChoice` gains `use_responses_api: bool = False`, `reasoning_summary: Literal["auto", "concise", "detailed"] | None` and `store: bool | None`. They are rejected for Anthropic models and for catalogue entries without reasoning.
  - `factory.py` builds the OpenAI agent model as in "What it does" §2.
  - `config/models.yaml`: the agent role's primary turns them on.
  - The usage callback and `RunLedger` read the Responses API's usage. Refusal detection and the fallback work on block content.
  - Unit tests with recorded responses.
- **Workflow, `agent/events.py`:** `RunEvents` writes and notifies, with masking, plain-text cleaning, caps, seq allocation and failure counting. A `RunEventsMiddleware`:
  - `awrap_model_call` reads the response's `content_blocks` and writes `thought`, `note` or `plan`, handling `ModelResponse`, `AIMessage` and `ExtendedModelResponse`. It stamps the model call seq that the next tool calls carry.
  - `awrap_tool_call` writes a `tool` event and updates it with the outcome.
  - It sits outermost after `ActivityStepsMiddleware`, so retries count as one step.

  The harness writes `rejected`, `repair`, `proposal` and `end`. The gate writes `gate` in its own transaction. The writer runs in every checking pass. Outside a pass (evaluation, graph export) it writes nowhere.
- **Workflow, `agent/checklist.py`:** a pure function from `RunRecorder` and `CaseFacts` to each requirement's live state. The events writer calls it after each tool result and writes only the states that changed.
- **Telemetry:** the masked thought or note is set as the output of the `chat` generation span when `AGENT_TRACE_THOUGHTS` is on. Add a `test_collector_config.py` case: a span output holding a synthetic passport number and phone number leaves the collector masked.
- **Prompt:** the new `lanyard/agent/system` version (both variants) and the new example, `prompts/bundle.json` regenerated, prompt tests (no client rule, examples not in the evaluation set, hard-constraint text unchanged).
  - Released through SPEC-22's flow: promoted by label only after the evaluation comparison below.
- **Evaluation (report only):** `make eval` on the current and the new prompt with the same models.
  - The SPEC-23 merge gates must hold: wrong-Ready 0, no route-accuracy regression, required tools called, no forbidden tools.
  - Report beside them: model calls, tool calls, batch sizes, repairs, invalid outputs, cost and time per case, and how often `find_past_placement`, `resolve_client` and `resolve_institution` are used (baseline: 9, 143 and 0 calls in 151 runs).
  - Where a dataset case sets a tool order the habits no longer follow, record it in the decisions log. Never loosen a gate to pass.
- **API:**
  - `apps/api/src/agent-runs/`:
    - `GET /v1/cases/:id/agent-runs`: the case's runs, newest first
    - `GET /v1/agent-runs/:runId/events?after=<seq>`
    - both check that the user may see the case, and apply `AGENT_SHOW_THOUGHTS`
  - The stream listener sends `agent_run.changed` on `/v1/stream` to users who may see the case.
  - `GET /v1/activity` includes each card's `run_id`.
- **Web:**
  - `components/agent-run/` (the trail, the live hook with catch-up after `resync`, the tool label map)
  - `components/ai/{reasoning,task,plan,queue}.tsx`, ported from Loopwix onto the existing shadcn primitives
  - the **Agent steps** tab in `case-view.tsx`
  - the trail inside the Live card's Agent step
  - the API client methods
- **Settings:** in `.env.example` and `deploy/compose/app.yml` (worker, API):
  - `AGENT_SHOW_THOUGHTS=true`
  - `AGENT_TRACE_THOUGHTS=true`
  - `AGENT_THOUGHT_MAX_CHARS=2000`
  - `AGENT_RUN_EVENTS_MAX=400`
- **ADR-0052:** reasoning summaries from the agent role with no storage at the provider; a saved, masked per-run trail; the trail on the case page and on the Live board, as an exception to ADR-0046's "no model output" rule.

## Acceptance

- [ ] With the scripted fake LLM returning a reasoning block and a note with two tool calls, then `propose_route`, the run's events are, in order: `plan`, `thought`, `tool`, `tool` (same model call seq), `proposal`, then `gate` and `end`. A test reading between the two tool results sees the first `tool` done and the run still running. (Workflow test.)
- [ ] The trail is saved with nobody watching and with `AGENT_SHOW_THOUGHTS=false`: a checking pass run by the worker with no stream subscriber stores every event with its text. (Workflow test.)
- [ ] The extractor reads reasoning from both providers: a recorded OpenAI Responses message (`reasoning` block with `summary`) and a recorded Anthropic message (`thinking` block) both produce a `thought` event with the text. (Unit test over `content_blocks`.)
- [ ] A thought holding a passport number, a date of birth, an email address and a phone number is stored masked, and none of the four appears in any event, API response or exported span. (Workflow, API and collector-config tests.)
- [ ] A note holding `https://evil.example/approve` and Markdown comes back from the API as plain text, and the web renders it with no link. (API and web tests.)
- [ ] The checklist comes from code: a fake model that proposes `satisfied` for an item with no reading leaves that item "not started" in the checklist, and the `gate` event shows it not satisfied. (Workflow test.)
- [ ] A proposal rejected by the citation guard writes `rejected` with the problems, then `repair`. A run that hits the model-call budget ends with an `end` event `budget`, and its earlier events are kept. (Workflow tests.)
- [ ] A failing event write (database down for the writer) leaves the run's outcome and proposal unchanged and increments the failure counter. (Workflow test.)
- [ ] The factory builds the agent role's OpenAI model with `use_responses_api=True`, `reasoning={"effort": …, "summary": "auto"}`, `store=False` and `include=["reasoning.encrypted_content"]`, and without `reasoning_effort`. The reader and utility roles are unchanged. A config that sets `reasoning_summary` on an Anthropic model fails to load. (Unit tests.)
- [ ] Token counts and cost in `RunLedger` for a recorded Responses API call match its usage. Refusal detection and the switch to the fallback still work with block content. (Unit tests with recorded responses.)
- [ ] A coordinator who cannot see the case's client gets 404 on its runs and events, and receives no `agent_run.changed` for it. With `AGENT_SHOW_THOUGHTS=false`, thought, note and plan events come back with no text. (API tests.)
- [ ] The prompt's hard-constraint section is unchanged, the prompt holds no client rule, the new example's IDs are not in `eval/datasets/`, and the bundle matches the sources. (Prompt tests.)
- [ ] The evaluation comparison is recorded in the decisions log: the SPEC-23 merge gates hold on the new prompt (wrong-Ready 0, no route-accuracy regression), with the reported numbers beside the current prompt's.
- [ ] Events beyond `AGENT_RUN_EVENTS_MAX` are not written, one truncation event is, and the run's outcome is the same. (Workflow test.)
- [ ] Deleting a case's agent runs through retention deletes their events. A Live card leaving the board does not. (DB tests.)
- [ ] The case page's **Agent steps** tab shows the checklist, thought bubbles, grouped steps, the proposal and the gate for the latest pass. It switches passes, updates live without a reload while a pass runs, and shows both empty states. A Live card with an agent run shows the trail in its Agent step, live, with **Open agent steps** to the tab. (Web unit tests for the view logic; checked in the browser on the local stack with a real model run on `TB-2026-0002` or a new case.)
- [ ] With `AGENT_TRACE_THOUGHTS=true`, the run's `chat` generations in Langfuse show the masked thought as output. (Checked by hand on the local stack.)
- [ ] `make check` passes and `make gen-check` shows no drift.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `docs(specs): add SPEC-33 agent reasoning and run trail, and ADR-0052` | This spec, ADR-0052, `docs/adr/README.md`, `docs/specs/README.md` |
| 2 | `feat(contracts): add agent run events` | Contracts, fixtures, `make gen` outputs |
| 3 | `feat(db): store agent run events` | Migration, view, grants, retention, tests, the API's generated schema |
| 4 | `feat(llm): reasoning summaries for the agent role, stored nowhere at the provider` | `py_common.llm` config and factory, usage and ledger, `config/models.yaml`, tests |
| 5 | `feat(agent): save the run's thoughts, steps and checklist` | `agent/events.py`, `agent/checklist.py`, middleware, harness, gate event, retention, telemetry output, collector test, tests |
| 6 | `feat(prompts): ReAct habits and a self-check for the case agent` | `prompts/agent/system.yaml`, examples, bundle, prompt tests, the evaluation comparison in the decisions log |
| 7 | `feat(api): serve and stream agent run events` | `apps/api/src/agent-runs/`, activity `run_id`, stream, config, tests |
| 8 | `feat(web): show the agent thinking and acting on the case and on Live` | `components/agent-run/`, `components/ai/`, the Agent steps tab, the Live card, API client, tests |
| 9 | `build(deploy): add agent run trail settings` | `.env.example`, `deploy/compose/app.yml` |

## Agent notes

- **Re-read the pinned sources before each commit (rule 6).** The table under "Context to read" is what was checked on 2026-11-29. If `uv.lock` has moved, check again.
- **Commit 4 goes before commit 6.** Turning on reasoning summaries changes nothing about behaviour and can be checked alone. The prompt change is the behaviour change, and the evaluation judges it on its own.
- **Read reasoning only through `AIMessage.content_blocks`,** never `content[i]["summary"]` or `thinking` directly. That keeps one path for both providers.
- **Don't add a `think` tool.** It would spend the tool budget and model calls on what the model already does. Notes ride along with real tool calls.
- **Keep the event writer in the workflow** (`agent/`), not in `lanyard_agent_tools`: the tools package stays free of database code (SPEC-29's rule).
- **Never store a tool's raw result,** a document excerpt or an email body in an event. Labels come from fixed templates plus the tool name and short arguments: the `search_policy` question, cut to 120 characters and masked, and the document type for `read_document`.
- **The SPEC-23 trajectory evaluator** checks order only where a case sets it. If the habits break a set order that matters, keep that one line in the prompt rather than loosening the evaluation.
- **Langfuse runs in events-only mode locally** (v4): use the UI or ClickHouse (`events_full`) to check traces, not `/api/public/traces`.
- **SPEC-32 runs in parallel and also changes** `agent/harness.py`, `agent/middleware.py` and the migrations (0019). Re-read those files before editing, build on their version, and take the next migration number at commit 3.
- **Other sessions' uncommitted edits** are in `case-view.tsx`, the Live page and `access.ts`. Re-read them before editing.

## Approaches considered

| Approach | Trade-off | Decision |
| --- | --- | --- |
| **A. Reasoning summaries plus short prompted notes, saved per run, shown on the case page and the Live board** | One table, one middleware, an API route and one shared component; works on both providers; masked; visible by the case rule; kept with the case | **Chosen** |
| B. Store the thoughts in the Live board's activity steps | No new table, but cards are deleted after 3 hours, so the trail would be lost when nobody was watching | Rejected: the trail must outlive the board |
| C. Rely on Langfuse or Tempo for the thoughts | No new writes, but Langfuse keeps no model text today, Tempo is the ops stack (not tenant- or role-filtered, may be sampled), and neither can be shown to coordinators safely | Rejected. Langfuse gets a masked copy for debugging only |
| D. A `think` tool the model calls to reason | Visible on any model, but spends tool and model calls, adds latency, and the reasoning models already think | Rejected |
| E. Keep the script, only show the hidden reasoning | Smallest change, but the run still batches through a fixed order, and `find_past_placement` and `resolve_institution` stay almost unused | Rejected: the owner wants the agent to decide its steps |

## Review additions

_None yet._

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | Should the agent reason at each step? | Yes, at decision points (plan, surprising results, "is this enough", before proposing), not on every call | Owner asked; the decision points are Claude's call |
| 2026-11-29 | Spec and ADR numbers | SPEC-33 and ADR-0052: SPEC-32 (open MCP) was written earlier the same day and reserves ADR-0050 and ADR-0051 | Claude |
| 2026-11-29 | Is the trail saved when nobody is watching? | Yes: every checking pass saves its full trail, whatever the display setting; it is kept with the case's agent runs | Owner |
| 2026-11-29 | Where is it shown? | Live on the Live board, inside the agent card's Agent step, as thinking and acting; and in a new **Agent steps** tab on the case page after Checklist | Owner |
| 2026-11-29 | Check against LangChain docs and Langfuse traces | Done against the installed `langchain-openai` 1.8.5, `langchain-core` 1.8.5, `langchain-anthropic` 1.7.13 and `langchain` 1.5.2, and the local Langfuse (ClickHouse `events_full`). Findings are in "Checked against the pinned libraries" and "Why" | Owner asked; Claude checked |
| 2026-11-29 | Thoughts in Langfuse? | Yes, masked, as the output of our own `chat` generation span (`AGENT_TRACE_THOUGHTS`), since Langfuse keeps no model text today; the saved trail does not depend on it | Owner (confirmed by asking for the full build) |
| 2026-11-29 | Who sees the thoughts? | Anyone who may open the case, masked; `AGENT_SHOW_THOUGHTS` turns the text off on the server (display only) | Owner (confirmed by asking for the full build) |
| 2026-11-29 | Does OpenAI keep the conversation? | No: `store=False` with `include=["reasoning.encrypted_content"]`, which the pinned library needs to carry reasoning between turns when nothing is stored | Owner (confirmed by asking for the full build) |
| 2026-11-29 | Build order and tests | The owner asked for the whole spec in one fast pass, with no automated tests: they test the UI in Chrome later. Built end to end; only existing tests whose wording the new prompt changed were updated (`test_prompts.py` example count, `test_agent_harness.py` phrase). Every acceptance box that names a test stays open. The evaluation comparison (`make eval`, current vs new prompt) was not run | Owner |
| 2026-11-29 | Migration number | 0019: SPEC-32 had not landed, so 0019 was the next free number (the spec said 0020 only if SPEC-32's 0019 landed first) | Claude |
| 2026-11-29 | `AgentRunSummary` already exists in the contracts (`case.py`, R17-2 cost rows) | The run header is `AgentRunHeader`; the list is `AgentRunList`. Payloads are typed models (`StartPayload`, `ProposalPayload`, `GatePayload`, `EndPayload`, `TrailItem`, `TrailReason`), and `ToolOutcome` and `AgentRunStatus` are enums | Claude |
| 2026-11-29 | Kinds beyond the spec's table | `start` (seq 0: pass number, case version, required items, so a run is listed while it runs, before its `agent_runs` row exists) and `truncated` (the one event past `AGENT_RUN_EVENTS_MAX`). `proposal`, `gate` and `end` are always written, even past the cap | Claude |
| 2026-11-29 | `run_id` foreign key | None: events are written while the run goes on, before `agent_runs` has its row. `case_id` references `cases` (cascade), and the retention job deletes the case's trail with its documents (`retention/job.py`) | Claude |
| 2026-11-29 | The gate event's transaction | Written inside the gate's own transaction (`write_gate_event`), so it commits with the decision and its NOTIFY fires only on commit | Claude |
| 2026-11-29 | `ActivityItem.run_id` | Not added: a Live card finds its run as the case's latest run that started after the card did (`LiveAgentTrail`). The activity table has no run column, and the card already carries `case_id` | Claude |
| 2026-11-29 | A note before any thought in one response | The first visible text of a run is the `plan`; later text is a `note`. Within one model response the plan or note is written before the thought, as in the acceptance order (`plan`, `thought`, `tool`, `tool`) | Claude |
| 2026-11-29 | Opening the tab from Live | "Open agent steps" links to `/cases/<id>?tab=agent`; the case page reads `tab` from the URL | Claude |
| 2026-11-29 | Prompt release | The new `lanyard/agent/system` is in the sources and the local bundle (`prompts/bundle.json` is gitignored). It is not promoted in Langfuse: that waits for the evaluation comparison (SPEC-22 flow). Until it is pushed, a worker reading the `production` label from Langfuse keeps the old prompt; locally `PROMPTS_SOURCE=local`, so the rebuilt workers use the new one | Claude |
| 2026-11-29 | Checked in Chrome on the local stack (real `gpt-6.1-sol` runs on TB-2026-0001 and TB-2026-0083) | Agent steps tab: both empty states, `?tab=agent`, live updates while running, pass selector, checklist settled by the gate, thought bubbles, "N steps at once" groups, rejected and repair lines, proposal and gate. Live card: the trail inside the Agent step, live, with Open agent steps. Langfuse: each agent `chat` generation shows "Thought / Note / Tools" as its output. Fixed while testing: the checklist now counts earlier passes' readings and writes every item's title at the start; `read_document` labels fall back to earlier passes' document types; "Looking at the files and rules" is one line across model calls | Claude |
| 2026-11-29 | Few thoughts in some runs | Not a bug: at effort `medium` the model often spends no reasoning tokens on a tool call, and OpenAI returns an empty summary for short reasoning (`auto` filled 3 of 4 probes, `detailed` 2 of 4). Notes carry the visible thinking between calls. Raising the agent's effort would give more thoughts at more cost and latency; left at `medium` | Claude |
| 2026-11-29 | A resumed pass's trail starts mid-run | A pass the case graph resumes from its checkpoint after a crash continues the agent from where it stopped, so its trail lacks the steps before the crash (seen once, after a worker killed 3 hours earlier). Accepted | Claude |
