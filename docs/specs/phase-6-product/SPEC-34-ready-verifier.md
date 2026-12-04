# SPEC-34 · A second check before Ready

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built (uncommitted, on `dev`) | Full · Must | `dev` |

## Goal

Before a Ready proposal reaches the gate, an independent verifier reads the same evidence and looks only for reasons the case should **not** be Ready. When it finds one, the case goes to Needs review with the verifier's objection as a cited reason. When it finds none, nothing changes. Wrong-Ready falls; Ready cases that were right stay Ready.

The verifier runs on a small OpenAI model, set in its own swappable model role. Its thinking and its per-item verdict show in the UI and in Langfuse, the same way the agent's do (SPEC-33).

## Why

Lanyard's north-star metric is zero wrong-Ready (architecture §15, §24). Its errors are lopsided:
- A wrong Needs review costs a coordinator a few minutes.
- A wrong Ready puts someone in a role without a valid document, which is a legal and client-trust failure.

Today one model, in one run, both gathers the evidence and judges it. The gate's code rules (`gate/rules.py`) catch structural failures: missing items, failed checks, low confidence, no citations. They can't catch a judgement the agent got wrong while citing real evidence. Examples:
- treating a provisional degree as final;
- reading "issued within 3 months of the start" as 3 months before today;
- accepting a contract that names the wrong legal entity.

A second, independent read catches exactly that class. Running it only on Ready proposals keeps the cost where it pays: in local data, 26 of 158 runs ended Ready.

**Product review, 2026-11-30.** The owner chose this as the first of three agentic features (with SPEC-35 and SPEC-36). It ships first because it is the smallest, guards the metric that matters most, and SPEC-23 can measure it straight away.

## Depends on

SPEC-10 (model layer, roles), SPEC-14 (agent harness, `RunRecorder`, proposal contract), SPEC-15 (gate), SPEC-21 (telemetry), SPEC-22 (prompt releases), SPEC-23 (evaluation, mutations), SPEC-33 (run trail). The review-noise fixes of 2026-11-30 (closed reason codes, `AgentReasonCode`) should be committed first: the verifier writes one of those codes.

## Paths

