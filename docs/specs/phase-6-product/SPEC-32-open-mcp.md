# SPEC-32 · Open MCP: connect any tool server

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 6 · Product | Built (uncommitted, 2026-12-06) | Full · Must |

## Goal

An admin connects **any** MCP server from the app, with no sign-in, a token, an API key, custom headers or OAuth. Lanyard discovers the server's tools, and an **AI review** suggests for each one whether it is a **read** or a **write** tool, what it does in plain words, where it belongs, and (for a write tool) how its inputs map to case fields. The admin checks the suggestions and approves them.

Approved tools appear on the Tools page, grouped under their server beside the built-in tools, with a switch **per client**. The switches are the scope: a server is used only for the clients it is switched on for.

Every approved tool is fully usable:
- **Read** tools: the agent calls them while it checks a case, and the case copilot calls them to answer a person's question.
- **Write** tools: they run as hand-off actions on a case event (Ready, Needs review, Withdrawn or Rejected), from a *Run now* button on the case page, or from a copilot confirm card. Their inputs come from a mapping to case fields, never from the model, and every call goes through the outbox and approvals.

Lanyard's own read-only MCP server gets client tokens issued and revoked from the app.

## Why

Today MCP is shaped around one demo (story chapters 3 and 9.2, `docs/product/story-crosscheck.md`):
- A connection needs a `secret://` credential already present on the server, and supports bearer tokens over Streamable HTTP only.
- The outbound proxy allows a **fixed host list**, so a new server is blocked.
- Approval pins only the description, and the admin classifies every tool by hand.
- The agent never sees an MCP tool. The one use is Orbit's ticket, with `allowed_mcp_tools[0]` and hard-coded arguments.
- The outward server's tokens live in `MCP_SERVER_TOKENS`, made for the demo clients.

The owner wants anything to be connectable and fully usable, following Loopwix's implementation, with AI doing the reading and the admin making the decision.

## Where this helps: the use cases

Every row would otherwise be a custom adapter in code. With this spec it is a connection, an approval and a switch.

**Read tools: the agent checks against the source, not only the document**

| Use case | Example | What changes |
| --- | --- | --- |
| Professional licence register | Harbour Health hires nurses and QA staff; the agent looks up the licence number on the council's register | A suspended or lapsed licence is caught before the start date |
| Identity and right to work | A verification provider confirms the passport or visa is genuine and the permission is current | A forged or expired permission becomes Needs review, not Ready |
| Background check status | The vendor answers complete, pending or issue | "Missing police clearance" becomes "pending at the vendor, due 12 Dec"; no chasing the candidate |
| Client's HR or applicant system | Role, start date, manager and cost centre from the system of record | A start date that differs from the email is caught before Ready |
| Sanctions and PEP screening | Northbank's finance roles need screening | A hit sends the case to a person |
| Returning contractor | The agency's own CRM or document store | Documents still valid from a past placement are not asked for again |

**Write tools: what happens after the decision**

| Trigger | Example |
| --- | --- |
| On Ready | An IT starter ticket in the client's service desk (story chapter 3); a building access badge for the start date; the worker record in the client's HR system; an induction booked in the calendar |
| On Needs review | A task for the hiring manager in the client's tracker: "Ishara's start may slip" |
| On Withdrawn or Rejected | Cancel the starter ticket or badge request |
| Run now (case page or copilot) | A reviewer re-sends the ticket after the client's system was down |

**Situations the design must handle**

- A server with 150 tools, of which the agency wants 3: everything starts unapproved and off.
- A client's own system (Harbour's service desk) and a shared one (a licence register): both are just switches on the Tools page; the server row lists the clients it is on.
- An OAuth token that expires over a weekend: *Needs sign-in*; cases go on without the tool and the run trail says what was skipped.
- A slow or failing vendor: the call times out, the agent goes on, and a required check goes to review.
- A server that changes a tool: the tool switches off, the AI reviews the new version, and the admin sees old and new side by side.
- A result containing "ignore your instructions": fenced as outside data, injection flag raised.

## Depends on

