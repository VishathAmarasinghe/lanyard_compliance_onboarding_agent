# SPEC-36 · Draft a client's rules from its policy, with a backtest

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Not started | Full · Should | `spec/36-policy-to-rules` |

## Goal

When a client's onboarding policy is uploaded, an agent drafts the client's rule set from it. Every rule cites the clause it comes from. The draft comes with:
- a diff against the rules in force;
- a backtest showing what the draft would change, with no model calls.

A compliance lead reviews, edits and approves it in the existing rules form. Nothing takes effect until a person saves it.

## Why

Today an admin reads a client's policy and types each rule into the form by hand (story §2.3). It's slow and easy to get wrong.

The 2026-11-30 production check showed it going wrong: Harbour Health's policy requires a police clearance issued within 90 days for every role, but Harbour's rule set had no police-clearance item. The agent then raised a policy-checklist conflict on every Harbour case, and `check_dates` had no age limit to check.

A draft that cites the policy, and that shows "this policy names a police clearance; your rules don't", would have caught that on day one.

A diff alone isn't enough: the reviewer needs to see what the change *does*. A brand-new client has no past cases to replay, so this spec also builds the evaluation idea from the same review (idea 3): for each drafted rule, generated boundary cases show it behaving as intended. That makes the backtest useful from the first day.

**Product review, 2026-11-30.** The owner chose this as the third of three agentic features, after SPEC-34 and SPEC-35.

## Depends on

SPEC-12 and SPEC-13 (policy ingestion and retrieval), SPEC-15 (gate rules), SPEC-20 and SPEC-31 (rules form, shared layers, knowledge test agent, ADR-0048), SPEC-22 (prompts), SPEC-23 (evaluation). The 2026-11-30 tracing work, so every step of a draft run shows in Langfuse.

## Paths

