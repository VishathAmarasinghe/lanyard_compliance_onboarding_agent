"""Ask the case: the reviewer copilot (SPEC-35, ADR-0054).

A person asks one case a question on its page or review screen. The copilot, a base LangChain
agent in the `WORKFLOW_ROLE=knowledge` process, answers from that case's record only (its
reasons, readings, checks, rules, policy passages and the agent's run trail) with citations, and
may propose actions as cards. It never acts: a card is a row; the person's Confirm runs the
action through the API's own handler, with that person's role and access (rule 8, ASI09).

- `store`: the turn, its live steps and its cards (`knowledge_chats` with `kind = 'case'`).
- `case_data`: read-only loaders for the case, its trail and its readings.
- `actions`: which actions the asker may take now, and what each would cause (code, not model).
- `whatif`: the date checks re-run with one changed input, labelled hypothetical.
- `tools`: the copilot's tools; the case comes from the runtime context, never an argument.
- `agent`: one turn; `consumer`: the `case.chat.requested` queue.
"""

QUEUE = "case.chat.requested"
CHANNEL = "lanyard_case_chat"
RETENTION_DAYS = 30
