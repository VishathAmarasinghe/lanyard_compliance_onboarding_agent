# SPEC-19 · Bulk roster and MCP

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | Done | Full · Must (scope R3, R7, A7; never cut: MCP client connection) | `spec/19-roster-and-mcp` |

## Goal

Orbit's roster becomes a batch of cases on the bulk lane, and Orbit's ticketing system is reached through MCP.

## Depends on

SPEC-15.

## Paths

`services/workflow/roster/`, `services/workflow/mcp/`, `services/fake-orbit-mcp/`, `apps/web/app/batches/`.

Added in review: `services/mcp-server/` (R19-5, Should).

## Context to read

- `docs/architecture.md` §10 (End-to-end data flows: flow 5, bulk roster)
- `docs/architecture.md` §15 (Human-in-the-loop: `HumanInTheLoopMiddleware` for write-capable MCP tools)
- `docs/architecture.md` §19 (Extensibility: add an MCP connection, description pinning)
- `docs/architecture.md` §20 (Security architecture: ASI04 supply chain)
- `docs/product/prd.md` — Act 3, the edge-case table (spreadsheet formula)
- `docs/product/build-scope.md` — "MCP and tools"

## Builds

- Roster CSV detection, row validation, a batch record and one child case per valid row on the bulk lane; a batch page in the web app.
- A fake Orbit ticketing server built with the MCP Python SDK over streamable HTTP (`create_ticket`, `get_ticket`).
- An MCP client: connection registry, tool discovery, per-client allow-list, risk and approval mapping, description pinning by hash.
- The `update_client_system` action adapter calling MCP.

## Acceptance

