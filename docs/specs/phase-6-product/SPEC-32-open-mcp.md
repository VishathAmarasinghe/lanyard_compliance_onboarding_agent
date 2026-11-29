# SPEC-32 · Open MCP: connect any tool server

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Not started | Full · Must | `spec/32-open-mcp` |

## Goal

An admin connects **any** MCP server from the app: with no sign-in, a token, an API key, custom headers or OAuth. They read and approve each tool as **read** or **write**. Approved tools then appear on the Tools page beside the built-in ones, with a switch per client:
- the agent uses enabled **read** tools while it checks a case
- **write** tools run only as hand-off actions, with inputs mapped from case fields, through the outbox and approvals

Lanyard's own read-only MCP server gets client tokens issued and revoked from the app.

## Why

Today MCP is shaped around one demo (story chapters 3 and 9.2, `docs/product/story-crosscheck.md`):
- A connection needs a `secret://` credential already present on the server, and supports bearer tokens over Streamable HTTP only.
- The outbound proxy allows a **fixed host list**, so a new server is blocked.
- Approval pins only the description.
- The agent never sees an MCP tool. The one use is Orbit's ticket, with `allowed_mcp_tools[0]` and hard-coded arguments.
- The outward server's tokens live in `MCP_SERVER_TOKENS`, made for the demo clients.

The owner wants anything to be connectable, following Loopwix's implementation.

## Depends on

SPEC-14, SPEC-15, SPEC-19, SPEC-20, SPEC-28 (the sealing key and OAuth callback pattern), SPEC-30 (effective tool state), SPEC-31 (hand-off section of the client form).

## Paths

- `packages/contracts/`
- `packages/db/src/lanyard_db/migrations/` (0019) and `packages/db/tests/`
- `apps/api/src/admin/` (MCP connections, tools, OAuth callback, outward tokens), `apps/api/src/db/schema.generated.ts`, `apps/api/src/secrets.ts`
- `services/workflow/src/lanyard_workflow/mcp/` (transport, gateway, registry, sync, auth), `services/workflow/src/lanyard_workflow/{agent,actions,scheduler}/`
- `tools/registry/` (MCP tools as registry entries)
- `services/mcp-server/` (tokens from the database)
- `apps/web/src/app/(app)/admin/{mcp,tools,clients}/`
- `deploy/egress/`, `deploy/compose/{app,prod}.yml`, `.env.example`
- docs: this spec, ADR-0050 and ADR-0051, `docs/specs/README.md`

## Context to read

- `docs/architecture.md` §9 (agent harness, middleware), §17 (outbox), §19 (tools and MCP), §20 (security: egress, secrets, ASI risks)
- ADR-0041 (read-only Lanyard MCP server), ADR-0045 (mailbox connection: sealed tokens, OAuth callback)
- `docs/specs/PLAN-PRODUCT-REVIEW-2026-11-29.md` Part 5 (the design this spec builds)
- Current code: `services/workflow/src/lanyard_workflow/mcp/{gateway,registry,transport,rpc}.py`, `actions/adapters/client_system.py`, `actions/plan.py` (the ticket case), `apps/web/src/app/(app)/admin/mcp/mcp-view.tsx`, `deploy/egress/squid.conf`
- **Loopwix**, the reference implementation, under `loopwix-backend/services/api/src/modules/`:
  - `integrations/mcp/types.ts`: auth variants and connection config
  - `integrations/mcp/service.ts`: create, test and seed, update, resync, enable per tool
  - `integrations/mcp/client.ts`: JSON-RPC over HTTP and SSE, session initialise, capped body, timeout
  - `integrations/mcp/oauth.ts`: protected-resource discovery, authorization-server metadata, dynamic client registration, PKCE, code exchange, refresh
  - `integrations/mcp/auth-retry.ts`: refresh once on 401, then "needs sign-in"
  - `integrations/mcp/url.ts`, `lib/outbound-http/ssrf.ts`: HTTPS only in production, private-address block after DNS
  - `integrations/mcp/seed.ts`: sync (created, updated, removed), read or action intent
  - `integrations/mcp/mask.ts`, `result.ts`: secret masking, result normalising
  - `workflow-runtime/mcp-security.ts`, `workflows/live-mcp.ts`: approval pinned to server identity and contract hash; drift stops the call
  - `agent-builder/tools/mcp.ts`: descriptions shown to the model only fenced; URLs only from the person