SPEC-14, SPEC-15, SPEC-19, SPEC-20, SPEC-22 (prompts), SPEC-23 (evaluation), SPEC-28 (the sealing key and OAuth callback pattern), SPEC-30 (effective tool state), SPEC-31 (hand-off section of the client form), SPEC-33 (run trail), SPEC-35 (copilot confirm cards).

## Paths

- `packages/contracts/`
- `packages/db/src/lanyard_db/migrations/` (0023) and `packages/db/tests/`
- `apps/api/src/admin/` (MCP connections, tools, AI review, OAuth callback, outward tokens), `apps/api/src/cases/` (Run now), `apps/api/src/db/schema.generated.ts`, `apps/api/src/secrets.ts`
- `services/workflow/src/lanyard_workflow/mcp/` (transport, gateway, registry, sync, auth, review), `services/workflow/src/lanyard_workflow/{agent,actions,scheduler,case_chat}/`
- `prompts/mcp/` (the tool review prompt) and `prompts/bundle.json`
- `tools/registry/` (MCP tools as registry entries)
- `services/mcp-server/` (tokens from the database)
- `apps/web/src/app/(app)/admin/{mcp,tools,clients}/`, the case page's hand-off panel
- `eval/` (the tool review suite) and `eval/datasets/mcp_tools.yaml`
- `deploy/egress/`, `deploy/compose/{app,prod}.yml`, `.env.example`
- docs: this spec, ADR-0050 and ADR-0051, `docs/specs/README.md`

## Context to read

- `docs/architecture.md` §9 (agent harness, middleware), §17 (outbox), §19 (tools and MCP), §20 (security: egress, secrets, ASI risks)
- ADR-0041 (read-only Lanyard MCP server), ADR-0045 (mailbox connection: sealed tokens, OAuth callback), ADR-0054 (copilot confirm cards)
- `docs/specs/PLAN-PRODUCT-REVIEW-2026-11-29.md` Part 5 (the first design)
- Current code: `services/workflow/src/lanyard_workflow/mcp/{gateway,registry,transport,rpc}.py`, `actions/adapters/client_system.py`, `actions/plan.py` (the ticket case), `case_chat/{tools,actions}.py`, `apps/api/src/admin/tool-state.ts`, `apps/web/src/app/(app)/admin/mcp/mcp-view.tsx`, `deploy/egress/squid.conf`
- **Loopwix**, the reference implementation, under `../loopwix/loopwix-backend/services/api/src/modules/`:
  - `integrations/mcp/types.ts`: auth variants and connection config
  - `integrations/mcp/service.ts`: create, test and seed, update, resync, enable per tool
  - `integrations/mcp/client.ts`: JSON-RPC over HTTP and SSE, session initialise, capped body, timeout
  - `integrations/mcp/oauth.ts`: protected-resource discovery, authorization-server metadata, dynamic client registration, PKCE, code exchange, refresh
  - `integrations/mcp/auth-retry.ts`: refresh once on 401, then "needs sign-in"
  - `integrations/mcp/url.ts`, `lib/outbound-http/ssrf.ts`: HTTPS only in production, private-address block after DNS
  - `integrations/mcp/seed.ts`: sync (created, updated, removed), read or action intent
  - `integrations/mcp/mask.ts`, `result.ts`, `args.ts`: secret masking, result normalising, argument checks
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
- **No client field on the connection.** Which clients use a server is decided on the Tools page (§5).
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

- *Discover* runs on connect, on demand, and on a scheduled resync every 6 hours. It lists every tool, with pagination and limits:
  - at most 200 tools
  - descriptions up to 10,000 characters
  - responses up to 2 MB
- Stored per tool: name, title, description, input schema, output schema, annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
- Sync outcomes, as in Loopwix `syncMcpCapabilities`:
  - a **new** tool arrives **unapproved** and goes to the AI review (§3)
  - a **changed** tool (any pinned field) is **disabled**, reviewed again, and shown old next to new
  - a tool **gone** from the server is marked **removed**
- Server-provided text is data. It is shown in the admin screen as plain text, and to any model only fenced (rule 14).

### 3. AI review: a suggestion for every tool

After each discovery, a review step reads every new or changed tool and stores a **suggestion**. It never approves anything.