- [x] A 25-row roster creates 25 cases, lists invalid rows, and does not delay an urgent case sent at the same time.
- [x] Orbit's Ready case creates exactly one ticket.
- [x] A changed tool description disables the tool until an admin approves it again.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(workflow): import roster CSV into a batch of cases` | Roster module |
| 2 | `feat(web): add batch progress page` | Page |
| 3 | `feat(mcp): add a fake Orbit ticketing MCP server` | `services/fake-orbit-mcp/` |
| 4 | `feat(mcp): add MCP connections with discovery and allow-lists` | MCP client, registry |
| 5 | `feat(mcp): pin tool descriptions and require re-approval on change` | Pinning |
| 6 | `feat(actions): create Orbit tickets through MCP` | Adapter |

## Agent notes

Tool descriptions from an MCP server are untrusted input; show them to an admin, never pass them to the agent unreviewed.

## Review additions

**R19-1 · Who sends a roster** (PRD Act 3). A roster arrives from a client contact (Orbit's delivery manager), not a candidate. Client settings list contact addresses; a roster attachment from one of them starts a batch for that client. A roster from an unknown sender goes to triage. Lands in commit 1.

- [x] Orbit's roster sent from the delivery manager's address creates a batch for Orbit.

**R19-2 · The messy roster, row by row** (REVIEW G33, C05, C06, PRD Act 3).

- CSV and XLSX. XLSX is read with formulas kept as text, never evaluated; CSV cells are text.
- A cell starting with `=`, `+`, `-` or `@` is stored as plain text and its row is flagged `FORMULA_IN_CELL`.
- Dates in mixed formats are parsed by the client country's convention; an ambiguous date flags the row.
- Duplicates (same keyed identity hash, or same email and name) are merged into one case, recorded as `merged_duplicate` in `batch_rows`.
- A returning contractor is found with `find_past_placement` and linked to the earlier record. Verified documents are reused only where the policy allows and the documents still exist under retention; otherwise the case asks again, with a note.
- Rows with a fixable problem (missing email, invalid NIC, formula, ambiguous date) become cases in Needs review with their reasons. Rows that cannot be parsed into a person are listed on the batch page only.
- Each valid row creates a placement and a case; its Checking pass on the bulk lane ends in Waiting on candidate with a drafted document request, ready for batch approval (SPEC-16).

Lands in commit 1.

- [x] The Act 3 roster (27 rows for 25 contractors, REVIEW C16) gives 25 cases after merging the two duplicate rows, the returning contractor linked, the missing-email, invalid-NIC and formula rows in Needs review with reasons, and the rest in Waiting on candidate with drafts.

**R19-3 · MCP calls are bounded and audited** (scope "MCP and tools", Arch §15). Every MCP call has a timeout and limited retries; a failure after retries sends the case to Needs review as a system issue. Every call is in case history and the trace. Results are data, never instructions. Credentials are a secret reference in `mcp_connections`, never stored in clear. Write tools default to "approval required"; any write-capable MCP tool exposed to the agent is guarded by `HumanInTheLoopMiddleware`. Lands in commits 4 and 6.

- [x] With the fake Orbit server stopped, the ticket action retries, then the case goes to Needs review as a system issue, and a later retry creates one ticket.

**R19-4 · Containers** (RULES rule 11). The fake Orbit MCP server gets its own `Dockerfile` and `deploy/compose/app.yml` entry on `core`. Lands in commit 3.

**R19-5 · Lanyard as an MCP server** (REVIEW G34, scope A8, Should; cut line 4). Read-only tools over MCP: case status, cases needing review, policy lookup, scoped to one client by the caller's credential. No write tools. An assistant such as Claude Desktop can ask "What is blocking Priya's start?" and get an answer from the case record. New commit 7: `feat(mcp): expose read-only Lanyard tools as an MCP server`, or cut if behind.

- [x] An MCP client lists exactly the read-only tools, and a case-status call for another client's case returns nothing.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Who may send a roster? | An address in `client_contacts` for that client (seeded: Orbit's delivery manager); a CSV or XLSX from anyone else goes to triage | Agent |
| 2026-11-27 | Formula cells and phone numbers | A cell starting with `=`, `+`, `-` or `@` is kept as text and flags `FORMULA_IN_CELL`, except a cell that is only a signed number (a phone such as `+94 72 419 1024`). XLSX formulas are read as text, never evaluated | Agent |
| 2026-11-27 | Dates | Day-first for LK and GB; a two-digit-year date that reads two ways flags the row as ambiguous | Agent |
| 2026-11-27 | Reusing a returning contractor's documents | Never across placements: no setting allows it, so the case asks again with a note; the earlier placement is linked (`previous_placement_id`) | Agent |
| 2026-11-27 | Roster cases and the agent | A pass with nothing to read skips the agent (`nothing_to_check`) and drafts the templated, batchable request, so a 25-row roster costs no model calls | Agent |
| 2026-11-27 | Description pinning | A grant pins the SHA-256 of the description the admin reviewed; each call re-lists the server's tools and checks the grant and the pin; a changed description disables every grant on that tool until an admin allow-lists it again. Every description seen is kept by hash (`mcp_tool_descriptions`) for the side-by-side review | Agent |
| 2026-11-27 | Client-system failures | MCP calls have `ACTIONS_MCP_TIMEOUT_S` and the action's retries; on the last failed attempt the case goes to Needs review with `CLIENT_SYSTEM_FAILED`; a later retry reconciles through the tool's `idempotency_key`, so Orbit gets one ticket | Agent |
| 2026-11-27 | MCP tools and the agent | Not exposed to the agent (rule 8); see SPEC-16's log on `HumanInTheLoopMiddleware` | Agent |
| 2026-11-28 | No seeded Orbit connection | The demo registers it on the MCP screen (`orbit-tickets`, `http://fake-orbit-mcp:8090/mcp`, `secret://orbit-mcp`), discovers, reads and allow-lists `create_ticket` — the 'add an MCP connection without code' story (SPEC-20). The action runner resolves `secret://orbit-mcp` from `LANYARD_SECRET_ORBIT_MCP` | Agent |
| 2026-11-28 | R19-5 Lanyard MCP server: build or cut? | Built (ADR-0041): `services/mcp-server`, three read-only tools, one client per bearer token (`MCP_SERVER_TOKENS`, kept as SHA-256), its own role `lanyard_mcp` reading one client-scoped view (migration 0009), and a broker user that may only publish `rpc.knowledge` searches; the ingestion worker answers `activate` only for the API's broker-checked sender (ADR-0040) | Agent |
