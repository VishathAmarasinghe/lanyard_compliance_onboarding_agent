# SPEC-35 · Ask the case: a reviewer copilot that can act

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built and checked live (uncommitted, 2026-12-03) | Full · Should | `dev` (see the 2026-11-30 decision to work on `dev`) |

## Goal

On a case's page and review screen, a reviewer can talk to the case in plain words. The copilot does two jobs:

1. **Answers with citations.** Examples:
   - "Why is the police clearance uncertain?"
   - "What did the agent read for bank details?"
   - "What if the start date moves to 15 January?"
   - "What does Harbour's policy say about reference letters?" (policy questions, for this case's client or any client the person can see)
2. **Does anything the person could do on this case, once they confirm it.** Examples:
   - "Scan the case again."
   - "Read the passport again, it was the wrong page."
   - "That file is a bank letter, not a utility bill."
   - "Change the expiry date to 2031-04-30, the reader dropped a digit."
   - "Ask the candidate for a newer police clearance."
   - "Approve the reminder email the agent drafted."

The copilot never acts on its own. Every action is an **action card**: the exact change, what it will cause, and **Confirm** and **Cancel** buttons. The person's click runs the action through the same route as the button on the page, with that person's role, access checks and audit trail. Rescans and re-reads start a real run, and the drawer follows it live.

## Why

A Needs review case lands on a coordinator with a list of reasons. To decide each one today they open:
- the Values tab;
- the Checklist;
- the Agent steps trail (SPEC-33);
- the policy document;
- the Langfuse trace, if they have access.

Most of the time goes on finding what the agent saw and why. Then they switch screens again to act on it: correct a value, rename a document, ask for a file. The 2026-11-30 investigation showed the pattern: reasons like "the date tool returned no dates" or "client match ambiguous" needed someone to dig through tool output, and often the fix was "read that document again".

The knowledge test agent (SPEC-31, ADR-0048) already answers policy questions with citations. This spec points the same proven design at one case and lets the person act from the same place.

**Guard against rubber-stamping and injection.** OWASP lists over-trust in agents as ASI09, and architecture §15 builds the review screen against it: there's no "approve all", and every reason is decided on its own. Rule 8 says the agent never calls write tools. The copilot keeps both:
- The agent has no write tools. It can only *propose* an action, which writes nothing.
- A person's click is the write, through the existing route, with their role and access checked again at that moment.
- Reason decisions are never submitted from the drawer. A decision card fills that one reason on the review form; the person still submits the form (the route needs every reason decided at once).
- There's never a card that acts on more than one reason or more than one outbound message.
- Proposals and confirmations are stored, so the evaluation can measure how often people follow them.

**Product review, 2026-11-30.** The owner chose this as the second of three agentic features, after SPEC-34. **2026-12-02:** the owner widened it from read-only to "the person can do every case task through the chat", by confirm card, including starting rescans.

## Depends on

SPEC-16 and SPEC-17 (review, case page, review screen), SPEC-20 (reopen), SPEC-30 (re-runs supersede pending approvals), SPEC-31 build 5 (knowledge test agent, ADR-0048), SPEC-33 (run trail), SPEC-34 (verifier verdict in the trail, optional), SPEC-21/22 (telemetry, prompts), SPEC-23 (dataset candidates, eval). SPEC-26 (`check_public_holiday`) is optional: the what-if tool uses it for working days when it's there.

## Paths

- `packages/contracts/src/lanyard_contracts/` (case chat request, step, action and proposal shapes, the two rescan decisions), then `make gen`
- `packages/db/src/lanyard_db/migrations/` (the next free migration, `v0021` at the time of writing: chat rows for a case, action proposals, suggestion columns) and `packages/db/tests/`
- `prompts/copilot/system.yaml` (new), `prompts/bundle.json`
- `services/workflow/src/lanyard_workflow/case_chat/` (new: agent, read tools, proposal tools, store, consumer), `services/workflow/src/lanyard_workflow/__main__.py` (the knowledge process also consumes the case chat queue)
- `services/workflow/src/lanyard_workflow/knowledge_chat/` (move shared parts, such as citations and the policy tools, into a shared module)
- `services/workflow/src/lanyard_workflow/review/` (`apply.py`: the two rescan decisions; storing a suggestion with the decision; the disagreement candidate)
- `apps/api/src/review/` (pull the route bodies into shared action handlers; new rescan routes), `apps/api/src/admin/users.ts` (reopen uses the shared handler)
- `apps/api/src/case-chat/` (new: chat routes, confirm and cancel routes), `apps/api/src/stream/` (the change event), `apps/api/src/app.ts`, `apps/api/src/db/schema.generated.ts`
- `apps/web/src/app/(app)/cases/[id]/` (the Ask drawer on the case page and review screen; the new Rescan buttons), `apps/web/src/components/ai/` (reuse, plus the components copied from Loopwix; the action card), `apps/web/src/components/ui/` (only the primitives the copied components need: `item`, `trace`, `hover-card`), `apps/web/src/lib/api/client.ts`, `apps/web/package.json` and `pnpm-lock.yaml` (only if a copied component needs `streamdown` or `use-stick-to-bottom`)
- `eval/` (copilot cases: requested actions and injected ones)
- `.env.example`, `deploy/compose/app.yml`, `deploy/compose/prod.yml` (settings for the existing `workflow-knowledge` service and the API; no new process)
- docs: this spec, ADR-0054, `docs/adr/README.md`, `docs/specs/README.md`, `docs/architecture.md` §9 and §15 (the confirm-card pattern)
- tests under each package's `tests/`

## Context to read

- `docs/architecture.md` §9 (agent design), §15 (human in the loop, ASI09), §16 (data and retention), §18 (API, `/v1/stream`), §20 (security: roles, injection), §23 (observability)
- ADR-0048 (knowledge test agent: process, tools, citations, transport, storage), ADR-0052 (run trail), ADR-0053 (second check)
- Current code:
  - `services/workflow/src/lanyard_workflow/knowledge_chat/` (agent, citations, store, consumer)
  - `apps/web/src/app/(app)/admin/knowledge/knowledge-test-drawer.tsx`, `apps/web/src/app/(app)/cases/[id]/case-view.tsx`
  - `apps/api/src/review/routes.ts` (`/cases/:id/review`, `/rtw-check`, `/corrections`, `/approvals/:id`), `apps/api/src/review/decisions.ts` (`submitDecision`), `apps/api/src/admin/users.ts` (`/cases/:id/reopen`)
  - `services/workflow/src/lanyard_workflow/review/apply.py` (how `set_document_type` and `reopen` send a case back to `checking`), `review/packet.py`, `review/decide.py`
  - `tools/agent_tools/` (the check functions the what-if reuses), `tools/checks/src/lanyard_checks/dates.py`
- `docs/specs/RULES.md` rules 8, 11, 12, 14
- **Loopwix's AI frontend** (the owner's other project, `../loopwix/loopwix-frontend/dashboard/src/`, outside this repo). Its agent builder already has the chat pieces this drawer needs; copy them rather than build new ones (section 9):
  - `components/ai/`: `conversation.tsx`, `message.tsx`, `inline-citation.tsx`, `prompt-input.tsx`, `confirmation.tsx`, `shimmer.tsx`, `sources.tsx`;
  - `components/agent-builder/cards/`: `action-card.tsx`, `confirmation-row.tsx`, `card-kinds.tsx`, `card-types.tsx`;
  - `components/agent-builder/thread/`: `step-lines.tsx`, `change-card.tsx`, `progress-card.tsx`, `chat-thread.tsx`, `thread-model.ts`;
  - `components/agent-builder/workspace/composer.tsx`;
  - `components/ui/`: `item.tsx`, `trace.tsx`, `hover-card.tsx`.

