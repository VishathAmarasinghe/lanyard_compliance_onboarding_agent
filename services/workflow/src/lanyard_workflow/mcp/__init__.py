"""MCP connections: any server, AI-reviewed tools, per-client switches (SPEC-19, SPEC-32,
architecture section 19, ADR-0050, ADR-0051).

- `settings`: what every MCP-calling process shares (proxy, private hosts, key, budgets).
- `urlguard`: HTTPS in production, public addresses only, connect to the checked address.
- `transport`: one server over streamable HTTP or SSE, bounded, with clear outcomes.
- `sealing` and `auth`: sealed secrets, the six sign-in kinds, OAuth refresh under a row lock.
- `oauth`: the OAuth sign-in (discovery, registration, PKCE), split across start and finish.
- `registry`: connections, tools (contract, pin, review, approval) and calls in Postgres.
- `gateway`: discovery and every tool call, with the checks in order.
- `review`: the AI review of new and changed tools, with the code guard on Read.
- `agent_tools`: approved read tools as the agent's and the copilot's tools, fenced.
- `rpc` and `resync`: the API's requests and the 6-hourly listing, in the action runner.

Descriptions and results from an MCP server are untrusted data (rule 14): shown to an admin as
plain text, given to a model only fenced, never followed as instructions.
"""
