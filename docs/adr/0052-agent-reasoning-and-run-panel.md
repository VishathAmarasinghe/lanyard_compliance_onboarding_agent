# ADR-0052 · The case agent's reasoning: saved per run, shown on the case page and on the Live board

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Proposed | 2026-11-29 | Vishath | ADR-0046 in part: its "no prompts or model output" rule no longer covers the agent's run trail (on Live cards and on the case page); every other card step is unchanged |

## Context and problem

The case agent already runs a ReAct loop on reasoning models, but nothing it thinks is kept or seen:
- OpenAI is called through Chat Completions, which returns no reasoning.
- Langfuse keeps no model text: the collector sends it only our content-free GenAI spans, and 12 of 1,644 stored generations have any output.
- The prompt is a fixed six-step script.
- The latest traced run made 7 model calls, firing up to 8 tools at once in the prompt's order.
- The Live board shows only tool names (ADR-0046).

The owner wants three things (SPEC-33):
- an agent that decides its own steps and checks itself at each decision
- the trail saved, because Lanyard works when nobody is watching
- the trail shown as thinking and acting, live on the Live board and in a tab on the case page

Candidate documents are personal data, and their text is untrusted (rules 12 and 14).

## Decision drivers

- Thoughts must be real model output, read one way for both the OpenAI primary and the Anthropic fallback.
- The trail is saved for every run, independent of anyone watching or of any display switch, and kept as long as the case's agent runs.
- No personal data kept at a model provider beyond the call, and none in our records or traces unmasked.
- Text the model writes may quote a hostile document. It must never act or look like an instruction or a link.
- The gate's and the evaluation's guarantees must not change: what the model says it did is never taken as proof.
- Whoever may open a case may see how it was checked, and no one else.

## Considered options

1. Reasoning summaries (OpenAI Responses API) and summarised thinking (Anthropic), plus short notes the prompt asks for at decision points, saved masked in a per-run event table, shown on the case page and the Live board, with a masked copy on the Langfuse generation span.
2. Keep the thoughts in the Live board's activity steps.
3. Rely on Langfuse or Tempo for the thoughts.
4. A `think` tool the model calls.

## Decision

Option 1.

**The model layer.** For the agent role only, OpenAI is called with:
- `use_responses_api=True`
- `reasoning={"effort", "summary": "auto"}`
- `store=False`
- `include=["reasoning.encrypted_content"]`

The pinned `langchain-openai` drops earlier reasoning from requests when nothing is stored unless the encrypted content is included. Anthropic already returns summarised adaptive thinking when `effort` is set. Reasoning is read only through `AIMessage.content_blocks`, which `langchain-core` standardises for both providers. The reader and utility roles are unchanged.

**The prompt.** `lanyard/agent/system` replaces the numbered steps with:
- a goal
- ReAct habits: plan, read each result, batch only independent calls, find out why when something is surprising
- short notes at decision points
- a self-check before `propose_route`

The hard constraints are unchanged. The citation guard and the gate keep enforcing the proposal in code.

**The record.** Every checking pass writes ordered events to `agent_run_events`:
- plan, thought, note
- tool step (templated label, the model call it came from, outcome category and the IDs it produced; never the raw result)
- checklist state, rejection, repair, proposal, gate verdict, end

Rules for the record:
- Text is masked at the source.
- Events are written on short transactions with NOTIFY (IDs only).
- They are capped per run and kept with the case's agent runs.
- A failed write never changes the run.
- The checklist is worked out by code from the readings and checks, never from the model's claims.
- A masked copy of each thought goes on our own `chat` generation span for Langfuse (`AGENT_TRACE_THOUGHTS`), masked again by the collector.

**Showing it.** The API serves a run's events to users who may see the case (`app.can_see_client`), and streams `agent_run.changed` on `/v1/stream` with the same rule. `AGENT_SHOW_THOUGHTS`, checked on the server, can hide the text from view. It never stops the saving. One read-only trail component shows:
- the checklist
- collapsible thought bubbles
- tool steps grouped by the model call that made them
- the proposal
- the gate's verdict

It appears in two places:
- the case page's new **Agent steps** tab
- inside a Live card's Agent step, live, with a link to the tab

Model text is shown as plain text with no links, labelled as the agent's own words.

## Consequences

- **Good:** how every case was checked is kept and visible inside the app, live or afterwards, so a reviewer can see why a case went where it did. The branching tools get used when they matter. A demo shows the agent deciding, not a pipeline.
- **Good:** no new service. The same visibility rule protects cases and their trails. OpenAI stores nothing. Langfuse gains the thinking for debugging.
- **Bad:** reasoning summaries and notes cost tokens and some latency. The evaluation comparison in SPEC-33 records how much.
- **Bad:** the Responses API changes the message shape, so every reader of model content (usage, refusals, fallback) must handle content blocks.
- **Bad:** a less scripted prompt can make runs vary more from one to the next. The SPEC-23 gates stay as the safety net, and set tool orders that matter stay in the prompt.
- **Bad:** one more table of personal data (masked) to keep within retention.

## Confirmation

SPEC-33's acceptance:
- event order with the scripted fake LLM
- the trail saved with nobody watching and with display off
- one extractor for both providers
- masking in events, API and exported spans
- plain-text rendering
- a checklist the model cannot tick
- the visibility rule
- the factory's settings
- an evaluation comparison in which the SPEC-23 merge gates hold on the new prompt

## Links

- `docs/architecture.md` §9, §13, §14, §16, §18, §20, §23
- SPEC-33 (`docs/specs/phase-6-product/SPEC-33-agent-reasoning-and-run-panel.md`)
- ADR-0037, ADR-0046, ADR-0048
- Loopwix: `loopwix-ai-workflow-builder.md` §5, §7.6, §8, §11