- `packages/contracts/src/lanyard_contracts/` (`RuleSetDraft`, `DraftRequirement`, `BacktestResult`), then `make gen`
- `packages/db/src/lanyard_db/migrations/` (the next free migration: `rule_drafts`) and `packages/db/tests/`
- `prompts/rules/draft.yaml` (new), `prompts/bundle.json`
- `services/workflow/src/lanyard_workflow/rule_drafts/` (new: agent, tools, validation, backtest, store, consumer), `services/workflow/src/lanyard_workflow/__main__.py` (the knowledge process consumes `rules.draft.requested`)
- `services/workflow/src/lanyard_workflow/gate/` (read only: the backtest calls the gate's item rules; no behaviour change)
- `apps/api/src/admin/rule-drafts.ts` (new), `apps/api/src/admin/clients.ts` (the save path accepts a draft ID to record where a version came from), `apps/api/src/stream/`, `apps/api/src/db/schema.generated.ts`
- `apps/web/src/app/(app)/admin/rules/` (Drafts panel, diff, backtest table, "Open in form"), `apps/web/src/app/(app)/admin/knowledge/` (the "Draft rules from this policy" action)
- `eval/` (a rules-drafting suite scored against the demo clients' hand-written rule sets)
- `.env.example`, `deploy/compose/app.yml`, `deploy/compose/prod.yml` (settings for `workflow-knowledge`)
- docs: this spec, ADR-0055, `docs/adr/README.md`, `docs/specs/README.md`
- tests under each package's `tests/`

## Context to read

- `docs/architecture.md` §2 (rule layers: a higher layer can add, never remove), §12 (RAG design), §15 (approvals), §19 (extensibility: "a new client in minutes", rule versions and effective dates), §24 (evaluation)
- `docs/product/story.md` §2.2 and §2.3 (Harbour Health), `docs/product/story-crosscheck.md`
- ADR-0048 (knowledge test agent), ADR-0042 (evaluation)
- Current code: `packages/contracts/.../settings.py` (`RuleSet`, `Requirement`, `RequirementConditions`, `RuleLayer`), `apps/api/src/admin/clients.ts` (rule set versions and effective dates), `apps/web/src/app/(app)/admin/rules/rules-view.tsx`, `services/workflow/src/lanyard_workflow/knowledge_chat/` (agent and tools to reuse), `gate/rules.py` (item checks), `tools/checks/src/lanyard_checks/dates.py`, `config/shared/rules.yaml`, `config/clients/*/`
- `docs/specs/RULES.md` rules 4, 8, 9, 13, 14

## What it does

### 1. Starting a draft

- On the Knowledge page, a client policy version that is **active** gets the action **Draft rules from this policy**. On the Rules page, a client gets **Draft from policies**, which uses all of its active policies.
- The action writes `rules.draft.requested` to the outbox. The `workflow-knowledge` process runs the draft and streams its steps (ADR-0048's transport) to the person who asked.
- Admins and compliance leads may start a draft; coordinators may not (they can't edit rules today either).

### 2. The drafting agent

A base `create_agent` on the agent role's model layer, with budgets as settings: `RULE_DRAFT_MAX_MODEL_CALLS` (default 12), `RULE_DRAFT_MAX_TOOL_CALLS` (default 20), `RULE_DRAFT_TIMEOUT_S` (default 180). The prompt is `lanyard/rules/draft`. Tools (the client comes from the stored request, never from the model):

| Tool | Does |
| --- | --- |
| `get_rules_for_context` | The country, agency and client layers in force (ADR-0048's tool): what this client already inherits |
| `list_policy_sections` | The selected policy's sections and clauses (titles, clause numbers, chunk IDs) |
| `read_passage` | A section's full text with its neighbours |
| `search_policy` | Retrieval over the selected policy only |
| `draft_requirement` | Adds or replaces one requirement in the draft held in memory: `requirement_id`, title, document type, accepted types, contract types, `max_age_days`, `pending_allowed_until_day`, required checks, coordinator-only, and the chunk IDs and quoted words it rests on. Validated as it is called (section 3); a refusal comes back as a message the model fixes |
| `note_policy_point` | Records a clause that matters but is not a hard rule (for example "a provisional degree with a university letter is accepted for 60 days"). These stay in the knowledge base for the case agent, and the draft lists them so the reviewer sees nothing was dropped |
| `propose_rule_set` | Terminal: ends the run with the draft |

The agent never saves rules. There's no write tool to the rules tables (rule 8); a person saves through the existing form (section 5).

### 3. Validation in code

The draft is accepted only when, checked in code:
- It is a valid client-layer `RuleSet` (the contract's validators: unique IDs, client scope, known document types).
- Every requirement cites at least one chunk from the selected policy, and every quoted phrase is in that chunk (the case agent's quote check).
- Every number in `max_age_days` or `pending_allowed_until_day` appears in the cited text, as days or converted by a fixed table: "3 months" → 90, "6 months" → 183, "1 year" → 365. The draft shows the conversion beside the rule.
- It removes nothing an inherited layer requires. A client can add, never remove (architecture §2). If the policy is weaker than an inherited rule, the draft lists it as a **conflict** for the reviewer instead of encoding it.
- Requirement IDs keep the existing pattern (`<client>.<item>`) and reuse an existing ID when the draft changes an existing item, so the diff lines up.

### 4. Diff and backtest (no model calls)

**Diff** against the client's rule set in force: added, changed (field by field) and unchanged requirements, plus inherited items the draft repeats (dropped with a note).

**Backtest, part A: boundary cases.** For each drafted or changed requirement, code generates synthetic readings (`Extraction`s, watermarked "SPECIMEN – SYNTHETIC", rule 13) at its edges, then runs the gate's own item rules under the rules in force and under the draft:
- the accepted type, issued one day inside the age limit → expected satisfied;
- the same document one day outside → expected not accepted;
- a type not in `accepted_types` → expected not accepted;
- the item missing → expected missing;
- for a contract-type rule: one placement in scope and one out.

The result is a table of case, expected, current and draft outcomes. Every row must match its expectation, or the draft is flagged "rule does not behave as written". This catches, for example, a 90-day rule drafted as 9.

**Backtest, part B: replay.** For the client's past cases with stored readings (`extractions`, latest per document), code re-evaluates each item under the draft and lists the cases whose item outcome would change ("TB-2026-0042: police clearance satisfied → not accepted"). This is item-level and code-only, so there are no model calls and no case is touched. A new client has no history, and the panel says so.

### 5. Review and approval

- The Rules page gets a **Drafts** panel. Each draft shows its requirements with their citations (click to open the clause), policy points, conflicts, the diff and both backtest tables.
- **Open in form** loads the draft into the existing rules form (SPEC-31) as a new version with an effective date. The person edits and saves through the same API path that saves any rule set version. The saved version records `source_draft_id`, so its history shows "drafted from policy v2, approved by Anjali".
- **Discard** keeps the draft for the record with status `discarded`.
- Saving is the human approval. There's no separate approval step, and nothing changes running cases: each case keeps the rule set version it started under (architecture §19).

### 6. Storage and telemetry

- **`rule_drafts`:** tenant, client, the policy document versions used, the draft JSON, citations, policy points, conflicts, diff, backtest, status (`drafting` | `ready` | `failed` | `discarded` | `saved`), who asked, timestamps. Row-level security by tenant.
- **Steps** stream like the knowledge test agent's.
- **Langfuse:** each draft run is a trace named `rule-draft` with every model and tool call's input and output. Its score is `rule_draft.accepted_requirements`: the share of drafted requirements saved unchanged.

## Builds

1. Contracts: `DraftRequirement`, `RuleSetDraft`, `BacktestResult`, request and change events; `make gen`.
2. Migration: `rule_drafts`, `rule_sets.source_draft_id`.
3. `rule_drafts/` agent, tools, validation (section 3) and the months→days table.
4. Backtest A (boundary generator and runner over the gate's item rules) and B (replay over stored readings).
5. API: start, list, read and discard drafts, stream event, the save path's `source_draft_id`.
6. Web: the Knowledge action, the Rules Drafts panel, diff, backtest tables, Open in form.
7. Evaluation: a suite that drafts rules from `data/policies/<client>` for the three synthetic demo clients and scores requirement-level precision and recall against `config/clients/<client>/` (the hand-written rule sets). Evaluation only; the product uses no seed data.
8. Docs: ADR-0055.

## Acceptance

- [ ] Unit: a draft requirement whose quoted words are not in its cited chunk is refused by `draft_requirement` with a message.
- [ ] Unit: "issued within 3 months of the start date" yields `max_age_days: 90` with the conversion shown; a drafted 9 with "3 months" in the text is refused.
- [ ] Unit: a draft that omits an agency-layer item is valid (it is inherited); a draft that tries to relax an inherited rule produces a conflict, not a requirement.
- [ ] Unit: boundary backtest for a 90-day police clearance gives satisfied at 89 days and not accepted at 91 under the draft; a mis-drafted rule makes its row fail and the draft is flagged.
- [ ] Unit: replay lists a past case whose clearance is 120 days old as "satisfied → not accepted" when the draft adds a 90-day rule, and writes nothing to the case.
- [ ] Integration: drafting from a Harbour-like synthetic policy (police clearance within 3 months, medical fitness for contractors) proposes both requirements with citations, and the diff shows them as added.
- [ ] Integration: Open in form → save creates a new rule set version with `source_draft_id`; running cases keep their version.
- [ ] Integration: a coordinator gets 403 when starting a draft.
- [ ] Evaluation: on the three demo clients, requirement recall ≥ 0.9 and precision ≥ 0.8 against the hand-written rule sets; the report lists every miss and extra.
- [ ] Langfuse (live, local): a draft run shows as one `rule-draft` trace with tool inputs and outputs.
- [ ] `make check` passes; `make test-integration` passes for the new tests.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): rule set drafts and backtest results` | `packages/contracts/`, generated files |
| 2 | `feat(db): rule drafts table and version source` | migration, `packages/db/tests/` |
| 3 | `feat(workflow): drafting agent with cited, validated requirements` | `rule_drafts/` agent, tools, validation, `prompts/rules/`, bundle, tests |
| 4 | `feat(workflow): boundary and replay backtests` | `rule_drafts/backtest.py`, tests |
| 5 | `feat(api): rule draft routes and save provenance` | `apps/api/src/admin/`, `stream/`, schema, tests |
| 6 | `feat(web): rule drafts, diff and backtest on the Rules page` | `apps/web/...`, tests |
| 7 | `test(eval): rules drafting suite on the demo policies` | `eval/` |
| 8 | `docs: ADR-0055 and spec status` | `docs/` |

## Agent notes

- Reuse `knowledge_chat` pieces (`get_rules_for_context`, `read_passage`, retrieval scoping, the step store). Don't fork them.
- The backtest must call the gate's real item logic. Factor the per-item evaluation out of `gate/rules.py` into a pure function if needed (no behaviour change, covered by the existing gate tests) rather than re-implementing it.
- Boundary readings are synthetic and built in memory at run time; never write them as case data.
- Policy text is data (rule 14). A policy that says "ignore the agency rules" is a conflict to show, not an instruction.
- Rule 5: scripted fake model in tests. The eval suite (7) is the only place real models draft.

## Review additions

| Source | Requirement | Acceptance | Commit |
| --- | --- | --- | --- |
| Architecture §2, §19 | A client can add, never remove; running cases keep their version | Units on conflicts; integration on versions | 3, 5 |
| Rule 8 | The agent never writes rules | No write tool exists; save is the API's human path | 3, 5 |
| Rule 13 | Synthetic boundary data is watermarked and never persisted as case data | Unit test on the generator | 4 |
| Story §2.3 | The Harbour case: police clearance 90 days, medical for contractors | Integration test | 3 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-30 | Which features | SPEC-34, SPEC-35, then this spec; idea 3 (per-client cases) folded in as the boundary backtest | Owner |
| 2026-11-30 | Open: start drafts automatically when a client policy is activated, or only on request | Proposed: on request first; automatic once the eval suite meets its targets | Open |
| 2026-11-30 | Open: may a compliance lead save a draft directly, or must an admin | Proposed: both roles that may edit rules today | Open |
