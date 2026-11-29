# Product review, 2026-11-29: what to fix and change

This list comes from walking through the live site (https://lanyard.vishathamarasinghe.com) with the owner. Each item gives what is wrong, the evidence, and the change. Nothing here is built yet. Items in parts 1 to 4 are fixes or removals. Part 5 is new work, opening MCP so any tool can be connected, and it needs its own spec and an ADR before building.

Decisions the owner made in the review:

- Production keeps **no demo data**: no demo clients, cases, candidates or coordinators. The only users are **Lanyard Admin** (admin) and **Anjali Mendis** (compliance lead).
- **Creating a client must not ask for templates** or for a client to copy from.
- The agent must be able to use **any tool**, not only the 16 built-in ones. Tools come from MCP servers an admin connects. Once approved, they appear on the Tools page and can be switched on per client.
- The MCP design follows Loopwix (`loopwix-backend/services/api/src/modules/integrations/mcp/`), adapted to Lanyard's rules.

---

## Part 1: Bugs on the live site

### 1.1 Approvals: duplicates, and "approved but nothing happens"

**Evidence.** On 2026-11-29, case TB-2026-0001 (Kasun Perera, Lumio) had **6 pending** "Document request" approvals, created at 23:19, 23:22, 23:39, 00:57, 05:15 and 06:03. All asked for the same emergency contact, each worded slightly differently. One more was approved at 06:01 and **sent**, so the approve path works.

**Cause.**
- `actions/plan.py` keys every action with the case version (`action_key(case, action, what, version)`), and each agent re-run raises the version, so each run writes a new `approvals` row.
- `actions/writer.py` only removes duplicates with the *same* key, and nothing withdraws older pending requests on the case.
- In the UI, Approve only queues the decision (outbox, then the workflow worker). The page refetches immediately, before the worker has changed the status, so the card stays for up to 15 s. The sibling copies stay forever.

**Change.**
1. When a new `candidate_request` or `resend_request` approval is written for a case, mark every older **pending** one of the same purpose on that case as `superseded`. Do this in the same transaction. It needs a new approval status: migration, contracts, and `make gen`.
2. The list shows only the newest pending request per case and purpose.
3. After Approve or Reject, remove the card at once (optimistic update), then refetch. If the API answers 409 ("already approved"), drop the card quietly.
4. Look into why the case was re-run seven times overnight. It may be repeated email arrivals or reprocessing. Each re-run costs a model call.
5. Clean up the six existing duplicates on production (covered by the cleanup in Part 3).

### 1.2 Rules page hides the country and agency layers

**Evidence.** `/admin/rules` for Lumio shows "Client layer: no client rules yet" and nothing else. Northbank shows only its two client rules.

**Cause.** `ruleSets()` in `apps/api/src/admin/clients.ts` filters on `scope = clientId AND layer = 'client'`. The country and agency sets are stored with `scope = 'shared'`, so they are never returned. `rules-view.tsx` already renders "inherited" cards, but never gets any data for them.

**Change.** Return the latest country set (for the client's country) and the agency set alongside the client's versions, and add a test. The agent's checklists are not affected; this is display only.

### 1.3 Tools page shows every switch off

**Evidence.** On `/admin/tools`, every tool shows off for every client, although the agent uses them on every case.

**Cause.** The switches read the `api_tools` view, whose `enabled_for` lists only `tool_enablement` rows (admin overrides). The real state, in `ToolRegistry.enabled`, is: on by default (11 of 16 tools), plus the client's `enabled_tools` in settings, plus admin overrides. With no overrides, every switch shows off.

**Change.** The API returns each tool's **effective** state per client, using the same rule as `ToolRegistry.enabled`. Core tools are shown locked "always on": `list_attachments`, `read_document`, `get_client_rules`, `search_policy`, `request_human_review`, `propose_route`. Part 5 rebuilds this page anyway; this fix is the minimum.

### 1.4 The read-only Lanyard MCP server's health check is unreachable from outside

`https://api.lanyard.vishathamarasinghe.com/mcp/healthz` returns 401. Caddy forwards `/mcp/healthz` unchanged, and the server only lets `/healthz` past without a token. Fix it either by stripping the prefix for the health path in Caddy or by letting `/mcp/healthz` through as well.

---

## Part 2: Pages that are unclear (redesign)

### 2.1 Rules

The page does not explain the model, and editing is raw JSON. Change it to:

- **Explain at the top:** a hire's checklist is *country + agency + client* rules. A client can add requirements but never remove them. Each save is a new version with an effective date, and running cases keep the version they started under.
- **Show the full checklist first**, with each line tagged *Country*, *Agency* or *Client*, filterable by contract type.
- **Edit with a form, not JSON:** title, document type (picked from a list), contract types, maximum age in days, "may arrive after start, by day N", code checks (picked from the check tools), and "a coordinator must verify". Keep JSON as an advanced option.
- **History as a timeline:** "v2, effective 1 Jan: 1 added, 1 changed", with a view of each version.
- **Country and agency layers** become editable by the admin too (today they come only from `config/shared/rules.yaml`), and are versioned the same way.

### 2.2 Tools

Rebuilt in Part 5.4: one list of built-in and MCP tools, grouped by purpose, with real per-client state.

### 2.3 Client setup (owner's decision: no templates, no copying)

Today `POST /admin/clients` requires `copy_from`, an existing client to clone settings, templates, rules and tool switches from (`newClientSettings` and `copyFrom` in `apps/api/src/admin/clients.ts`). With no clients left after the cleanup, **no client could be created**.

Change:
- Drop `copy_from` from `ClientCreate` (contracts change, then `make gen`).
- A new client starts from **neutral agency defaults** defined once in code or config, not from another client:
  - thresholds, timers and approval rules: approval required for every outbound action
  - retention
  - hand-off: email to the HR contact
  - automation off
- **Do not ask for templates.** Email falls back to the built-in `DEFAULT_TEMPLATES` by tone (`actions/plan.py`, `_template`), which already works with no client templates. A client can override a template later from its settings.
- Ask only for: name, client ID, country, HR contact (email, optional name) and tone.
- Hand-off destinations (Google Sheet, Slack, email, MCP action) are chosen in the client's settings afterwards, not at creation.

### 2.4 Other demo-shaped parts

- The hand-off types match the three demo clients exactly (sheet for Lumio, ticket for Orbit, email for Northbank). With Part 5, "open a ticket" becomes "run an approved MCP write tool".
- `actions/plan.py` uses `settings.allowed_mcp_tools[0]` and hard-codes the ticket arguments (`case_id`, `candidate_name`, `role`, `start_date`). This is replaced in Part 5.5.
- The agency name "TalentBridge" is the demo tenant (`TENANT_ID = "talentbridge"`, and the email sign-off fallback "The TalentBridge compliance team"). **Open question:** keep this name or rename the agency?

---

## Part 3: Production cleanup (owner's decision: no demo data)

The seed is not run by `deploy.sh`. The data was loaded once by hand (`compose.sh run --rm seed` and `ingest-demo`), so removing it is a one-off. The deploy should then make sure it never comes back.

**Keep**
- The tenant.
- Users `admin@…` (Lanyard Admin, admin) and `anjali@…` (Anjali Mendis, compliance lead).
- The shared country and agency rule layers (the base every client builds on). **Open question:** review their content, since they were written for the demo.
- Mailbox connection, settings and secrets.

**Remove**
1. Clients `lumio`, `northbank`, `orbit` and `test_client`, with everything under them:
   - cases, documents, extractions, decisions, reviews, approvals, action runs, timers and audit samples
   - candidates and placements
   - client contacts, settings, templates, rule sets and tool switches
   - MCP grants
2. Users `dilini@…` and `tom@…` (coordinators) and their client assignments.
3. Demo policy documents: rows, chunks in Qdrant (per-client and shared demo collections), and originals in SeaweedFS. Keep any policy the owner uploaded, after checking with them.
4. Stored files (SeaweedFS) of the removed cases.
5. The `orbit-tickets` MCP connection, and the `fake-orbit-mcp` service from `deploy/compose/prod.yml` (keep it for dev and tests).
6. The three outward MCP tokens in `MCP_SERVER_TOKENS` (they name the demo clients). From now on they're issued from the UI (Part 5.7).
7. Langfuse traces and Grafana data of the demo runs: optional, they age out.

**How**
- Take a backup first (the `deploy/README.md` backup procedure), and confirm a restore point exists.
- Write a reviewed script, `deploy/scripts/purge-demo.sql` or a `lanyard_db` job, that deletes in foreign-key order inside one transaction, plus a Qdrant and SeaweedFS clean-up step. Run it once on a dev stack loaded with the seed first, and check the app works empty.
- The owner runs it on the server (this assistant has no production access).
- Audit-log rows: decide whether to keep them (compliance record) or remove them with the demo. **Open question.**

**Prevent it coming back**
- Split the seed into a **production bootstrap** (tenant, shared rule layers, the two users from `PROD_ADMIN_*` and `PROD_LEAD_*` settings) and a **demo seed** (everything else), and make the demo seed refuse to run when `LANYARD_ENVIRONMENT=production`.
- Remove the `ingest-demo` job from the production deploy steps in `deploy/README.md`, and stop pulling its image in `deploy.sh`.
- Update `deploy/README.md` and `credentials/production-logins.md` (two logins only).

---

## Part 4: Order of work

| # | Work | Size | Depends on |
| --- | --- | --- | --- |
| 1 | Fixes 1.1 to 1.4 | small to medium | none |
| 2 | Client setup without templates or copying (2.3) | medium | none |
| 3 | Production bootstrap and demo seed split, purge script (Part 3) | medium | 2 (so clients can be created afterwards) |
| 3a | People page (candidates, placements, client contacts) and sender authentication (5.10) | medium to large | 2 |
| 4 | Run the purge on production | owner | 3, 3a (otherwise nothing can be onboarded), backup |
| 5 | Rules page redesign (2.1) | medium | 1.2 |
| 6 | Open MCP (Part 5) | large, several commits | ADR, spec |

Items 2 to 6 go beyond the existing specs. Per `RULES.md`, each needs a spec (proposed SPEC-30 *Fixes from the product review*, SPEC-31 *Client setup and production bootstrap*, SPEC-32 *Open MCP connections*, SPEC-33 *MCP tools for the agent and the Tools page*) and the ADRs named below.

---

## Part 5: Open MCP, so any tool can be connected

### 5.1 Today

| Area | Today | Problem |
| --- | --- | --- |
| Who uses MCP tools | Only the actions worker, as the `update_client_system` hand-off when a case is Ready | The agent can never use an MCP tool |
| Sign-in | Only `secret://name`, which must already exist as a file or environment variable on the server | An admin cannot connect a server from the UI |
| Transport | Streamable HTTP only | Older servers use SSE |
| Auth types | Bearer token only | No API-key header, custom headers or OAuth |
| Network | Squid allows a **fixed** list of hosts (`deploy/egress/squid.conf`) | A new server's host is blocked until someone edits squid and redeploys |
| Grants | `allowed_mcp_tools` in each client's settings file **and** an admin tick, pinned to the description's hash | Two places to set; the plan uses only the first grant |
| Arguments | Hard-coded ticket fields in `actions/plan.py` | Only works for a ticket tool with those exact fields |
| Tools page | Built-in tools only | Approved MCP tools do not appear |

What is already good and must stay:
- the per-client grant pinned to the description hash, which turns the tool off when the description changes
- the timeout and retries on calls
- idempotency on writes
- the case-history audit
- the read-only outward server

### 5.2 What Loopwix does that Lanyard should take

From `loopwix-backend/services/api/src/modules/integrations/mcp/`:

| Loopwix | File | Take it as |
| --- | --- | --- |
| Auth variants `none`, `bearer`, `api_key` (custom header name and prefix), `headers` (any allowed headers), `oauth` | `types.ts`, `service.ts` | Same five variants |
| OAuth 2.1 for MCP: protected-resource metadata from `WWW-Authenticate`, authorization-server metadata, dynamic client registration, PKCE, code exchange, refresh | `oauth.ts` | Same flow. Lanyard's mailbox connect (SPEC-28) already has the redirect and sealed-token pattern to reuse |
| Retry once on 401 after a refresh; otherwise mark the connection "needs sign-in" | `auth-retry.ts` | Same |
| Secrets pasted in the UI, encrypted in the database, never shown back | `credentials.ts` | Seal with the SPEC-28 key (`LANYARD_SECRET_MAILBOX_TOKEN_KEY` pattern, a new `LANYARD_SECRET_MCP_TOKEN_KEY`). Keep `secret://` as an option |
| Streamable HTTP and SSE, session initialise, response size cap, timeout | `client.ts` | Same, with the Python MCP SDK (pinned version; read its current docs first, rule 6) |
| URL guard: HTTPS only in production, no private, loopback, link-local or metadata addresses, checked after DNS resolution | `url.ts`, `outbound-http/ssrf.ts` | Same, in the MCP gateway |
| Tool sync: create, update, mark "removed on server", keep a resync button | `seed.ts` (`syncMcpCapabilities`) | Same, plus a scheduled resync |
| Read or write classification from `readOnlyHint` (and name prefixes) | `seed.ts` (`intentForTool`) | Use `readOnlyHint` and `destructiveHint` only as a **suggestion**. The admin confirms read or write, and anything unconfirmed is treated as write. A stranger's server can't be trusted to label itself |
| Approval pinned to server identity (`host#connectionId`) and a hash of the tool contract (name, schema, intent); drift stops the call | `workflow-runtime/mcp-security.ts`, `workflows/live-mcp.ts` | Extend Lanyard's pin from description-only to: server host and connection ID, tool name, description, input schema and annotations. Any change disables the tool until re-approved, with a side-by-side diff (Lanyard already shows one for descriptions) |
| Per-tool timeout and rate limit | `live-mcp.ts` | Same, set on the approval |
| Mask secrets in results, normalise results into text and JSON | `mask.ts`, `result.ts` | Same, plus Lanyard's personal-data masking before any log line (rule 12) |
| Tool descriptions shown to the model only fenced, as data | `agent-builder/tools/mcp.ts` (`fenced`) | Same (rule 14) |

### 5.3 The connection flow

1. **Add server** on *Admin → MCP connections*: name, URL, transport (Streamable HTTP or SSE), and sign-in method:
   - *None*
   - *Bearer token* (pasted)
   - *API key* (header name, optional prefix, value)
   - *Custom headers*
   - *OAuth*: a "Sign in" button opens the provider and returns to Lanyard
   - *Secret reference* (`secret://`) for operators
2. Lanyard checks the URL (5.2 URL guard), connects, initialises and lists the tools. The connection shows **Connected**, **Needs sign-in**, **Unreachable** or **Disabled**, with the last error.
3. **Review each tool:** full description, input schema shown as a readable field list, the server's hints, and a choice of **Read** or **Write** (defaults to Write). Tick "I have read the full description" and **Approve**. Approval is per tool, for the agency. Use per client is set on the Tools page.
4. Approved tools appear on the **Tools page** (5.4).
5. **Resync** on demand and on a schedule. New tools arrive unapproved. Changed tools are disabled, with a diff. Removed tools are marked removed.
6. **Disconnect** removes the stored credential and disables every tool of the connection. Past calls stay in case history.

### 5.4 The Tools page, rebuilt

- One list: **built-in** tools (from `REGISTRY`) and **approved MCP tools**, each with a source badge (*Built-in* or *MCP · connection name*).
- Grouped by purpose: *Reading the case*, *Checks*, *Rules and policy*, *Outcome*, *Connected (MCP)*.
- Columns: kind (read, code check, draft, signal, terminal, write), approval (automatic or approval required), timeout, rate limit, and a switch per client showing the **effective** state (fix 1.3).
- Core tools are locked on. Optional checks and every MCP tool can be switched per client. MCP tools start **off** for every client.
- Turning a **write** MCP tool on for a client opens its hand-off setup (5.5).

### 5.5 How the agent and the outbox use MCP tools (Lanyard's rules hold)

`CLAUDE.md` rule 8: *the agent never calls write tools; every outbound action goes through the outbox.* So:

**Read tools are given to the agent.**
- In `AgentHarness`, the client's enabled read MCP tools are added next to the built-in tools as `mcp__<connection>__<tool>`.
- Arguments are checked against the **pinned** input schema before the call.
- Tenant, client and case come from the server-side `ToolContext`, never from the model.
- Each call goes through the gateway checks: grant, pin, timeout, rate limit and budget.
- The result is size-capped, masked, and returned **fenced as data**, never instructions (rule 14).
- The call is recorded in the run (`RunRecorder`), the case history and the trace.
- The prompt tells the model these tools exist but adds **no client rules** (rule 8).

**Write tools are never given to the agent.**
- They become **hand-off actions**: the client's settings say "when a case is Ready (or another route), run *tool X* with these arguments".
- Arguments are **mapped from case fields** in the UI (for example `candidate_name` → `name`, `start_date` → `start`). The model never writes them.
- The action goes through `plan_actions`, then the outbox, then (if the approval rule requires it) the Approvals page, then the actions worker and the gateway, with an idempotency key where the tool supports one.
- This replaces `allowed_mcp_tools[0]` and the hard-coded ticket fields, and supports any number of MCP actions per client.
- Later option, which needs its own ADR: let the agent *propose* a write action with arguments that a person must approve. Not in this plan.

**The gateway check before every call** is extended from today's three checks:
1. the tool is still offered
2. the client's switch is on
3. the pin matches (server identity, name, description, schema, annotations)
4. the connection's credential is valid, refreshing once if needed
5. the URL passes the guard
6. the rate limit and the case's tool budget allow it

### 5.6 Network: connecting to any host

Squid's fixed allow-list blocks any new server. Options:
- **A (recommended):** a separate egress rule for MCP traffic. The MCP gateway (actions worker and agent worker) uses its own squid port that allows **any public host on 443** and denies private, loopback, link-local and metadata ranges, with the gateway's own URL guard as the second layer. The fixed list stays for everything else (models, Google, Slack).
- **B:** the API writes the connection's host into a squid include file and reloads squid. This is stricter, but couples the app to proxy config.

Record the choice in an ADR: *Outbound MCP connections to admin-registered hosts*. It sits next to ADR-0041 (*Read-only Lanyard MCP server*).

### 5.7 The outward Lanyard MCP server

- Issue and revoke **client tokens from the UI** (*Admin → MCP connections → Outside assistants*). Each token is scoped to one client, shown once, stored only as a hash, has a last-used time, and can be revoked. This replaces `MCP_SERVER_TOKENS` in the settings file.
- Show the connection snippet (URL plus `Authorization: Bearer …`) for Claude, Cursor and others.
- Fix the health path (1.4).

### 5.8 Data model (sketch)

- `mcp_connections`: add `transport`, `auth_variant`, `auth_config` (header name, prefix, OAuth metadata), `sealed_credential`, `status`, `last_error`, `last_discovered_at`, `server_name`, `protocol_version`.
- `mcp_tools` (one row per discovered tool): `connection_id`, `name`, `title`, `description`, `input_schema`, `annotations`, `kind` (read or write, admin-confirmed), `contract_sha256`, `status` (new, approved, changed, removed), `approved_by`, `approved_at`, `timeout_s`, `rate_per_minute`.
- `tool_enablement`: extend to MCP tools (key on a tool reference, either built-in name or MCP tool ID).
- `client_mcp_actions`: client, route trigger, MCP tool, argument mapping, approval rule.
- `mcp_client_tokens`: for the outward server (5.7).
- Contracts in `packages/contracts` first, then `make gen` (rule 4).

### 5.9 Tests and evaluation

- Unit tests:
  - URL guard (private, loopback and metadata addresses, DNS rebinding)
  - every auth variant
  - OAuth discovery, PKCE and refresh, against a fake authorization server
  - sync (new, changed, removed)
  - pin drift on each field
  - schema validation of arguments
  - masking
- Integration tests: the fake Orbit server stays as the test server; add a fake with OAuth and one with SSE.
- Agent: the scripted fake LLM (rule 5) calls an MCP read tool, and the result is fenced; an injected instruction in a tool result is ignored and flagged.
- Eval (`make eval`): one case that needs an MCP read tool to decide.

### 5.10 Gaps in the real admin journey (found 2026-11-29)

Walking through *register a company → add its policies → set its rules → candidates email in* on an empty system:

1. **No way to add candidates or placements.** Candidates and placements are created only by the demo seed (`packages/db/src/lanyard_db/seed/writer.py`) and the roster importer (`roster/importer.py`). The API has no route and the web has no page. After the purge, every incoming email lands in triage ("no placement"). Needed:
   - a **People** page: add a candidate (name, email, phone, identity number) and a placement (client, role, contract type, country, location, start and end dates)
   - CSV upload of the same from the UI
   - editing and closing a placement
2. **No way to add client contacts.** The roster importer accepts a spreadsheet only from a `client_contacts` address, and those rows are created only by the seed. Needed: contacts (name, email, kind: hiring, HR or delivery) in the client's settings.
3. **SPF and DKIM are recorded but never used.** The API parses the provider's `Authentication-Results` (`apps/api/src/intake/auth-results.ts`) and stores `spf` and `dkim` on the upload, but matching (`matching.py`, step 4: sender against candidate emails) trusts the `From` address alone. A forged `From` could attach files to a real candidate's case. Needed:
   - Sender matching (step 4) and roster import require `dkim=pass`, or `spf=pass` with an aligned domain. Anything else goes to triage with a reason.
   - Forwards are accepted only from an authenticated coordinator or client-contact address.
   - The case shows the authentication result.
   - Thread matching (step 1) stays, because the reply carries our own message ID.
4. **The forward rule trusts the quoted original sender.** "For a forward from a coordinator or a client contact, the original sender is used". This is only safe once the forwarder is authenticated (item 3).

### 5.11 Open questions

1. Egress: option A or B (5.6)?
2. Should tool approval be per agency (approve once, then switch on per client), as proposed, or per client?
3. Who can connect servers and approve tools: admin only, or the compliance lead too?
4. Keep the agency name "TalentBridge"?
5. Keep or remove the demo's audit-log rows in the purge?
6. Review the shared country and agency rules before going live?