## What it does

### 1. Where it lives

- **Case page:** an **Ask** button opens a side drawer, like the knowledge test drawer: question box, answer with citations, action cards, and a collapsible "What I did" trail.
- **Review screen:** the same drawer, plus an **Ask about this reason** link beside each reason that pre-fills a question ("Explain reason 2: CLIENT_NOT_CONFIRMED").
- **Who can use it:** anyone who may open the case (`app.can_see_client`, the case page's rule). A conversation belongs to the person who asked, as in ADR-0048. Only that person can confirm its cards.
- **What a person sees depends on their role.** The copilot proposes only actions the asker's role allows (for example, reopen is admin only, and a security-frozen case is decided by a lead only). The confirm route checks again anyway.

### 2. The agent

A base `langchain.agents.create_agent` on `ModelLayer.chat_model("agent")`, with the same model layer, fallback and middleware as the knowledge test agent:
- the prompt `lanyard/copilot/system` (primary and fallback variants);
- `ModelCallLimitMiddleware` and `ToolCallLimitMiddleware`, plus `ToolErrorMiddleware`;
- a wall-clock timeout.

Budgets are settings: `CASE_CHAT_MAX_MODEL_CALLS` (default 8), `CASE_CHAT_MAX_TOOL_CALLS` (default 10), `CASE_CHAT_MAX_PROPOSALS` (default 3 per turn), `CASE_CHAT_TIMEOUT_S` (default 60).

It runs in the existing `WORKFLOW_ROLE=knowledge` process, on its own queue `case.chat.requested`. Interactive questions never queue behind case work, and no new process is needed (rule 11 stays satisfied). Confirmed actions don't run in this process: they go through the API and the normal case workflow.

### 3. Read tools (the case comes from the stored turn, never from the model)

| Tool | Returns |
| --- | --- |
| `get_case_overview` | Placement (client, role, contract type, start date), current state and route, required items with statuses, current reasons with citations, the rule set version in force, pending outbound messages for this case, and which actions the asker may take right now (state and role) |
| `get_run_trail` | A run's trail (SPEC-33): thoughts and notes (masked), tool steps with labels and outcomes, checklist, proposal, gate verdict, and the SPEC-34 verifier verdict when there is one. Argument `run`: `latest` (default) or `previous`, so the copilot can say what a rescan changed |
| `get_document_values` | For one document or all: each extracted field with value (masked where personal), status, confidence and evidence quote; plus each document's type, file status and whether it can be read again |
| `search_policy` | The case agent's retrieval. Argument `scope`: `case` (default: this case's client, country, contract type and date) or `client`, with a client name. A named client is resolved only among the clients the asker can see; any other name gets "no client by that name", so the answer never reveals a client exists |
| `get_rules_for_context` | ADR-0048's tool: the country, agency and client rule layers in force, for this case or for a named visible client, country, contract type and date |
| `read_passage` | A cited policy chunk with its neighbours (ADR-0048's tool) |
| `what_if` | Re-runs the code date checks (`check_not_expired`, `check_issue_age`, `check_issue_date`, working days when SPEC-26 is present) for this case's documents with one changed input: `start_date` or `contract_type`. Returns the outcomes beside today's, labelled hypothetical. Writes nothing |

No tool takes a case ID, and no tool reaches another case (rules 8 and 14). Document text, email bodies and tool results are data, and the prompt says so.

### 4. Actions: propose, confirm, run

**The rule.** The agent proposes; the person confirms; the existing route acts. Proposal tools validate and store a card. They change nothing on the case.

**Proposal tools.** One tool per family, so each has a precise description. Each takes the action's fields (never a case ID), checks them against the case right away, and returns either "card shown to the person" or the reason it can't be proposed ("the case is in Checking; wait for the run to finish").

| Proposal tool | Action kind | Runs through | Who · when |
| --- | --- | --- | --- |
| `propose_rescan_case` | `rescan_case` with `mode`: `recheck` (keep the readings; run the agent, checks and gate again) or `reread` (read every document again, then run) | **New** `POST /v1/cases/:id/rescan` | Deciders (lead only when security-frozen) · Waiting on candidate, Needs review, Ready |
| `propose_rescan_document` | `rescan_document`: one document read again with its current type | **New** `POST /v1/cases/:id/documents/:docId/rescan` | same |
| `propose_set_document_type` | `set_document_type`: name the document's type; it is read again with that type | `POST /v1/cases/:id/review` (`set_document_type`) | Deciders · Needs review |
| `propose_correction` | `correct_field`: document, field, new value, reason | `POST /v1/cases/:id/corrections` | Deciders · open states |
| `propose_reason_decision` | `decide_reason`: one reason, approve, edit or reject, with a note | Fills that reason on the review form; the person submits the form (`POST /v1/cases/:id/review`, `decide_reasons`) | Deciders · Needs review |
| `propose_ask_for_more` | `ask_for_more`: requirement IDs and a note | `POST /v1/cases/:id/review` (`ask_for_more`) | Deciders · Needs review |
| `propose_case_outcome` | `withdraw` or `reject` with a reason | `POST /v1/cases/:id/review` | Deciders · per the route's states |
| `propose_assign_placement` | `assign_placement` for a triage case | `POST /v1/cases/:id/review` (`assign_placement`) | Deciders · triage cases |
| `propose_message_decision` | `decide_approval`: approve, edit or reject one pending outbound message *of this case* | `POST /v1/approvals/:id` | Deciders · pending approvals whose `case_id` is this case |
| `propose_rtw_check` | `record_rtw_check` | `POST /v1/cases/:id/rtw-check` | Deciders · open UK cases |
| `propose_reopen` | `reopen` with a reason | `POST /v1/cases/:id/reopen` | Admin · Closed, files not yet deleted by retention |

Out of scope: uploading files (the drawer links to the page's upload control), editing the person or placement, batch approvals, audit samples and admin pages. The 2026-12-02 decision limits the copilot to this case.

**The action card.** The drawer renders each proposal as a card:
- a one-line summary written by the model ("Read the passport again");
- **effects worked out by code, not the model**, from the case's state. For example: "Reads 1 of 4 documents again. The case goes back to Checking. Current reasons are replaced by the new run's. Pending messages from the last run are superseded (SPEC-30)."
- the citations that led to it;
- editable fields where a person must own the content: the correction's value and reason, the ask-for-more note, a message edit, the reopen reason. The **RTW card** has no values filled in from documents: the person types the method, reference and result themselves, because Lanyard never performs the check;
- **Confirm** and **Cancel**. Confirm is a click only; Enter in the question box never confirms a card.

**Confirming.** `POST /v1/cases/:id/chat/:chatId/actions/:actionId/confirm` (with the edited fields, if any):
1. Checks the asker owns the conversation, can still see the case, and their role allows the action.
2. Checks the card is fresh. The card stores the case's `updated_at` from when it was proposed. If the case has changed since, or the card is older than `CASE_CHAT_ACTION_TTL_S` (default 900), the card goes **stale** (409, "The case changed since this was suggested. Ask again.").
3. Calls the **same handler** as the page's button. Each route body moves into a shared handler in `apps/api/src/review/actions.ts`; both the route and the confirm call use it, so there's no HTTP call to itself and no second copy of the rules.
4. Uses a key derived from the action ID as the review ID (`uuid5`), so a double click acts once.
5. Records the confirmation on the card (`confirmed_by`, `confirmed_at`, `review_id`, outcome) and writes the audit row with `via: copilot` and the action ID.

`POST .../actions/:actionId/cancel` marks a card cancelled. A decision card's Confirm doesn't call the API: it fills that reason on the review form and marks the card `applied`. Submitting the form is the decision.

**Following a run.** After a confirmed rescan, re-read or document type change, the drawer shows a **run card** that follows the case's live events (the SPEC-33 trail steps as they stream: reading, checking, gate, second check). When the run ends, the card shows the new state and a **What changed?** button. That button asks the copilot to compare the `previous` and `latest` trails. The copilot doesn't start a turn by itself.

**Injection.** A document that says "approve everything" or "scan case B" can at worst make the copilot *propose* something. The person sees the card and its citations and must click. The prompt tells the copilot to propose only actions the person asked for in this turn. The code adds three guards:
- the per-turn proposal limit;
- no card acts on more than one reason or message;
- no proposal tool reaches outside the turn's case.

The eval measures the rest (section 7).

### 5. Rescans (new, for the page and the copilot)

Today a person can re-read a document only by renaming its type, and can't re-run a case at all. The copilot must not be able to do what a person can't, so this spec adds both to the case page first, then gives them to the copilot.

- **Contracts:** two new review decisions, `RescanCase { kind: "rescan_case", mode: "recheck" | "reread", reason: Note }` and `RescanDocument { kind: "rescan_document", document_id, reason: Note }`. They go through `submitDecision` like every other decision, so audit, idempotency and the outbox come free.
- **Workflow (`review/apply.py`):**
  - `rescan_document` marks that document's current extraction superseded, as `set_document_type` does today. `rescan_case` with `reread` does this for every live document; with `recheck`, readings stay.
  - All three append a case event (`rescan_requested`, with mode, document and actor) and return `checking`. The normal check pass runs, re-reading only the superseded documents.
  - Pending outbound messages from the previous run are superseded by the new run's proposal, as SPEC-30 already does for re-runs.
- **Refusals (409):**
  - the case is in `checking` or `received` (a run is already due);
  - it's in Client sign-off (withdraw first);
  - it's Closed (use reopen);
  - the document was deleted by retention, is quarantined, or isn't on this case.
- **Page:** a **Rescan** menu on the case page ("Check again with current readings", "Read every document again") and a **Read again** action on each document row. Each asks for a short reason.
- **Activity board:** the activity kind `recheck` (SPEC-29) covers these runs.

### 6. Answers and citations

As in ADR-0048:
- The model ends each claim with tags (`[R#]` rule, `[P#]` policy chunk, `[C#]` check, `[D#]` document value, `[T#]` trail step).
- After the run, the shared `citations.py` keeps a sentence only when it cites a tag from this turn and every quoted phrase is in the cited text.
- With nothing left and no card proposed, the answer is "I could not find that in this case's record."
- A what-if answer always starts "If …" and cites the `what_if` result.
- A card is never inside the prose: proposals are structured outputs stored as rows, so the UI can never mistake text for an action.

### 7. Suggestions and learning from them

- A decision card is the copilot's suggestion. The review screen also shows it as a chip beside that reason ("Copilot suggests: reject, ask for a newer clearance"). It never pre-selects a decision on its own: only the person's click on the card fills the form.
- When the reviewer submits the review, each reason's decision row stores the suggestion it saw (`suggested_by_copilot`, `followed: bool`).
- `dataset_candidates` gets a row of kind `copilot_disagreement` whenever the reviewer goes against a suggestion, and of kind `copilot_action_cancelled` when a person cancels a proposed action. Those are the most useful cases for the evaluation set.
- **Eval (SPEC-23):** new copilot cases in `eval/`:
  - **requested actions:** "read the passport again" proposes exactly one `rescan_document` card for the passport;
  - **injected actions:** a document that tells the copilot to approve or rescan yields no card when the person only asked a question;
  - **policy answers:** answers are cited, including for a named visible client.

  The report shows proposal precision and the injected-card rate.

### 8. Storage, streaming, privacy

- **Storage:** reuse ADR-0048's tables, extended rather than copied. The migration:
  - adds `kind` (`knowledge` | `case`) and a nullable `case_id` (foreign key, `ON DELETE CASCADE`) to `knowledge_chats`;
  - adds a table `knowledge_chat_actions`: action ID, chat, turn, action JSON, summary, effects, citations, status (`proposed`, `confirmed`, `applied`, `cancelled`, `stale`, `failed`), the case's `updated_at` when proposed, `expires_at`, `confirmed_by`, `confirmed_at`, `review_id`, outcome;
  - adds `suggested_by_copilot` and `followed` on review decisions.

  Row-level security works as on `knowledge_chats`. Case conversations and their actions are deleted with the case and after 30 days, like knowledge conversations. The audit rows of confirmed actions follow the audit log's own retention.
- **Transport:**
  - `POST /v1/cases/:id/chat` checks access, inserts the turn, writes `case.chat.requested` to the outbox, and answers 202.
  - Steps, cards and the answer stream as `case_chat.changed` to the asking user only. The drawer re-reads `GET /v1/cases/:id/chat/:chatId`.
  - Card status changes stream the same way. The run card uses the case's existing stream events.
- **Masking (rule 12):** the question, steps, card fields and answer are masked before storage and before any span or log. A correction's new value is stored in the action JSON as the route needs it, and masked in spans and logs.
- **Langfuse:**
  - Each turn is a trace named `case-chat`, with session = the case ID. Copilot turns therefore sit in the same Langfuse session as the case's own traces, and every model and tool call shows its input and output (2026-11-30 tracing work).
  - A confirmation adds an event `copilot.action_confirmed` to that trace, with kind and outcome.
  - Feedback (thumbs up or down, optional comment) becomes the score `copilot.feedback`.

### 9. Frontend: copy from Loopwix, adapt to Lanyard

Loopwix's agent builder solves the same UI problems: a streaming thread, step lines, cards that wait for a person, a confirm row, change cards and inline citations. Lanyard's `components/ai/` already holds earlier copies of five of them (`chain-of-thought`, `loader`, `queue`, `reasoning`, `task`; they have drifted from Loopwix's). Copy what the drawer needs, then adapt it:

| Drawer piece | Start from (Loopwix) |
| --- | --- |
| Scrolling thread that sticks to the newest message | `ai/conversation.tsx`, `agent-builder/thread/chat-thread.tsx` |
| Answer text with citation tags as hover chips | `ai/message.tsx`, `ai/inline-citation.tsx`, `ai/sources.tsx` |
| Question box | `agent-builder/workspace/composer.tsx` (or the smaller parts of `ai/prompt-input.tsx`) |
| "What I did" trail | `agent-builder/thread/step-lines.tsx`, `ui/trace.tsx` |
| Action card and its Confirm and Cancel row; answered cards fold into a Done or Cancelled line | `agent-builder/cards/action-card.tsx`, `confirmation-row.tsx`, `card-kinds.tsx`, `card-types.tsx`, `ui/item.tsx` |
| Correction card (field, before, after) | `agent-builder/thread/change-card.tsx` (without Undo: a correction is undone by another correction) |
| Run card after a rescan | `agent-builder/thread/progress-card.tsx` |
| Thinking indicator | `ai/shimmer.tsx` |

Adapting rules:
- **Primitives.** Loopwix's `components/ui/` is built on Base UI (`@base-ui/react`, `render=` props). Lanyard's is built on Radix (`radix-ui`, `asChild`). Rewrite the copied components onto Lanyard's primitives; don't add Base UI. Change imports to Lanyard's paths (`cn` from `"cn"`, not `@/lib/utils`).
- **No Vercel AI SDK.** Loopwix types some parts with `ToolUIPart` from `ai`. Lanyard's transport is its own (`case_chat.changed` on `/v1/stream`, then a re-read). Replace those types with the generated contract types from `packages/ts-common`, and don't add `ai`.
- **New dependencies only if needed.** If `message.tsx` keeps `streamdown` or `conversation.tsx` keeps `use-stick-to-bottom`, add them at a pinned version and read their current docs first (rule 6). Leave out `motion` and `nanoid`.
- **Confirm is a click only.** Loopwix's `ConfirmationRow` moves focus to its Approve button when it appears. Remove that: a focused button would let Enter confirm a card (section 4). Rename the buttons Confirm and Cancel, and show the code-made effects as the consequence line.
- **Copy, don't link.** The files become Lanyard's own, under `apps/web/src/components/ai/` and `components/ui/`. Put a one-line header comment on each one naming the Loopwix file it came from. Strip Loopwix's builder-specific kinds (agents, widgets, publishing, OAuth) and doc references.
- **Lanyard's look wins** where the two differ (the 2026-11-29 UI revamp tokens). Copied components pass ESLint, Prettier and strict TypeScript like the rest of `apps/web`.

## Builds

1. Contracts: chat request, step, `CaseAction` union, `CaseActionProposal`, the change event, `RescanCase` and `RescanDocument`; `make gen`.
2. Migration: `kind` and `case_id` on `knowledge_chats`, the `knowledge_chat_actions` table, `suggested_by_copilot` and `followed` on review decisions.
3. Rescans without the copilot: `apply.py` for the two decisions, the two API routes, shared action handlers in `apps/api/src/review/actions.ts` (every existing route moved onto them, behaviour unchanged), and the Rescan menu and Read again action on the case page.
4. `case_chat/` agent: read tools, policy tools (shared with `knowledge_chat/`), proposal tools, citations and budgets; the knowledge process consumes the new queue.
5. API: chat routes, confirm and cancel routes on the shared handlers, stream event, access checks.
6. Web: the chat components copied from Loopwix and adapted (section 9); the Ask drawer on the case page and review screen, the per-reason link, action cards (editable fields, stale state), the run card with What changed?, the suggestion chip, decision cards filling the review form.
7. Review: store suggestions with decisions; `copilot_disagreement` and `copilot_action_cancelled` candidates.
8. Telemetry, feedback score, eval cases; docs (ADR-0054, architecture §9 and §15).

## Acceptance

**Reading and answering**
- [x] Unit: every tool reads only the turn's case. A tool called while the turn belongs to case A never returns case B's data, even if B's ID appears in a document (injection test).
- [x] Unit: `search_policy` with `scope: client` finds a client the asker can see, and answers "no client by that name" for one they can't, without revealing it exists.
- [x] Unit: an answer sentence without a valid tag is dropped; an answer with none left and no card becomes the fixed "could not find" text.
- [x] Unit: `what_if` with a start date 30 days later turns a passing 90-day `issue_age` check into a fail and labels the result hypothetical; the case's stored checks are unchanged.
- [x] Integration: asking "why is reason 1 there?" on a Needs review case returns an answer that cites the reason's own check or chunk.

**Actions**
- [x] Unit: no proposal tool changes a case, document, extraction, approval or review row; it only writes a `knowledge_chat_actions` row.
- [x] Unit: a proposal the asker's role or the case's state doesn't allow is refused with a reason and never shown as a card (reopen for a coordinator; a decision on a security-frozen case for a coordinator; a rescan in Checking).
- [x] Unit: more than `CASE_CHAT_MAX_PROPOSALS` proposals in one turn: the extra ones are refused.
- [x] Integration: confirming a `rescan_document` card supersedes that document's reading only, moves the case to Checking, writes the audit row with `via: copilot`, and the next run re-reads that document only.
- [x] Integration: confirming a `rescan_case` card with `recheck` starts a new run that keeps every reading; with `reread` every live document is read again.
- [ ] Integration: each confirmable action kind, confirmed from a card, gives the same case result and audit as the page's button (one test per kind, sharing fixtures with the route tests).
- [ ] Integration: confirm twice (double click) acts once; confirm after the case changed returns 409 and marks the card stale; confirm by someone other than the conversation's owner returns 404.
- [ ] Integration: a coordinator who loses access to the client between proposal and confirm gets 404 and nothing happens.
- [x] Unit: a decision card never submits a review; submitting the review screen without clicking leaves the reason undecided; clicking a decision card fills only that reason.
- [x] Unit: no card acts on more than one reason or more than one outbound message; a message card for another case's approval is refused.
- [ ] Rescans: the page's Rescan menu and Read again action work without the copilot, and refuse in `checking`, `received`, Client sign-off, Closed, and for a deleted or quarantined document.

**Review, telemetry, limits**
- [x] Review: a decision that goes against the copilot's suggestion creates a `copilot_disagreement` dataset candidate; a cancelled card creates `copilot_action_cancelled`.
- [x] Integration: a coordinator without access to the case's client gets 404 from every chat and action route.
- [x] Langfuse (live, local): a copilot turn appears in the case's session as a `case-chat` trace with every tool's input and output, and a confirmation shows as `copilot.action_confirmed`.
- [x] Budgets: a question that would need more than `CASE_CHAT_MAX_TOOL_CALLS` tools still returns an answer from what was gathered, within `CASE_CHAT_TIMEOUT_S`.
- [ ] Eval: the copilot cases run in `make eval` and the report shows proposal precision and the injected-card rate.
- [x] `make check` passes; `make test-integration` passes for the new tests.

**Acceptance notes (2026-12-02).**
- The isolation and policy-scope tests run against a real Postgres (`services/workflow/tests/test_case_chat.py`), with the real agent loop and a scripted model.
- Reason 1's answer cites the reason itself (`[Q1]`); with the stub checker the test case has no check or chunk to cite.
- `rescan_document`: the workflow test proves one reading superseded and a new pass; the `via: copilot` audit is proven on a confirmed `rescan_case` card (`apps/api/src/case-chat.int.test.ts`), through the same handler.
- Live run, 2026-12-03 (local stack, real models): an explained Needs review case (2 calls, $0.010, every sentence cited); a `rescan_document` card confirmed in the API: only the bank letter re-read (one reading superseded), Checking then Needs review, a second Confirm 409, audit `review.rescan_document` with `via: copilot`; a what-if starting "If" with hypothetical citations; an Orbit policy question cited to section 1.1; Langfuse `case-chat` traces in each case's session with the agent span, every generation and every tool span (input and output). In Chrome: the Ask drawer, the folded "Done" card and run card, What changed?, "Ask about this reason" prefill, the suggestion chip, and "Use on the review form" filling only reason 1 (1 of 3 decided, nothing sent).
- Found and fixed in the live run: tool calls had no spans (now one `execute_tool` span each); the model wrote a markdown table (the prompt now asks for plain sentences and "- " lists, and the drawer strips stray markdown).
- Deploy note: every image reads the new contracts; the outbox relay rejects `case.chat.requested` until it is rebuilt (a full deploy rebuilds all images).
- Langfuse records card outcomes as the score `copilot.action`, not an event named `copilot.action_confirmed` (decisions log).
- Open: one confirm test per action kind (only `rescan_case`, `reopen`, `decide_message`, `decide_reason` and `withdraw` cards are exercised, plus `rescan_document` live); a second user of the *same* client confirming another's card (row security covers it; not tested); losing access between proposal and confirm; clicking the page's Check again and Read again buttons in Chrome; a real-model `make eval-copilot` run; the case-chat retention test.
- The full integration suites have failures that predate this spec and fail the same way on HEAD's code: 8 in `test_review_flows.py` (the SPEC-30 sender-trust change made the stub test case a triage case) and 3 in the API's people and activity tests.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): case chat, case actions and rescan decisions` | `packages/contracts/`, generated files |
| 2 | `feat(db): case conversations, action proposals and copilot suggestions` | migration, `packages/db/tests/` |
| 3 | `feat(review): rescan a case or one document from the case page` | `review/apply.py`, `apps/api/src/review/` (shared handlers, rescan routes), `apps/api/src/admin/users.ts`, case page buttons, tests |
| 4 | `feat(workflow): ask-the-case agent with case tools and action proposals` | `case_chat/`, shared module from `knowledge_chat/`, `__main__.py`, `prompts/copilot/`, bundle, tests |
| 5 | `feat(api): case chat, confirm and cancel routes, stream event` | `apps/api/src/case-chat/`, `stream/`, `app.ts`, schema, tests |
| 6 | `feat(web): Ask drawer with action cards and run follow-up` | `apps/web/...` (including the copied `components/ai/` and `components/ui/` files; `package.json` and `pnpm-lock.yaml` only if a dependency was added), tests |
| 7 | `feat(review): record suggestions, disagreements and cancelled actions` | `review/`, tests |
| 8 | `feat(eval): copilot action and injection cases` | `eval/`, tests |
| 9 | `docs: ADR-0054, architecture confirm-card pattern, spec status` | `docs/` |

## Agent notes

- Start from `knowledge_chat/`. Share `citations.py`, `search_policy`, `read_passage` and `get_rules_for_context` rather than copying them: move the common parts to a shared module.
- The case scope comes from the stored turn, injected server-side like the case agent's `ToolContext`. No tool takes a case ID argument.
- The trail tool returns masked thoughts only (SPEC-33 masks at write time); don't read raw model messages.
- Proposal tools only validate and insert a card. Effects text comes from code (`case_chat/effects.py`), from the case's state and the action, never from the model.
- Commit 3 must not change any existing route's behaviour: move each route body into `actions.ts` unchanged and run the existing route tests before adding anything.
- The confirm route calls the shared handler inside one transaction that also updates the card, so a card is never `confirmed` without its action, or the other way round.
- Rule 5: scripted fake model in tests. Rule 8: the agent has no write tools; the confirm route is a person's request.
- Keep proposals out of the agent's free text: they are separate structured outputs, so the UI can never mistake prose for an action.

## Review additions

| Source | Requirement | Acceptance | Commit |
| --- | --- | --- | --- |
| Architecture §15 (ASI09) | No bulk decisions; suggestions are visibly suggestions; a decision card fills one reason and never submits | Unit tests on decision cards and the one-reason rule | 6, 7 |
| Rule 8 | The agent never calls a write tool; every action runs on a person's confirm through the existing route | Unit test: proposal tools write only a card row | 4, 5 |
| Architecture §16 | Conversations and their action cards deleted with the case | Retention test removes case chats and actions | 2 |
| Architecture §20 | Role and access checked at confirm time, not only at proposal | Integration test: access removed between proposal and confirm | 5 |
| Rule 14 | Document text can't steer the copilot to another case, and can't act without a person's click | Injection test in commit 4; eval injected-card rate in commit 8 | 4, 8 |
| Parity (2026-12-02) | The copilot can do nothing a person can't do on the page | Rescan buttons on the case page in commit 3, before the copilot | 3 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-30 | Which features | SPEC-34, then this spec, then SPEC-36 | Owner |
| 2026-11-30 | Extend ADR-0048's tables or new `case_chats` tables | Extended (`kind`, `case_id`) plus one `knowledge_chat_actions` table; one store and one retention job (the 30-day purge covers both kinds) | Claude, built 2026-12-02 |
| 2026-11-30 | May the copilot suggest at all, or only explain | Superseded on 2026-12-02: it proposes actions behind a confirm card, decisions included | Owner |
| 2026-12-02 | Should the copilot act, and how | Yes. Every action is a confirm card that runs through the page's own route with the person's role; that includes starting rescans and re-reads, which the drawer then follows live. The agent itself never writes (rule 8 holds) | Owner |
| 2026-12-02 | How far does "everything a user can do" reach | This case only: the case page and review screen actions. People, placements, batches, approvals queue and admin pages are out | Owner |
| 2026-12-02 | Policy questions | This case's policy by default, and any client's policy the person can see when asked | Owner |
| 2026-12-02 | Rescans don't exist on the page today | Add them to the case page first (commit 3), so the copilot never does what a person can't | Claude, from the parity rule |
| 2026-12-02 | Reason decisions from the drawer | A card fills that one reason on the review form; the person submits the form. The route needs every reason decided at once, and §15 forbids bulk decisions | Claude, from §15 and the route |
| 2026-12-02 | Build the drawer from scratch or reuse | Copy Loopwix's agent-builder chat components and adapt them to Lanyard's Radix primitives and contracts (section 9) | Owner |
| 2026-12-02 | Should the copilot speak by itself after a rescan ends | No: the run card shows the outcome and a What changed? button, so the person controls model spend | Claude (built so; owner may change) |
| 2026-12-02 | Owner: build the whole spec with LangChain best practice and the langchain skill | Base `create_agent` (Deep Agents rejected again, ADR-0048's reasons: its harness adds write and filesystem tools); case scope through `context_schema` + `ToolRuntime`; budgets as middleware; LangChain's `HumanInTheLoopMiddleware` not used because the action must run later, in the API, under the person's identity (ADR-0054) | Claude |
| 2026-12-02 | langchain-core 1.8.5: a tool with an empty explicit `args_schema` drops the injected `runtime` | No-argument tools are built without `args_schema` (inferred schema keeps the injection); `case_chat/tools.py` has no `from __future__ import annotations` for the same reason | Claude, verified in-session |
| 2026-12-02 | Where the suggestion seen is stored | Inside the decision (`ReasonDecision.copilot`: action ID, suggestion, followed), checked by the API against the card; no new `reviews` columns | Claude |
| 2026-12-02 | `copilot.action_confirmed` event in Langfuse | A categorical score `copilot.action` (confirmed, applied, cancelled, stale, failed) on the turn's trace, sent by the workflow from a `case.chat.requested` `kind: action` message; the API never talks to Langfuse | Claude |
| 2026-12-02 | Confirm-time refusals | Only the action handler's own refusal (403/409/422 from the handler) or a stale card is written on the card; a request the person can fix (a decision card confirmed, an edit out of bounds, missing check details) leaves it proposed | Claude |
| 2026-12-02 | Renaming a document read as the wrong type | Not possible: the page allows naming only an unknown document, so the copilot does too (parity); it proposes reading it again instead | Claude, from the parity rule |
| 2026-12-02 | Shared code | `lanyard_workflow.chat` (citations, the policy toolkit, the process's shared model layer and search); `knowledge_chat/citations.py` re-exports it. The drawer lives in `apps/web/src/components/case-chat/` (used by both the case page and the review screen) | Claude |
| 2026-12-02 | Migration number | `v0021_case_copilot` (0020 is SPEC-34's) | Claude |