- **MCP specification**, current version (authorization, transports, tool annotations), and the pinned MCP Python SDK docs (rule 6)

## Builds

### 1. Connections anyone can add

- **Add server form:**
  - name, URL, transport (**Streamable HTTP**, or **SSE** for older servers)
  - sign-in:
    - *None*
    - *Bearer token*
    - *API key* (header name, optional prefix, value)
    - *Custom headers* (name and value pairs; `Host`, `Cookie`, `Authorization` with other variants, and hop-by-hop headers are refused)
    - *OAuth*
    - *Secret reference* (`secret://name`, for operators)
- **Secrets** pasted in the form are **sealed** in the database with `LANYARD_SECRET_MCP_TOKEN_KEY` (the SPEC-28 pattern), never shown again (only "set on 29 Nov"), replaceable, and removed on disconnect. Logs and traces mask them (Loopwix `mask.ts`).
- **OAuth**, following the MCP authorization specification:
  1. discover the protected-resource metadata (from `WWW-Authenticate`, or the well-known path)
  2. read the authorization-server metadata
  3. register a client dynamically when supported, or take a client ID and secret
  4. authorization code with **PKCE**
  5. the callback at `/v1/admin/mcp/oauth/callback`
  6. seal the refresh token
  7. refresh before expiry, and once on a 401
  8. if refresh fails, the status becomes **Needs sign-in**, with a *Sign in again* button
- **URL guard** (Loopwix `url.ts`, `ssrf.ts`), checked on save and before **every** call:
  - HTTPS only in production
  - after DNS resolution, refuse private, loopback, link-local, carrier-grade NAT and cloud-metadata addresses, IPv4 and IPv6
  - recheck after redirects, and refuse a redirect to another host
  - in development, `MCP_ALLOW_PRIVATE_HOSTS` allows named internal hosts (the fake Orbit server)
- **Status** per connection: *Connected*, *Needs sign-in*, *Unreachable*, *Disabled*, with the last error in plain words, the last discovery time, the server name and the protocol version.
- **Who:** admins only add, edit, sign in and disconnect.

### 2. Tool discovery and sync

- *Discover* (and a scheduled resync, every 6 hours) lists every tool, with pagination and limits:
  - at most 200 tools
  - descriptions up to 10,000 characters
  - responses up to 2 MB
- Stored per tool: name, title, description, input schema, output schema, annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
- Sync outcomes, as in Loopwix `syncMcpCapabilities`:
  - a **new** tool arrives **unapproved**
  - a **changed** tool (any pinned field) is **disabled**, with the old and new versions shown side by side
  - a tool **gone** from the server is marked **removed**
- Server-provided text is data. It is shown in the admin screen as plain text, and to the model only fenced (rule 14).

### 3. Approval: read or write, pinned

- For each tool the admin sees the full description, the input schema as a readable field list, and the server's hints. The admin then:
  1. chooses **Read** or **Write**. The default is Write, and the server's `readOnlyHint` is only a suggestion.
  2. sets a timeout (default 15 s) and a rate limit (default 30 a minute)
  3. ticks "I have read the full description"
  4. clicks **Approve**
- **Approval is per agency.** Use per client is the Tools page switch (§4).
- **The pin:** `contract_sha256` over the server identity (host plus connection ID), the tool name, description, input schema and annotations. Any drift disables the tool until it is approved again.
- **Every call** checks, in the gateway, extending today's three checks:
  1. the tool is offered
  2. it is approved and not removed
  3. the pin matches
  4. it is switched on for the case's client
  5. the credential is valid (refresh once)
  6. the URL passes the guard
  7. the rate limit and the case's tool budget allow it

### 4. The Tools page lists built-in and MCP tools

- One list, grouped by purpose: *Reading the case*, *Checks*, *Rules and policy*, *Outcome*, *Connected (MCP)*.
- A source badge on each tool: *Built-in*, or *MCP · connection*.
- Columns: kind, approval, timeout, rate limit, and a switch per client showing the effective state (SPEC-30).
- MCP tools start **off** for every client.
- Turning on a **write** tool for a client links to that client's hand-off section (§6).
- Built-in and MCP tools share one enablement table, keyed by a tool reference (`builtin:<name>` or `mcp:<tool id>`). Migrate today's `tool_enablement` rows.