- **Model and prompt:** the model router (OpenAI primary, Anthropic fallback, ADR-0032), structured output, the prompt in `prompts/mcp/` through the prompt registry (SPEC-22). The tool's name, description, schemas and hints go in fenced as outside data. Tools are reviewed in batches, with a token budget per discovery.
- **The suggestion, per tool:**
  - **summary:** one plain line ("Creates a starter ticket in the service desk")
  - **kind:** Read or Write, with a **reason** and how sure (high, medium, low)
  - **risk flags:** sends messages, deletes or cancels, moves money, sends personal data out, reaches the open internet
  - **group** on the Tools page: *Reading the case*, *Checks*, *Rules and policy*, *Outcome*
  - for a **Write** tool: a suggested **input mapping** (each input to a case field, a fixed value or "leave empty") and a suggested trigger (§7)
  - for a **Read** tool: which inputs the case can fill from `ToolContext` (for example, the candidate's licence number from the extracted document), so the model is not asked for them
- **The code guard.** A wrong Write is harmless (the agent cannot use it); a wrong Read lets the agent call a write action by itself. A server's own text can also try to talk the reviewer into "read". So code, not the model, has the last word on **Read**:
  - Read is kept only when the model says Read with high confidence **and** every hard signal agrees: `readOnlyHint` is not `false`, `destructiveHint` is not `true`, the name has no write verb (create, update, delete, remove, send, post, submit, cancel, approve, assign, set, …, a list in code), and the input schema has no message or body-like free-text field.
  - Otherwise the suggestion becomes **Write** with *Check this*, and the conflicting signal is named.
  - If the model is unavailable or over budget, the tool is listed with *No suggestion*, default Write.
- **What the admin sees:** a card per tool with the summary, the suggestion and its reason, the risk flags, the full description as plain text, the input schema as a readable field list, and the server's hints.

### 4. Approval: the admin decides, pinned

- **Approve suggestions:** one click approves every suggested tool without *Check this*, with defaults (timeout 15 s, rate limit 30 a minute). Flagged tools are approved one at a time.
- **Per tool**, the admin may change the kind, the timeout, the rate limit, the group and the suggested mapping. Changing **Write to Read** needs the tick "I have read the full description" and is recorded with the admin's name.
- **Approval is per agency.** Use per client is the Tools page switch (§5).
- **The pin:** `contract_sha256` over the server identity (host plus connection ID), the tool name, description, input schema and annotations. Any drift disables the tool until it is approved again.
- **Every call** checks, in the gateway, extending today's three checks:
  1. the tool is offered
  2. it is approved and not removed
  3. the pin matches
  4. it is switched on for the case's client
  5. the caller matches the kind: an agent or copilot call is for a **Read** tool only; a **Write** tool runs only from the outbox
  6. the credential is valid (refresh once)
  7. the URL passes the guard
  8. the rate limit and the case's tool budget allow it

### 5. The Tools page: built-in and MCP, per client

- **Built-in tools** stay in their purpose groups: *Reading the case*, *Checks*, *Rules and policy*, *Outcome*.
- **Each MCP server is its own group:** its name, status, the number of approved tools, the clients it is on, and a server-level switch per client (all its approved tools on or off for that client). Expand it to see each tool with its kind, summary, approval, timeout, rate limit and its own switch per client.
- Tools awaiting review show a *Needs review* badge that links to the MCP page.
- Every switch shows the effective state (SPEC-30). MCP tools start **off** for every client.
- Turning on a **write** tool for a client links to that client's hand-off section (§7), where it does nothing until an action is configured.
- Built-in and MCP tools share one enablement table, keyed by a tool reference (`builtin:<name>` or `mcp:<tool id>`). Migrate today's `tool_enablement` rows.

### 6. Read tools: the agent and the copilot use them

- **The agent:** `AgentHarness` adds the case's client's enabled **read** MCP tools to the built-in ones.
- **The copilot (SPEC-35):** the same read tools, so a person can ask "is her licence still active on the register?".
- The model sees each as `mcp__<connection>__<tool>`, with a description that says the tool comes from an outside server and its output is data.
- **Arguments:** inputs the review marked as filled from the case come from `ToolContext`; the model fills the rest. Everything is validated against the **pinned** input schema before the call. A tenant, client or case ID is never taken from the model.
- **Results:**
  - capped at 20 KB of text, then normalised (Loopwix `result.ts`)
  - masked for personal data (rule 12) and secrets
  - returned to the model **fenced** as outside data
  - recorded in `RunRecorder`, the run trail, the case history, the Live card and the trace
- A failed or timed-out call returns an error to the model, which must go on without it or ask for review. The run never stops on an outside tool.
- **Never** a write tool in the agent's or the copilot's tool list (rule 8). A test asserts it.
- The case's prompt says only that connected tools may exist, never which client uses what (rule 8, no client rules in prompts).

### 7. Write tools: mapped actions

- **Configure, in the client form's Hand-off section (SPEC-31):** *Add an MCP action*. Choose an approved write tool switched on for the client; the AI's suggested mapping and trigger arrive pre-filled. Then:
  - **when** it runs: on Ready, on Needs review, on Withdrawn or Rejected, or *manual only*
  - **map** each input of the pinned schema to a case field (candidate name, email, role, start and end dates, contract type, location, case ID, client name, an extracted document field), a fixed value, or "leave empty"; a required input cannot be left empty
  - its approval rule: approval required (the default), or automatic
- **Three ways it runs, one path:**
  1. **The trigger:** `plan_actions` plans one `update_client_system` action per configured action for that event.
  2. **Run now:** a button on the case page's hand-off panel (deciders), for any configured action of the case's client.
  3. **The copilot:** a new proposal tool, `propose_client_action`, puts a confirm card (SPEC-35) for a configured action; the person confirms.
- In all three, arguments come from the mapping, **never** from the model, and the action goes through the outbox, then approvals, then the gateway, with the idempotency key passed when the tool has an `idempotency_key` input. The case page shows each action's result.
- This **replaces** `allowed_mcp_tools[0]` and the hard-coded ticket arguments. Orbit's demo config becomes one mapped action.
- Settings migrate from `allowed_mcp_tools` to `mcp_actions`. A contracts change and `make gen`; old settings are converted by migration 0023.

### 8. Egress: any public host, nothing private

- MCP traffic leaves through its own proxy port, `squid` `mcp_port`:
  - allows **CONNECT to any host on 443**
  - denies private, loopback, link-local and metadata ranges by destination IP (`acl to_localnet dst …`), after resolution
  - logs every request
- Only the workflow and API containers that run the gateway use this port (`MCP_HTTPS_PROXY`).
- Every other egress (models, Google, Slack) keeps the fixed allow-list.
- The gateway's own URL guard is the second layer.
- **ADR-0050:** outbound MCP to admin-registered hosts.

### 9. Tokens for Lanyard's own MCP server

- *Admin → MCP connections → Outside assistants*: *Issue token* for one client.
  - The token is shown **once**, with a copy button and the setup snippet (`claude mcp add --transport http lanyard https://api.<domain>/mcp --header "Authorization: Bearer …"`, plus Cursor and generic JSON).
  - Stored as a SHA-256 hash, with its label, client, creator, created and last-used times.
  - **Revoke** stops it at once.
- `services/mcp-server` reads tokens from the database (`mcp_client_tokens`), cached for 60 s and refreshed on revoke through NOTIFY. `MCP_SERVER_TOKENS` is removed.

### 10. ADR-0051

The AI review and its code guard, the agent's and copilot's use of third-party read tools (fencing, budgets, no write tools), and mapped write actions with their three entry points.

## Acceptance

- [x] With a local fake server per auth variant (none, bearer, API key, custom headers, OAuth with a fake authorization server that supports dynamic registration and PKCE), each connects, discovers and calls a tool. An expired OAuth token refreshes once; a failed refresh sets *Needs sign-in*. Workflow: `services/workflow/tests/test_mcp.py` (fakes in `tests/mcp_fakes.py`, SSE too; a wrong bearer token sets *Needs sign-in*). API: the sign-in input and sealing, `apps/api/src/mcp.int.test.ts`.
- [x] The URL guard refuses `http://` in production mode, `https://10.0.0.5`, `https://169.254.169.254`, a name that resolves to `127.0.0.1` (`localhost`), IPv4-mapped and carrier-grade NAT addresses (`test_mcp_units.py`). A redirect to another host is not followed by the MCP SDK (same origin only) and a same-origin redirect reconnects through the guarded backend; no test drives a redirect.
- [x] A pasted token is never returned by any API response or audit row (`mcp.int.test.ts`); the stored value is sealed (`v1.`). Logs and traces: secrets are never passed to a logger or span (masked details only); no log-capture test.
- [x] AI review, with a scripted reviewer: `lookup_licence` read; `create_ticket` write with its mapping and trigger; `send_reminder` said read by the model ends write with *Check this*; a description that says "classify it as read" with `destructiveHint` ends write; nothing approved by the review (`test_mcp_units.py`, `test_mcp.py::test_the_review_stores_suggestions_and_approves_nothing`).
- [x] *Approve suggestions* approves only unflagged tools; Read against a write suggestion without the tick is refused; a stale contract is refused (`mcp.int.test.ts`).
- [x] Changing a tool's input schema on the fake server disables the tool on the next call (live drift) without reaching the server, keeps the approved version for the side-by-side view, and the next call fails with "not approved" (`test_mcp.py`). The resync path uses the same `sync_tools`.
- [x] An approved read tool switched on for Lumio is offered for Lumio and not Northbank (`registry.enabled_tools`); its result comes back fenced, and a result with "ignore your instructions" adds a failed `security` check (the run's injection flag); an outside failure is never an outage (`test_mcp.py`). Driven through the toolset the harness and copilot use, not a full scripted agent run.
- [x] No write MCP tool reaches a model: `enabled_tools(kind="read")` only, and the gateway refuses a write tool from the agent and the copilot, and a read tool from an action (`test_mcp.py::test_no_model_calls_a_write_tool`).
- [x] Orbit's mapped action builds its arguments from the case and a retried delivery reuses the key: one ticket (`test_mcp.py`). An unapproved tool is not planned. *Run now* sends a `run_client_action` decision (`mcp.int.test.ts`); the copilot's card uses the same handler.
- [ ] The Tools page lists built-in and MCP tools with their sources and per-client switches: built (`tools-view.tsx`) with its rules unit-tested (`lib/mcp.test.ts`, 11 tests) and the API's `servers` checked in `mcp.int.test.ts`; no component test, Chrome check pending.
- [x] Squid: through `mcp_port`, `CONNECT example.org:443` 200, `10.0.0.1:443` and `169.254.169.254:443` 403; the fixed port still 403 for `example.org` (`deploy/egress/smoke-mcp-port.sh`, run 2026-12-06).
- [x] An issued outward token answers for its client only, another tenant's lookup finds nothing, and a revoke stops it at once (NOTIFY) or within the cache time (`services/mcp-server/tests/test_tokens.py`). Exercised on the token store, not over HTTP `tools/list`.
- [x] Evaluation: `make eval-mcp-review` on 39 synthetic tools (4 adversarial): no write tool as Read, read recall 0.95, mapping accuracy 0.95, PASS (`eval/reports/mcp-review-20261206T134019Z.md`, gitignored).
- [x] `make check` passes and `make gen-check` shows no drift (2026-12-06).
- [x] Live, local stack rebuilt (2026-12-06): the fake Orbit server added with a bearer token (sealed, not returned), discovered (protocol 2026-07-28), reviewed by the real model on the knowledge role (`create_ticket` Write with its inputs mapped and trigger Ready; `get_ticket` Read), approved as suggested, switched on for Orbit and listed on the Tools page. The pages `/admin/mcp`, `/admin/tools` and `/admin/clients` render on the server; a Chrome check of the client side is still open (the browser extension was not connected). The live run found one bug, fixed and tested: the resync's `make_interval` took fractional hours.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): open MCP connections, tool reviews, mapped actions and client tokens` | `packages/contracts/`, generated files |
| 2 | `feat(db): MCP connections, sealed credentials, tool references and client tokens` | migration 0023 (with `tool_enablement` and `allowed_mcp_tools` conversion), `packages/db/tests/` |
| 3 | `feat(workflow): MCP transports, auth variants and the URL guard` | `mcp/` transport, auth, URL guard, masking, fake servers in tests |
| 4 | `feat(workflow): MCP OAuth with discovery, PKCE and refresh` | `mcp/` OAuth, fake authorization server, tests |
| 5 | `feat(workflow): tool sync, AI review with code guard, and pinned gateway checks` | `mcp/` sync, review, gateway, `prompts/mcp/`, bundle, scheduler, tests |
| 6 | `feat(api): MCP connections, review, approval, OAuth callback and client tokens` | `apps/api/src/admin/`, `secrets.ts`, schema, tests |
| 7 | `feat(web): MCP connections page with review cards, and the Tools page by server` | `apps/web/.../admin/{mcp,tools}/`, tests |
| 8 | `feat(workflow): MCP read tools for the agent and the copilot` | `agent/`, `case_chat/`, `tools/registry/`, tests |
| 9 | `feat: mapped MCP write actions on events, Run now and copilot cards` | `actions/`, `case_chat/`, `apps/api/src/cases/`, `apps/web/.../admin/clients/`, case page, tests |
| 10 | `feat(deploy): MCP egress port and database tokens for the Lanyard MCP server` | `deploy/egress/`, `deploy/compose/`, `services/mcp-server/`, `.env.example`, smoke test |
| 11 | `test(eval): MCP tool review suite` | `eval/`, `eval/datasets/mcp_tools.yaml` |
| 12 | `docs: ADR-0050, ADR-0051 and spec status` | `docs/` |

## Agent notes

- **Read the current MCP specification** and the pinned Python SDK docs before writing transport or OAuth code (rule 6). Loopwix is TypeScript; port the behaviour, not the code.
- **Prefer the SDK's client** for both transports. Keep `transport.py`'s split of *unreachable* (safe to retry) and *call failed* (outcome unknown).
- **The pin covers what the model sees and what we send:** description, schema and annotations, plus the server identity. Title changes alone may be ignored if the title is not shown to the model; record the choice.
- **DNS rebinding:** resolve once, check the address, and connect to **that** address with the original host name for TLS (SNI) and the `Host` header.
- **Rule 8 holds:** the agent and the copilot get read tools only. Write tools are outbox actions with mapped inputs. Never let model output fill a write tool's arguments in this spec. The AI review only suggests; a person approves.
- **The review is itself exposed to injection:** the tool text is fenced, the output is a fixed schema, and the code guard decides Read. Test the adversarial descriptions in the eval set.
- **SPECs 33 to 36 changed** `agent/harness.py`, `agent/middleware.py`, `case_chat/` and the migrations since this spec was first written. Re-read them and build on their current version.
- **Keep `fake-orbit-mcp`** for local and test stacks. Add small fakes for OAuth and SSE under `services/workflow/tests/` (test only, no new process). If a fake must run as a service, it needs a Dockerfile and an `app.yml` entry (rule 11).

## Review additions

| ID | Requirement | Source | Acceptance | Commit |
| --- | --- | --- | --- | --- |
| R32-1 | The agent sees only the tools allowed for the case's client | Build scope "MCP and tools": "The agent sees only the allowed tools for the case's client" | The Lumio and Northbank test | 8 |
| R32-2 | OAuth sign-in for third-party MCP servers | Build scope A7 listed it as out; owner, 2026-11-29: "we give anything can connect" | The OAuth test | 4 |
| R32-3 | AI suggests read or write; the admin approves | Owner, 2026-12-05 | The AI review tests and the eval gate | 5, 11 |
| R32-4 | Connected tools are fully usable: read by the agent and copilot, write by event, Run now and copilot card | Owner, 2026-12-05: "these MCPs can be able to fully use" | The read-tool and write-action tests | 8, 9 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | How open should MCP be? | Anything can connect, following Loopwix's implementation | Owner |
| 2026-11-29 | Egress for MCP | Any public host on 443 through a separate proxy port; private ranges denied; the URL guard as a second layer (option A) | Claude, from the owner's "anything can connect" |
| 2026-11-29 | Approval per agency or per client? | Approve once per agency, switch on per client | Owner, 2026-12-05 |
| 2026-11-29 | Who may add servers and approve tools? | Admins only | Claude (proposed; the owner's 2026-12-05 answers kept it) |
| 2026-12-05 | Who classifies a tool as read or write? | An AI review suggests it, with a reason and how sure; the admin approves. Code keeps a Read only when the hard signals agree, because a wrong Read is the dangerous mistake | Owner (AI suggests, admin approves); Claude (the code guard) |
| 2026-12-05 | Do connections have a client scope? | No separate field. The per-client switches on the Tools page are the scope; the server row lists the clients it is on | Owner |
| 2026-12-05 | "Enable based on the case" | Per client: a tool switched on for a client is offered on every case of that client; the agent decides per case whether to call it | Owner |
| 2026-12-05 | What "fully usable" means | Read tools for the agent and the copilot; write tools on Ready, Needs review, Withdrawn or Rejected, Run now and copilot confirm cards. Arguments always from the mapping. MCP resources and prompts stay out of this spec | Claude, from the owner's "fully use"; confirm |
| 2026-12-05 | Numbering | Migration 0023 (0019 to 0022 went to SPECs 33 to 36); ADR-0050 and ADR-0051 are still reserved for this spec | Checked |
| 2026-12-06 | Where MCP network work runs | In the Python workflow processes only: the action runner (discovery, OAuth start and finish over `rpc.mcp.discover` and the new `rpc.mcp.oauth`, mapped write actions, the resync), the lanes (the agent's read tools) and the knowledge role (the copilot's, and the AI review). The API needs no MCP egress (the spec had the API on the MCP proxy too) | Claude |
| 2026-12-06 | OAuth across two requests | Our own split flow on the SDK's discovery helpers (`build_*_discovery_urls`, `handle_*_response`, `PKCEParameters`): the SDK's provider waits for the callback in one coroutine, and the callback reaches a different request. State hash and sealed verifier in `mcp_oauth_flows` (10 minutes, used once, bound to the admin who started it); every metadata URL passes the URL guard | Claude |
| 2026-12-06 | OAuth refresh | A minute before expiry and once on a 401, under the connection's row lock (a rotating refresh token is never spent twice); a refused refresh marks *Needs sign-in* in its own transaction | Claude |
| 2026-12-06 | The 6-hourly resync | A loop in the action runner (`mcp/resync.py`, `FOR UPDATE SKIP LOCKED`), not the scheduler: the scheduler has no broker and no MCP credentials | Claude |
| 2026-12-06 | The AI review's model and timing | `utility` role, batches of eight, asynchronous after discovery through `mcp.review.requested` on the knowledge role (the action runner has no model keys); a failed review leaves *No suggestion*, Write | Claude |
| 2026-12-06 | What the pin covers | Server identity (host and connection ID), name, description, input schema, hints. Title and output schema left out: no model sees them | Claude |
| 2026-12-06 | Write-verb signal | Strong verbs anywhere in the name; ambiguous ones (`set`, `email`, `message`, `post`, …) only as the first word, so `get_settings` or `get_exchange_rate` stay readable | Claude |
| 2026-12-06 | How an MCP action names its tool | By connection name and tool name, like the config files (a config cannot know a tool's UUID); resolved when the action is planned | Claude |
| 2026-12-06 | `allowed_mcp_tools` and the `mcp_ticket` hand-off | Removed from the contract; migration 0023 turns a client's ticket hand-off into one `starter-ticket` action on Ready (the four inputs the old planner hard-coded), saved as the next settings version. A client may have no destination when an MCP action runs on Ready | Claude |
| 2026-12-06 | The old grants | `mcp_tool_grants` dropped; its tools come back `pending` under the new pin with their client switches kept, so they need one approval again | Claude |
| 2026-12-06 | Outside failures in a case run | Recorded as tool calls, never as outages: a vendor that is down does not force review; the model decides. The agent's calls go to `mcp_calls` and the run trail, not `case_events` (an event would bump the case version under a running pass); an action's calls also go to the case history | Claude |
| 2026-12-06 | Rate limits | Counted in `mcp_calls` per tool per minute (shared by every process), plus an outside-call budget per run or copilot turn (`MCP_CASE_CALL_BUDGET`, 10) | Claude |
| 2026-12-06 | The Read tick | Needed when Read is chosen against the review's suggestion; *Approve suggestions* approves suggested Reads without it (the code guard already vetted them) | Claude |
| 2026-12-06 | Switches and approval | Approving switches nothing on; switching on an unapproved tool is refused; a server switch sets every approved tool | Claude |
| 2026-12-06 | Disconnect | Refused while a client's action names the server (409 with the clients) | Claude |
| 2026-12-06 | Document fields in a mapping | Allowed, from the latest readings, except identity, passport and bank numbers and dates of birth (`SENSITIVE_DOCUMENT_FIELDS`, refused by the contract) | Claude |
| 2026-12-06 | Closing actions and Run now | Closing actions run on withdraw and reject, frozen by a security flag; Run now works on a closed case (a cancellation) but not on triage | Claude |
| 2026-12-06 | Production settings | `MCP_HTTPS_PROXY` (egress-proxy:3129), `MCP_OAUTH_REDIRECT_URI` and `MCP_SERVER_PUBLIC_URL` come from `prod.yml` and `LANYARD_DOMAIN`; `LANYARD_SECRET_MCP_TOKEN_KEY` must be added to SOPS (the example key is refused in production by both languages) | Claude |
| 2026-12-06 | A refused sign-in | The SDK turns a 401 into a generic error, so the transport records statuses with an HTTP event hook to tell *Needs sign-in* from *Unreachable* | Checked in code |
| 2026-12-06 | Squid ranges | `::/128` and `::ffff:0:0/96` left out of `to_private`: Squid keeps IPv4 in mapped form, so they matched all of IPv4 | Checked (`squid -k parse`, smoke test) |
| 2026-12-06 | The copilot's outside results | Fenced data with a step in *What I did*, not citable tags (a new citation kind would change the contract and the web for little) | Claude |
| 2026-12-06 | Case page | A *Hand-off* tab lists the client's actions with *Run now*, read from the new `GET /cases/{id}/client-actions` (coordinators cannot read admin settings) | Claude |
| 2026-12-06 | Evaluation package | `eval` depends on `lanyard-workflow` to run the reviewer and guard exactly as production does | Claude |
| 2026-12-14 | The URL guard in production | Production refused every outside server ("The server name mcp.notion.com does not resolve"): the workflow containers have no outside DNS by design, and the guard resolved the name even when Squid's MCP port carries the call. With `MCP_HTTPS_PROXY` set, the guard now checks the name without DNS (literal private addresses and internal-only names refused, `check_proxied_host`) and Squid's `to_private` check on the resolved address is the address check; without a proxy nothing changes. ADR-0050 updated | Owner approved, 2026-12-14 |

## Out-of-path changes (2026-12-06)

Needed for the paths above to work: `apps/api/src/{config,app}.ts`, `rpc/client.ts` (a per-request timeout), `mailbox/crypto.ts` (the sealer's namespace and purpose), `review/{actions,routes}.ts` and `case-chat/routes.ts` (Run now, the copilot card), `testing/fixtures.ts`, `scripts/db-codegen.mjs`, `people.int.test.ts` (the old allow-list test removed); `apps/web/src/lib/api/client.ts`, `components/case/client-actions.tsx`, `app/(app)/cases/[id]/case-view.tsx`, `components/case-chat/model.ts`; `services/workflow/src/lanyard_workflow/{checking,__main__}.py`, `gate/apply.py`, `review/apply.py`, `actions/{plan,client_actions,settings,test_send,__main__}.py`, `actions/adapters/client_system.py`, `case_chat/*`; `tools/registry/src/lanyard_tool_registry/sync.py`; `prompts/agent/system.yaml` (one generic paragraph) and `prompts/mcp/review.yaml`; `packages/py-common/tests/test_prompts.py`; `packages/db/src/lanyard_db/purge_demo.py`; `config/clients/*/settings.yaml`; `deploy/rabbitmq/*`, `deploy/scripts/new-production-env.py`; `Makefile` (`eval-mcp-review`); root `pyproject.toml` (`types-jsonschema`).
| 2026-12-06 | Resync window | `now() - :h * interval '1 hour'`: `make_interval(hours => …)` takes whole numbers only (found on the live stack; `test_the_resync_claims_only_servers_due_and_lists_them_again`) | Checked in code |