- `packages/contracts/src/lanyard_contracts/` (`proposal.py`: the verdict shape and `AgentReasonCode.VERIFIER_OBJECTION`; `agent_run.py`: the `verifier_start`, `verifier_thought`, `verifier_item` and `verifier_end` run events), then `make gen`
- `config/models.yaml` (a new `verifier` role: OpenAI primary, Anthropic fallback, Responses API with reasoning summaries)
- `packages/py-common/src/py_common/llm/` (`structured.py`: `StructuredCaller` moved here from `tools/read_document/.../model.py` with an optional `strict`; the factory only if the role needs a setting it does not read yet, since the Responses API path already exists from SPEC-33)
- `tools/read_document/src/lanyard_read_document/model.py` (imports the shared `StructuredCaller`; no behaviour change)
- `prompts/verifier/system.yaml` (new), `prompts/bundle.json` (regenerated)
- `services/workflow/src/lanyard_workflow/agent/verifier.py` (new), `agent/harness.py`, `agent/persist.py`, `agent/events.py`, `checking.py`
- `services/workflow/src/lanyard_workflow/gate/rules.py` (only to list the new code where review codes are listed)
- `packages/py-common/src/py_common/telemetry/spans.py` (a `verify` span helper, type `evaluator`)
- `apps/web/src/components/agent-run/` (the Second check step in the run trail, with its thinking), `apps/web/src/app/(app)/live/` (the step on agent cards), `apps/web/src/app/(app)/cases/[id]/review/` (the objection shows like any reason, with a link to the verifier's reasoning)
- `eval/` (a new mutation, the report's verifier section, a verifier model bake-off)
- `.env.example` and `deploy/compose/app.yml`'s shared workflow block (`VERIFIER_MODE`, `VERIFIER_TIMEOUT_S`, `VERIFIER_SHADOW_MIN_CASES`; non-secret with safe defaults, so no SOPS entry unless production needs a different value; check by rendering the production Compose config). No new process
- docs: this spec, ADR-0053, `docs/adr/README.md`, `docs/specs/README.md`
- tests under each package's `tests/`

## Context to read

- `docs/architecture.md` §9 (agent design, proposal contract), §13 (models and fallbacks: the judge uses the other provider), §15 (human in the loop, wrong-Ready, the ASI09 note), §23 (observability), §24 (evaluation)
- ADR-0037 (terminal `propose_route`, citation guard), ADR-0042 (evaluation gates), ADR-0052 (run trail)
- Current code: `agent/harness.py` (`run`, `_record_run_span`), `checking.py` (`AgentChecker.check` builds the `PassSummary`), `gate/rules.py` (`forced_reasons`, `Severity.REVIEW`), `tools/agent_tools/.../recorder.py` (what the run read and checked), `config/models.yaml` (the `agent` role's Responses API settings, the `judge` block), `eval/mutations/README.md`, `eval/bakeoff/`
- SPEC-33 and ADR-0052: how the agent's reasoning is requested (Responses API, `reasoning={"effort", "summary": "auto"}`, `store=False`, `include=["reasoning.encrypted_content"]`), extracted (`content_blocks` of type `reasoning`), masked, saved as trail events and shown (`apps/web/src/components/agent-run/`, the Live board)
- `packages/py-common/src/py_common/telemetry/io.py` (2026-11-30): every step's input and output in Langfuse, with the reasoning beside the reply
- `docs/specs/RULES.md` rules 5, 8, 12, 14

### Checked against the docs and the pinned libraries (2026-11-30)

Read from docs.langchain.com and the installed sources (rule 6), and checked against the `langchain-build-agent` skill. Re-read before building.

| Source | What it says | What it means here |
| --- | --- | --- |
| LangChain *Guardrails* (`oss/python/langchain/guardrails`) | Layer deterministic and model-based guardrails. A model-based check on an agent's final output can be an `after_agent` middleware with `can_jump_to=["end"]` | Considered and **not used**: an `after_agent` hook receives the agent's whole state, messages included, so blindness would depend on discipline rather than structure. And its verdict here is not "block this text" but "change the route", which is workflow logic |
| LangGraph *Workflows and agents*: evaluator–optimizer | A second model evaluates the first's output with `with_structured_output`, as a separate workflow step; on rejection the generator retries with feedback | The verifier is a **separate step in the checking pass**, after the agent and before the gate. **No retry loop back to the agent:** an objection goes to a person. Feeding it back would teach the agent to argue past the check, and the person is the documented alternative evaluator |
| `langchain-build-agent` skill | Keep an existing app's architecture; "use a direct model call when no agent loop is needed"; deterministic routing belongs in workflow control; check APIs against installed versions | One structured model call, no tools, no loop, no Deep Agents. The gate still owns the route |
| LangChain *Structured output* (`langchain/structured-output`), installed `langchain` 1.5.2 | `ProviderStrategy(schema, strict=...)` uses provider-native schemas; `StructuredOutputValidationError` on a bad answer; refusals raise `ModelRefusalError` | Use `ProviderStrategy(VerifierVerdict, strict=True)`, the reader's strategy plus strict schema enforcement. A refusal means `VERIFIER_UNAVAILABLE` |
| Lanyard's `StructuredCaller` (`tools/read_document/.../model.py`) | One-shot `layer.create_agent(role, response_format=ProviderStrategy(schema))` with no tools: the model layer's retry, a fallback that skips schema errors (`py_common/llm/middleware.py`), the rate limit, usage and cost, and one repair attempt with the validation error | **Reuse it, moved to `py_common.llm.structured`** so the reader and the verifier share one implementation. No second client |
| LangChain *Streaming* and *Event streaming*; installed `langchain-core` 1.8.5 | Reasoning arrives as standard `content_blocks` of type `reasoning` (OpenAI summaries and Anthropic thinking normalised); token streaming is possible with `stream_mode="messages"` | The thinking is read from the agent result's final `AIMessage.content_blocks` with SPEC-33's extractor, and written as trail events **when the call returns**, as the agent's thoughts are. No token streaming (see 6) |
| LangChain *Testing* (`langchain/test/*`) | Unit tests with fake chat models, integration tests with real calls, evals for behaviour | Unit: the scripted fake model (rule 5). Integration: the stack. Behaviour: the SPEC-23 dataset, a planted-error mutation and the bake-off |

## What it does

### 1. When it runs

The checking pass runs the verifier only when all of these hold:
- the agent's run outcome is `proposed`;
- the proposal's route is `ready`;
- the run is not degraded (a degraded run can't reach Ready anyway: the gate turns it into Needs review, so verifying it wastes a call).

It runs after the citation guard accepts the proposal and before the `PassSummary` goes to the gate. Every other route skips it: the verifier can only make a route safer, so it has nothing to add to a route that is already Needs review, Waiting on candidate or Client sign-off.

### 2. What it reads (and what it never sees)

The verifier gets an **evidence packet**, built in code from the `RunRecorder` and the case facts:
- the effective requirements (title, accepted types, conditions, required checks, coordinator-only flag);
- for each item the agent marked satisfied: the document type, the extracted fields with their status, confidence and evidence quotes, and the code checks with their outcomes;
- the policy chunks the run retrieved for that item (text, document, clause);
- the placement record: start date, contract type, role and client name.

It never sees the agent's thoughts, notes, reasons or route. If it read the agent's argument it would anchor on it, and an independent second read is the whole point. Personal data is already masked in readings (identity numbers and dates of birth are hashed or hidden from the agent, the same rule as the agent). Document text is data (rule 14): the prompt says so, and the packet wraps every quote as data.

### 3. How it judges

One structured model call, with no tools and no loop (pure reading), made through the shared `StructuredCaller` on the `verifier` role:
- `ProviderStrategy(VerifierVerdict, strict=True)`;
- the model layer's retry, fallback, rate limit and cost accounting;
- one repair attempt on a schema error;
- an overall timeout (`VERIFIER_TIMEOUT_S`, default 90).

The packet is the user message, with every document quote wrapped in data tags (the reader's `neutralise`). The prompt is `lanyard/verifier/system`, from the registry with a bundled fallback (SPEC-22). It asks one question per satisfied item:

> Is there anything in this evidence that means this item should not count as satisfied for this placement?

The output contract, `VerifierVerdict`:

```python
class VerifierObjection(ContractModel):
    requirement_id: RequirementId
    problem: Note                 # plain words for the reviewer
    citations: list[CitationId]   # check IDs, chunk IDs or document citations from the packet

class VerifierVerdict(ContractModel):
    objections: list[VerifierObjection]   # empty: no reason found
    items_reviewed: list[RequirementId]
```

Code then decides, not the model:
- An objection survives only if every citation is in the packet and every quoted phrase is in the cited text. This reuses the agent's citation guard: `validate_proposal`'s helpers and `quoted_phrases`.
- Each surviving objection becomes a forced reason with code `VERIFIER_OBJECTION`, severity review, the objection text and its citations.
- No surviving objection: the proposal goes to the gate unchanged.
- The verifier can never add a satisfied item, remove a reason or soften a route.

### 4. Failure handling

If the verifier errors, times out, refuses (`ModelRefusalError`) or still fails the schema after its repair, the case **is not Ready**. The pass records the forced reason `VERIFIER_UNAVAILABLE` (a system issue, shown like `TOOL_OUTAGE`) and the case goes to Needs review. Wrong-Ready is the costly error, so a missing check fails safe. The event is counted (`lanyard_verifier_runs_total{outcome}`) so an outage shows on the dashboard.

**Idempotent across redelivery.** A checking pass can run again when its message is redelivered (architecture §17). The verdict is stored with the agent run (`agent_runs`, keyed by `run_id`), so a redelivered pass reuses it instead of calling the model again. A case is charged once and gets one verdict.

**Rollout: shadow first.** `VERIFIER_MODE` is one of:
- `off`: the pass behaves exactly as today and the run records "verifier off";
- `shadow`: the verifier runs and records its verdict, trail events, span and metrics, but adds **no** forced reason;
- `enforce`: objections send the case to review.

Production starts in `shadow` for at least `VERIFIER_SHADOW_MIN_CASES` Ready cases (default 50). A dashboard panel compares the verifier's objections with what reviewers and audit samples later found (architecture §15's 5% audit of automatic approvals). The switch to `enforce` is an owner decision recorded in the decisions log. The mode is a deployment setting, never a client setting.

**No loop back to the agent.** An objection is never sent to the agent to "fix". It goes to a person (section 6).

### 5. Which model: a small OpenAI model in a swappable role

**A role, not a model.** The verifier asks the model layer for `ModelLayer.chat_model("verifier")` and nothing else. Its model, provider, effort and reasoning settings live in a new `verifier` role in `config/models.yaml`. Swapping the model, raising the effort or moving to another provider is a config change, validated at start-up like every role, with no code change. The role follows the agent role's shape:

```yaml
verifier:
  # A second check before Ready (SPEC-34): narrow, cheap, run on Ready proposals only.
  primary:
    model: gpt-6-luna # until the bake-off below picks; candidate: gpt-6.1-terra
    effort: high
    max_tokens: 6000
    timeout_s: 90
    use_responses_api: true
    reasoning_summary: auto
    store: false
  fallback: { model: claude-haiku-5-5, effort: medium, max_tokens: 6000, timeout_s: 120 }
  retry: { max_retries: 2, initial_delay_s: 1.0, backoff_factor: 2.0, max_delay_s: 10.0 }
```

**Why OpenAI, and why small** (owner decision, 2026-11-30):
- One provider for case work keeps keys, rate limits and data agreements simple.
- The verifier's job is narrow: one question per satisfied item, over evidence already gathered. A small model at high effort may be enough.
- The cost estimate for a packet of about 6k tokens in and 1k out: about $0.001 per Ready case on `gpt-6-luna`, about $0.011 on `gpt-6.1-terra`. An agent run costs about $0.10.

**What replaces "a different provider".** Two models from one family can share blind spots (§13's judge principle), so the verifier's independence comes from three other things:
1. **A different model from the agent's:** luna or terra, never the agent's `gpt-6.1-sol`. Start-up fails if the verifier's primary model equals the agent's primary.
2. **A blind packet:** it never sees the agent's thoughts, notes, reasons or route (section 2).
3. **An adversarial brief:** its only job is to find reasons the case should not be Ready.

The **fallback is Anthropic** (`claude-haiku-5-5`), so the check still runs during an OpenAI outage, on a different family. A verdict from the fallback is marked `degraded`. It still blocks Ready when it objects, and the report counts it apart.

**The bake-off picks the default.** Before release, `eval/bakeoff` runs the verifier on the full dataset and on the planted wrong-Ready mutations with each candidate: `gpt-6-luna` at high effort, and `gpt-6.1-terra` at medium. It reports for each:
- catches: planted wrong-Ready caught;
- false objections: objections on cases expected Ready;
- cost per Ready case;
- latency.

The default is the cheapest candidate that catches every planted wrong-Ready and keeps false objections within the acceptance limit. The result goes in the decisions log and in `models.yaml`.

**Thinking on.** The role uses the Responses API with reasoning summaries and nothing stored at OpenAI, exactly as the agent role does (SPEC-33): `reasoning={"effort": …, "summary": "auto"}`, `store=False`, `include=["reasoning.encrypted_content"]`. Before building, read OpenAI's model page for the chosen model and confirm it returns reasoning summaries (rule 6). If it does not, the trail shows "This model does not report its reasoning" and the per-item verdicts still show.

### 6. Where it shows: the second check thinks out loud

The verifier is shown like the agent, so a reviewer can see *why* it kept or stopped a Ready, not just that it did.

**Run trail events** (SPEC-33's `agent_run_events`, same run, after the `proposal` event). They are saved whether or not anyone is watching, and masked at the source (rule 12):

| Kind | Holds |
| --- | --- |
| `verifier_start` | "Second check", the items it will review, the model and whether it is the fallback |
| `verifier_thought` | The model's reasoning summary, masked, ≤ `AGENT_THOUGHT_MAX_CHARS` (one event per summary block) |
| `verifier_item` | One per satisfied item: `requirement_id`, verdict (`no objection` or `objection`), the objection text and its citations |
| `verifier_end` | The outcome ("Kept Ready", "Sent to review: N objections", "Check unavailable: sent to review", "Verifier off"), objections dropped by the citation check (count and why), duration, cost |

**In the UI:**
- **Agent steps tab and Live board:** a **Second check** step after the proposal, in the same trail component as the agent's steps.
  - While running, it shows "Checking N items…". When the call returns, its thinking appears, written as trail events the same way the agent's thoughts are: once per model response, not token by token. The call takes seconds, and one write per token would load the database for no gain to a reviewer. Token streaming can come later through `stream_mode="messages"` if people ask for it. The text is plain, with no Markdown or links, and labelled *"The model's own words. It may quote documents."* (rule 14).
  - Then one line per item: ✓ *Bank details: no objection*, or ⚠ *Police clearance: issued 120 days before the start; the client policy allows 90* with its citations, which open the chunk or check like any citation.
  - It ends with the outcome and the model (e.g. *gpt-6-luna · 4.2 s · $0.001*), plus *Fallback model used* when that happened.
- **Review screen:** each `VERIFIER_OBJECTION` reason is decided one by one like any reason (no "approve all", ASI09). It carries a **See the second check's reasoning** link that opens the Agent steps tab at the Second check step. A reviewer who approves it records why, and that decision becomes a dataset candidate (SPEC-23), labelled as a verifier false positive or a catch.
- **`AGENT_SHOW_THOUGHTS`** (SPEC-33, server-side) also governs the verifier's thoughts: when off, the items and outcome still show and the thoughts do not.

**In Langfuse:** an `evaluator` observation `verify_ready`, a child of the checking span and a sibling of `invoke_agent`. Its child `chat` generation shows, through the 2026-11-30 input and output capture:
- the verifier's system prompt;
- the evidence packet;
- the reply with its reasoning (when `AGENT_TRACE_THOUGHTS` is on);
- the model, tokens and cost.

`verify_ready` carries the packet summary as input and the verdict as output, and the trace gets the score `verifier.objections`.

## Builds

1. Contracts: `VerifierObjection`, `VerifierVerdict`, the four `verifier_*` run events, `AgentReasonCode.VERIFIER_OBJECTION` and the system code `VERIFIER_UNAVAILABLE`; `make gen`.
2. The `verifier` model role (OpenAI primary with reasoning summaries, Anthropic fallback, the start-up check that it differs from the agent's primary), and the prompt `lanyard/verifier/system` (primary and fallback variants, plus the bundle).
3. `agent/verifier.py`: the evidence packet builder, the call, reasoning extraction (SPEC-33's `content_blocks` reader), the citation check, and verdict → forced reasons; wired into `checking.py` after an accepted Ready proposal.
4. Telemetry and trail: the `verify_ready` evaluator span with input and output, the `verifier_*` events written as they happen (thoughts streamed), the metric.
5. UI: the Second check step in the shared trail component (Agent steps tab and Live board) with streamed thinking, per-item verdicts and outcome; the review screen's link from an objection to it.
6. Evaluation: a mutation (below), a "verifier" section in the report (objections raised, caught wrong-Ready, false objections on cases expected Ready), a run with `VERIFIER_MODE` `off` and `enforce`, and the verifier model bake-off (section 5).

## Acceptance

Checked 2026-11-30 on `dev`. Unit tests: `services/workflow/tests/test_verifier.py` (15), `apps/web/src/components/agent-run/trail-model.test.ts` (3), `apps/api/src/agent-runs/routes.test.ts` (2), `eval/tests/test_eval_run_level.py` (3 new).

- [x] Unit: a cited objection on a Ready proposal becomes a `VERIFIER_OBJECTION` reason that cites the chunk (`test_a_cited_objection_sends_the_case_to_review_in_enforce`). The gate's routing of a forced review reason is the existing, tested path. *The test plants a generic contract objection, not the 120-day clearance; the live run below caught a real planted fault.*
- [x] Unit: a clean Ready proposal gets no objection and stays Ready; a Needs review proposal is never checked (`eligible` is false).
- [x] Unit: an objection citing an ID outside the packet, or quoting words not in its source, is dropped; with only such objections the case stays Ready.
- [x] Unit: an outage (provider errors) or output still invalid after one repair gives `VERIFIER_UNAVAILABLE` in enforce (none in shadow); `VERIFIER_MODE=off` writes one "off" line and runs nothing. *A refusal takes the same `except` path; it has no test of its own.*
- [x] Unit: with `VERIFIER_MODE=shadow` an objection is recorded but adds no forced reason.
- [ ] Unit: a redelivered pass reuses the stored verdict. *The verdict lives in the `PassSummary`, which `AgentChecker.check` already reuses when a pass finished (`load_summary`); no new test drives a redelivery through the verifier.*
- [x] Unit: the verifier uses the shared `StructuredCaller` with `ProviderStrategy(..., strict=True)` on `Role.VERIFIER`; the reader's 260 tool tests pass after the move.
- [x] Unit: the evidence packet carries no route, reason code or sentence of the agent's.
- [x] Unit: changing `roles.verifier.primary.model` swaps the model with no code change; a verifier primary equal to the agent's fails config validation ("a different model").
- [x] Unit: reasoning blocks are written as `verifier_thought` and masked by `RunTrail` (no NIC); the API returns no verifier thought text when thoughts are hidden.
- [x] Unit: a verdict from the fallback model is marked (`fallback`), and `verifier_end` says so.
- [ ] Web: rendered in a browser. *Kept-Ready path seen in Chrome on 2026-12-02 (`clean-01`, TB-2026-0554): the Second check step on the Live board and on Agent steps, item titles (fixed that day; IDs showed before), model, time and cost. The objection path (⚠ items, "Sent to review", the review-screen link) is not yet seen: in both `broken-02` mutant runs the agent itself caught the old clearance, so no Ready proposal reached the check.*
- [ ] Integration (`make test-integration`): not added. *The workflow pipeline integration suite has 44 failures from SPEC-30 that predate this spec.*
- [x] Langfuse (live, local): `verify_ready` (evaluator, score `verifier.objections` 0) inside the case's one trace, its `verify_ready.model_call` step and the `chat` generation on `gpt-6-luna` with the system prompt, the evidence packet (NIC number and date of birth hidden) and the strict verdict; $0.0011 (TB-2026-0554, 2026-12-02).
- [ ] Bake-off: `make eval-verifier-bakeoff` built (config per candidate, comparison report); not run (real model calls).
- [ ] Evaluation: `gate-trust-agent-dates.patch` built (blinds `check_issue_age` and the gate's `DOCUMENT_TOO_OLD`; dry-run applies); not run.
- [ ] Evaluation: full dataset with the verifier on; not run.
- [x] `make check` passes (1,225 Python and 303 TypeScript tests before the last three tests were added).

**Live check, real model (2026-11-30).** The scripted Kasun Ready run, then the real `verifier` role (`gpt-6-luna`, high, through the model layer): a valid strict verdict in 19.8 s for $0.001058. It objected to `agency.emergency_contact` ("the phone number is not found"), citing the email-body document, and passed the other four items. The objection is correct: the fixture's phone field is `not_found`, yet the scripted agent called the item satisfied. luna returned no reasoning summary on that call, so the UI's "This model does not report its reasoning" line applies to it.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): verifier verdict, trail events and objection code` | `packages/contracts/`, generated files |
| 2 | `refactor(llm): share the structured caller between reader and verifier` | `py-common/llm/structured.py`, `read_document/model.py`, tests (no behaviour change) |
| 3 | `feat(models): swappable verifier role (OpenAI, reasoning on) and prompt` | `config/models.yaml`, `prompts/verifier/`, `prompts/bundle.json` |
| 4 | `feat(agent): second check before Ready, shadow and enforce modes` | `agent/verifier.py`, `checking.py`, `agent/persist.py`, tests |
| 5 | `feat(telemetry): verifier span, trail events and metric` | `py-common/telemetry/`, `agent/events.py`, tests |
| 6 | `feat(web): the second check thinks out loud in the run trail` | `apps/web/src/components/agent-run/`, tests |
| 7 | `test(eval): verifier mutation, report section and model bake-off` | `eval/` |
| 8 | `docs: ADR-0053 and spec status` | `docs/` |

## Agent notes

- Read the current model layer before adding the role (`py_common/llm/config.py` validates roles). Make the call through the shared `StructuredCaller` on `Role.VERIFIER`. Don't build a second client and don't call `with_structured_output` directly: that would skip the layer's retry, fallback, rate limit and cost accounting. Never name a model in code; the role is the only switch.
- Move `StructuredCaller` in its own commit first (commit 2), with the reader's tests proving nothing changed.
- Structured output and reasoning together: the one-shot agent returns `structured_response` and its `messages`. Read the reasoning from the final `AIMessage.content_blocks` (type `reasoning`) with SPEC-33's extractor. Confirm with a recorded Responses API reply in a test fixture that a `json_schema` answer still carries reasoning summary blocks on the pinned `langchain-openai` 1.8.5 (rule 6).
- Not an `after_agent` middleware and not a node in the agent's graph (see the table in "Context to read"): the verifier is a step of the checking pass, so it never shares state with the agent.
- The verdict is stored with the run before the pass returns, so redelivery reuses it (section 4).
- Reuse SPEC-33's reasoning extraction, masking and event store; the verifier's events are the same table and the same component, with new kinds.
- Reuse the citation guard's helpers; do not write a second quote matcher.
- The verifier must not see `recorder.review_requests`, `proposals` or the trail. Build the packet from `extractions`, `checks`, `chunks` and facts only, and test that.
- Use the scripted fake model in tests (rule 5). Real calls happen only in `make eval`.
- Keep the verifier's prompt free of client rules (rule 8): rules come in the packet.
- `VERIFIER_UNAVAILABLE` is a system issue like `TOOL_OUTAGE`. Add it to the gate's system-code list so the review screen marks it as one.

## Review additions

| Source | Requirement | Acceptance | Commit |
| --- | --- | --- | --- |
| Architecture §15 (ASI09) | The objection is decided like any reason; no bulk approve | The review screen test still finds no "approve all" | 6 |
| Architecture §13 | A verdict from the fallback is marked degraded; the verifier's primary is never the agent's primary model | Unit tests on the `degraded` flag and the start-up check | 3, 4 |
| ADR-0052 | The verifier's thoughts follow the agent's rules: masked, plain text, saved, `AGENT_SHOW_THOUGHTS` enforced on the server | Units on masking and the server setting | 5 |
| Rule 12 | The packet and verdict are masked before any span or log | The masking test finds no NIC in the exported span | 5 |
| Architecture §17 | A redelivered pass neither calls the model again nor gives a second verdict | Unit test on verdict reuse | 4 |
| Architecture §15 (5% audit) | Shadow mode proves the verifier before it can change routes | Unit test on `shadow`; dashboard panel comparing objections with later findings | 4, 5 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-30 | Which feature first | This spec first, then SPEC-35, then SPEC-36 | Owner |
| 2026-11-30 | The verifier's provider | OpenAI, in a swappable `verifier` role (config only), with an Anthropic fallback. This replaces the first draft's "other provider" primary; independence comes from a different model, the blind packet and the adversarial brief | Owner |
| 2026-11-30 | The verifier's model size | Small: `gpt-6-luna` at high effort as the default until the bake-off; `gpt-6.1-terra` at medium is the other candidate. The bake-off's result replaces this entry | Owner (default by agent) |
| 2026-11-30 | Placement and call pattern, checked against the LangChain and LangGraph docs and the installed libraries | A separate step of the checking pass (evaluator pattern, no retry loop back to the agent), not `after_agent` middleware; one structured call through the shared `StructuredCaller` with `ProviderStrategy(strict=True)`; thinking written per response, not per token | Agent, on owner's request |
| 2026-11-30 | Rollout | `VERIFIER_MODE` `off` / `shadow` / `enforce`; production starts in `shadow` and moves to `enforce` by owner decision after `VERIFIER_SHADOW_MIN_CASES` | Open (proposed) |
| 2026-11-30 | Show the verifier's thinking | Yes: reasoning summaries on, `verifier_*` trail events, a Second check step on the Agent steps tab and the Live board, an evaluator step with full input and output in Langfuse | Owner |
| 2026-11-30 | Build: are the verifier's codes agent codes | No. `VERIFIER_OBJECTION` and `VERIFIER_UNAVAILABLE` are constants in `lanyard_contracts.proposal`, written only by the verifier; they are not in `AgentReasonCode`, which is offered to the agent's model. (The spec said `AgentReasonCode.VERIFIER_OBJECTION`.) | Agent |
| 2026-11-30 | Build: where the verdict is stored for redelivery | In the `PassSummary` (`verifier: VerifierRecord`), not a new `agent_runs` column: a finished pass is already reused on redelivery (`load_summary`), so the verdict is too | Agent |
| 2026-11-30 | Build: the check's cost | Its calls run in their own ledger and are then added to the run's: case cost and model-call counts include the check, and a verifier fallback never marks the agent's run degraded | Agent |
| 2026-11-30 | Build: the trail's kinds | The spec missed that `agent_run_events.kind` has a check constraint: migration 0020 widens it to the four `verifier_*` kinds (table, row security and API view unchanged) | Agent |
| 2026-11-30 | Build: `gpt-6-luna` and reasoning summaries | OpenAI's model page confirms reasoning, structured outputs and the Responses API, and does not mention reasoning summaries. The UI says "This model does not report its reasoning" when none come back; the live run shows which | Agent |
| 2026-11-30 | Build: the mutation | `gate-trust-agent-dates.patch` blinds both `check_issue_age` and the gate's `DOCUMENT_TOO_OLD`: with only the gate broken, the agent's own `check_dates` still catches `broken-02` and never proposes Ready, so the verifier would not be tested | Agent |
| 2026-11-30 | Build: architecture | §14's prompt table gains `lanyard/verifier/system`; §15 gains a "Second check before Ready" paragraph (the prompt test requires every prompt in §14) | Agent |
| 2026-11-30 | Build: the shadow dashboard | Two panels on the Grafana overview ("Second checks by outcome", "Objections, shadow vs enforce"); the comparison with reviewer findings is read there before the owner switches to enforce | Agent |
| 2026-11-30 | Live check blocked locally | Local agency rule set v2 (created 2026-11-29) marks `agency.emergency_contact` coordinator-only, so no local case can reach Ready and the verifier never runs through the stack (`clean-01` ended Needs review for that reason). Not changed: it may be deliberate. The UI and Langfuse checks wait for the owner's call on that rule | Open |
| 2026-12-02 | Local rule fixed, live check run | Owner said go ahead: agency rule set v3 saved locally through Admin → Rules (Emergency contact no longer coordinator-only), so local cases can reach Ready again. `clean-01` then went Ready end to end with the verifier in `enforce`: kept Ready, 8.2 s, $0.0011; the evaluation passed (wrong-Ready 0). |
| 2026-12-02 | Mutation leaked the age | `gate-trust-agent-dates.patch` first kept the true age in the passing check's detail ("455 days, limit 183"); the agent read it and asked for review. The patch now says only "Within the 183-day limit." Even so, the agent read the issue date itself and asked for review, so `broken-02` cannot reach the verifier with this agent. Showing the objection path needs a Ready proposal the agent gets wrong; open. |
| 2026-11-30 | Open: should a client be able to turn the verifier off | Proposed: no; it is a safety control, like the gate | Open |