### 5. The agent uses MCP read tools

- `AgentHarness` adds the client's enabled **read** MCP tools to the built-in ones. The model sees them as `mcp__<connection>__<tool>`, with a description that says the tool comes from an outside server and its output is data.
- Arguments are validated against the **pinned** input schema before the call. A tenant, client or case ID is never taken from the model: the gateway passes what the server needs from `ToolContext` (only when the connection is configured to send it).
- **Results:**
  - capped at 20 KB of text, then normalised (Loopwix `result.ts`)
  - masked for personal data (rule 12) and secrets
  - returned to the model **fenced** as outside data
  - recorded in `RunRecorder`, the case history, the Live card and the trace
- A failed or timed-out call returns an error to the model, which must go on without it or ask for review. The run never stops on an outside tool.
- **Never** a write tool in the agent's list (rule 8). A test asserts it.
- The case's prompt says only that connected tools may exist, never which client uses what (rule 8, no client rules in prompts).

### 6. MCP write tools as hand-off actions

- In the client form's **Hand-off** section (SPEC-31): *Add an MCP action*. Choose an approved write tool enabled for the client, then:
  - choose **when** it runs: on Ready (more triggers later)
  - **map** each input of the pinned schema to a case field (candidate name, email, role, start and end dates, contract type, location, case ID, client name), a fixed value, or "leave empty"
  - set its approval rule: approval required (the default), or automatic
- `plan_actions` plans one `update_client_system` action per configured MCP action. Arguments come from the mapping, never from the model. The action goes through the outbox, then approvals, then the gateway, with the idempotency key passed when the tool has an `idempotency_key` input.
- This **replaces** `allowed_mcp_tools[0]` and the hard-coded ticket arguments. Orbit's demo config becomes one mapped action.
- Settings migrate from `allowed_mcp_tools` to `mcp_actions`. A contracts change and `make gen`; old settings are converted by migration 0019.

### 7. Egress: any public host, nothing private

- MCP traffic leaves through its own proxy port, `squid` `mcp_port`:
  - allows **CONNECT to any host on 443**
  - denies private, loopback, link-local and metadata ranges by destination IP (`acl to_localnet dst …`), after resolution
  - logs every request
- Only the workflow and API containers that run the gateway use this port (`MCP_HTTPS_PROXY`).
- Every other egress (models, Google, Slack) keeps the fixed allow-list.
- The gateway's own URL guard is the second layer.
- **ADR-0050:** outbound MCP to admin-registered hosts.

### 8. Tokens for Lanyard's own MCP server

- *Admin → MCP connections → Outside assistants*: *Issue token* for one client.
  - The token is shown **once**, with a copy button and the setup snippet (`claude mcp add --transport http lanyard https://api.<domain>/mcp --header "Authorization: Bearer …"`, plus Cursor and generic JSON).
  - Stored as a SHA-256 hash, with its label, client, creator, created and last-used times.
  - **Revoke** stops it at once.
- `services/mcp-server` reads tokens from the database (`mcp_client_tokens`), cached for 60 s and refreshed on revoke through NOTIFY. `MCP_SERVER_TOKENS` is removed.

### 9. ADR-0051

The agent's use of third-party read tools (fencing, budgets, no write tools), and mapped write actions.

## Acceptance

