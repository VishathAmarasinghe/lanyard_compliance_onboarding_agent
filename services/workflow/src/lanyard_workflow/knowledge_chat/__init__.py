"""The knowledge test agent (SPEC-31 build 5, ADR-0048).

An admin asks a question about a context (a client or the shared rules only, a country, a
contract type and a date) and the selected policy versions; a read-only agent answers it with
citations, or says that nothing in the selected documents answers it. It runs on the case
agent's model layer, prompt registry and retrieval, with its own prompt
(`lanyard/knowledge/test`) and three read tools, and never sees case data or a write tool.

- `store`: the conversation's rows, the "What I did" steps, and the live notifications.
- `citations`: the same citation check as the case agent; an uncited claim is removed.
- `agent`: the tools and one turn of the agent, inside its budgets.
- `consumer`: the `knowledge.chat.requested` handler (`WORKFLOW_ROLE=knowledge`).
"""

QUEUE = "knowledge.chat.requested"
CHANNEL = "lanyard_knowledge_chat"
RETENTION_DAYS = 30
