# ADR-0048 · A read-only knowledge test agent in its own workflow process, streamed as steps

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | The Knowledge page's *Test search* card (SPEC-20 R20-3), kept as an API |

## Context and problem

The Knowledge page's test search returns ranked chunks for one question. An admin setting up a client cannot tell from that whether the agent will answer "how recent must a police clearance be?" correctly from the client's policies. The owner asked for an agent that answers like Loopwix's *Test knowledge* drawer (SPEC-31 build 5): plain-language questions, cited answers, a trail of what it did, and feedback that feeds the evaluation set.

## Decision drivers

- The same grounding as a case: the case agent's model layer (`py_common.llm`, OpenAI with the Anthropic fallback, ADR-0032), prompt registry (SPEC-22), retrieval (`lanyard_search_policy`, ADR-0036) and citation rule (`no_rule_found`).
- Read-only: no case data, no write tools, no MCP tools (rules 8 and 14).
- Bounded cost and time per question.
- A person sees only their own conversations; a coordinator only their clients' scopes.
- Chat load never slows case work.

## Considered options

1. **A base `langchain.agents.create_agent` in a new `WORKFLOW_ROLE=knowledge` process**, three read-only tools, middleware budgets, a citation check after the run; steps written to Postgres and streamed over the existing `/v1/stream`.
2. `deepagents.create_deep_agent` with the same tools.
3. No agent: one model call over the top search results (the old test search plus a summary).
4. Run the agent inside the API (TypeScript).

## Decision

Option 1.

- **Agent.** `create_agent` on `ModelLayer.chat_model("agent")` with the case agent's `with_prompt_variant` middleware (primary and fallback variants of `lanyard/knowledge/test`), `ModelCallLimitMiddleware(run_limit=8, exit_behavior="end")`, `ToolCallLimitMiddleware(run_limit=6)` and the case agent's `ToolErrorMiddleware`, inside a 60 s `asyncio.wait_for`. The budgets are settings (`KNOWLEDGE_CHAT_*`). The tool limit keeps its default `exit_behavior="continue"`: in langchain 1.5.2 `"end"` is only allowed with a single `tool_name`, and `continue` returns an error to the model, which then answers from what it has.
- **Why not Deep Agents** (option 2). The skill's default for a new agent is Deep Agents, and we checked it. Its harness adds planning (`write_todos`), a filesystem (`write_file`, `edit_file`) and sub-agents by default. The spec requires an agent with no write tools and exactly the case agent's model layer and middleware, and the case agent is itself a base `create_agent` (SPEC-13). Turning the harness's defaults off would leave a base agent with extra dependencies. Revisit if the agent needs planning or delegation.
- **Tools.**
  - `get_rules_for_context`: the country, agency and client layers in effect on the chosen date for the client and contract type, as `[R#]` tags (the same data as `get_client_rules`, no case).
  - `search_policy`: the case agent's retrieval, filtered by the selected policy versions (`SearchScope.document_ids`, a Qdrant `MatchAny` on `document_id`), client, country, contract type and date. Hits become `[P#]` tags.
  - `read_passage`: a cited chunk with its neighbours (a Qdrant scroll on the chunk's own collection and tenant), capped at `KNOWLEDGE_CHAT_MAX_PASSAGE_CHARS`.
- **Citations.** The model writes plain text and ends each claim with its tags. After the run, `knowledge_chat/citations.py` keeps a sentence only when it cites a tag from this turn and every quoted phrase is in the cited text (the case agent's `quoted_phrases` and normalisation); kept tags become `[1]`, `[2]`. With nothing left, the answer is "I could not find a rule for that in the selected documents."
- **Transport.** `POST /v1/admin/knowledge/chat` checks the scope and the selection, inserts the turn and writes `knowledge.chat.requested` (`kind: answer`) to the outbox, and answers 202. The knowledge worker writes each step and the answer to `knowledge_chat_turns` and `knowledge_chat_steps`, each with `pg_notify('lanyard_knowledge_chat')`. The API's stream sends `knowledge_chat.changed` only to the user who asked; the drawer re-reads `GET /v1/admin/knowledge/chat/:id`. Steps stream, not tokens: there is no `knowledge_chat.delta`.
- **Feedback.** `POST …/turns/:id/feedback` stores the verdict and writes `kind: feedback` to the same queue; the worker sends it to Langfuse as the score `knowledge.feedback` on the turn's trace. *Save as an evaluation question* adds a `dataset_candidates` row of kind `knowledge_question` (SPEC-23).
- **Storage.** `knowledge_chats`, `knowledge_chat_turns`, `knowledge_chat_steps` (migration 0018), tenant row-level security plus a restrictive policy so a user sees only their own rows. The scheduler deletes conversations after 30 days.
- **Process.** `WORKFLOW_ROLE=knowledge` (`workflow-knowledge` in `app.yml` and `prod.yml`), so a burst of questions never queues behind case work.

## Consequences

- Good: one retrieval and one citation rule for cases and tests, so a test answer predicts a case's citation; bounded cost (shown per turn: "2 model calls · $0.004"); no new transport.
- Good: feedback becomes evaluation data without a manual step.
- Bad: one more container. No token streaming: an answer appears whole after its steps.

## Links

SPEC-31 build 5, ADR-0032, ADR-0036, ADR-0040, ADR-0046, `services/workflow/src/lanyard_workflow/knowledge_chat/`, `prompts/knowledge/test.yaml`.