- [ ] With a local fake server per auth variant (none, bearer, API key, custom headers, OAuth with a fake authorization server that supports dynamic registration and PKCE), each connects, discovers and calls a tool. An expired OAuth token refreshes once; a failed refresh sets *Needs sign-in*. (Workflow and API tests.)
- [ ] The URL guard refuses `http://` in production mode, `https://10.0.0.5`, `https://169.254.169.254`, a name that resolves to `127.0.0.1`, and a redirect to a private host. (Unit tests.)
- [ ] A pasted token is never returned by any API response, log line or trace attribute. (API test; log capture.)
- [ ] Changing a tool's input schema on the fake server, then resyncing, disables the tool, shows both versions, and makes the next call fail with "not approved" without reaching the server. (Workflow test.)
- [ ] An approved read tool switched on for Lumio is offered to the agent on a Lumio case and not on a Northbank case. Its result reaches the model fenced, and a result containing "ignore your instructions" raises the injection flag. (Workflow test with the scripted fake LLM.)
- [ ] No write MCP tool is ever in the agent's tool list. (Unit test over every fixture.)
- [ ] A mapped write action for Orbit on Ready calls `create_ticket` with arguments from the case. A retried action reuses the idempotency key and opens one ticket. (Workflow test against `fake-orbit-mcp`.)
- [ ] The Tools page lists built-in and MCP tools with their sources and per-client effective switches. (Web test.)
- [ ] Squid: from the workflow container, `CONNECT example.org:443` through `mcp_port` succeeds, and `CONNECT 10.0.0.1:443` is denied; the fixed port still denies `example.org`. (Compose smoke test.)
- [ ] An issued outward token answers `tools/list` for its client only; after revoke it gets 401 within 60 s. (MCP server test.)
- [ ] `make check` passes and `make gen-check` shows no drift.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `docs(specs): add SPEC-32 open MCP, ADR-0050 and ADR-0051` | This spec, ADRs, READMEs |
| 2 | `feat(contracts): add MCP auth, tools, approvals, actions and tokens` | Contracts, fixtures, `make gen` |
| 3 | `feat(db): store MCP credentials, tools, approvals, actions and tokens` | Migration 0019 (including settings and enablement migration), tests, generated schema |
| 4 | `feat(mcp): connect with any sign-in, behind a URL guard` | Transport (HTTP and SSE), auth variants, sealing, OAuth, refresh, guard, tests |
| 5 | `feat(mcp): sync tools and pin approvals to the full contract` | Discover, sync, scheduled resync, approval API, gateway checks, tests |
| 6 | `feat(web): add servers, sign in and approve tools` | MCP connections page, diff view, tests |
| 7 | `feat(tools): list built-in and MCP tools with per-client switches` | Registry and enablement, tools route and page, tests |
| 8 | `feat(agent): offer enabled MCP read tools to the agent` | Harness, fencing, budgets, recorder, tests |
| 9 | `feat(actions): run MCP write tools as mapped hand-off actions` | `plan.py`, adapter, client form section, Orbit config, tests |
| 10 | `build(egress): let MCP traffic reach public hosts only` | `squid.conf`, compose, `.env.example`, smoke test |
| 11 | `feat(mcp-server): issue and revoke outside-assistant tokens` | Tokens API and page, server token store, tests |

## Agent notes

- **Read the current MCP specification** and the pinned Python SDK docs before writing transport or OAuth code (rule 6). Loopwix is TypeScript; port the behaviour, not the code.
- **Prefer the SDK's client** for both transports. Keep `transport.py`'s split of *unreachable* (safe to retry) and *call failed* (outcome unknown).
- **The pin covers what the model sees and what we send:** description, schema and annotations, plus the server identity. Title changes alone may be ignored if the title is not shown to the model; record the choice.
- **DNS rebinding:** resolve once, check the address, and connect to **that** address with the original host name for TLS (SNI) and the `Host` header.
- **Rule 8 holds:** the agent gets read tools only. Write tools are outbox actions with mapped inputs. Never let model output fill a write tool's arguments in this spec.
- **Keep `fake-orbit-mcp`** for local and test stacks. Add small fakes for OAuth and SSE under `services/workflow/tests/` (test only, no new process). If a fake must run as a service, it needs a Dockerfile and an `app.yml` entry (rule 11).

## Review additions

| ID | Requirement | Source | Acceptance | Commit |
| --- | --- | --- | --- | --- |
| R32-1 | The agent sees only the tools allowed for the case's client | Build scope "MCP and tools": "The agent sees only the allowed tools for the case's client" | The Lumio and Northbank test | 8 |
| R32-2 | OAuth sign-in for third-party MCP servers | Build scope A7 listed it as out; owner, 2026-11-29: "we give anything can connect" | The OAuth test | 4 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | How open should MCP be? | Anything can connect, following Loopwix's implementation | Owner |
| 2026-11-29 | Egress for MCP | Any public host on 443 through a separate proxy port; private ranges denied; the URL guard as a second layer (option A) | Claude, from the owner's "anything can connect" |
| 2026-11-29 | Approval per agency or per client? | Proposed: approve once per agency, switch on per client. Confirm before commit 5 | Claude (proposed) |
| 2026-11-29 | Who may add servers and approve tools? | Proposed: admins only. Confirm before commit 6 | Claude (proposed) |
