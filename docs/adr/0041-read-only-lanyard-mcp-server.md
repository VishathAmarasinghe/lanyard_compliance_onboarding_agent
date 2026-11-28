# ADR-0041 · Lanyard as a read-only MCP server, scoped to one client per token

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | — |

## Context and problem

SPEC-19 R19-5 (scope A8, Should) asks for Lanyard's own MCP server so an assistant such as Claude Desktop can answer "What is blocking Priya's start?" from the case record. An MCP server is a new way in from outside: whoever holds a token reaches case data. It must never write, and one client's token must never see another client's cases.

## Decision drivers

- Read-only by construction, not by convention.
- One credential, one client; nothing else answers for that token.
- No new privileges for existing roles; a compromise of this server reaches as little as possible.
- The same policy search the agent uses.

## Considered options

1. Tools inside the API, authorised as a user.
2. A separate service with the workflow's database role, filtering by client in code.
3. A separate service with its own database role that can read one client-scoped view, and a broker user limited to knowledge searches.

## Decision

Option 3.

- `services/mcp-server` (MCP Python SDK, streamable HTTP, stateless, JSON responses) offers three read-only tools: `case_status` (by case ID or name), `cases_needing_review` and `policy_lookup`. There are no write tools.
- `MCP_SERVER_TOKENS` maps each bearer token to one client; only SHA-256 digests are kept and compared in constant time. A middleware resolves the caller before the MCP layer and puts it in the request state; requests without a valid token get 401.
- Migration 0009 adds the role `lanyard_mcp` (password optional; without one it cannot log in) with `SELECT` on `mcp_cases` only: a security-barrier view owned by `lanyard_reader` that returns cases of the client in `app.mcp_client_id`, under the tenant's row-level security, and nothing when the setting is empty. Each transaction also turns read-only.
- `policy_lookup` asks `rpc.knowledge` for a search with the caller's client as scope (ADR-0040); the broker user `lanyard_mcp` may publish only that routing key, and cannot switch policy versions.
- Text leaving the server is masked (identity, passport and bank numbers, dates of birth, emails, phones). Results are data for the caller's assistant.

## Consequences

- **Good:** a leaked token exposes one client's case status, nothing else; a compromised server cannot write to the database or publish case events.
- **Bad:** a new view to keep in step with the case model; one more container and secret. Tokens are static (rotation is by changing the secret); OAuth for MCP is left for when a real client needs it.

## Confirmation

`services/mcp-server/tests/test_mcp_server.py` (exactly the read-only tools listed; another client's case returns nothing; no token, 401; the reader cannot write), `packages/db/tests/test_db_security.py` (the role reads its client's cases and no table).

## Links

- `docs/architecture.md` §19, §20
- SPEC-19 R19-5; ADR-0040
