# SPEC-30 · Fixes and sender trust

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built (uncommitted) | Full · Must | `spec/30-fixes-and-trust` |

## Goal

The live site tells the truth and trusts only real senders:
- the approvals queue holds one current request per case
- the Rules and Tools pages show what the agent really uses
- forged senders cannot reach a candidate's case
- an email holding several people's documents becomes one case per person

## Why

Found in the product review of 2026-11-29 (`docs/specs/PLAN-PRODUCT-REVIEW-2026-11-29.md`, `docs/product/story-crosscheck.md`):

- **Approvals.** Case TB-2026-0001 had six pending copies of the same document request. Every agent re-run writes a new approval, because the action key carries the case version, and nothing withdraws the older ones. After Approve, the card stays until the worker catches up, so staff think nothing happened.
- **Rules page.** It hides the country and agency layers: `ruleSets()` reads only `layer = 'client'`.
- **Tools page.** It shows every switch off: the `api_tools` view lists only admin overrides, not the effective state.
- **Sender trust.** SPF and DKIM are parsed and stored, but matching trusts the `From` address alone.
- **Several people in one email.** Today this is only flagged. The PRD (A3) asks for one case per person, and the owner chose to build it.
- **Health check.** The outward MCP server's `/mcp/healthz` answers 401 from outside.

## Depends on

SPEC-06, SPEC-09, SPEC-14, SPEC-15, SPEC-16, SPEC-19, SPEC-20, SPEC-29.

## Paths

- `packages/contracts/` (approval status, match reason, split event)
- `packages/db/src/lanyard_db/migrations/` (0017) and `packages/db/tests/`
- `apps/api/src/{review,admin,intake}/`, `apps/api/src/db/schema.generated.ts`
- `services/workflow/src/lanyard_workflow/` (`actions/`, `matching.py`, `intake.py`, `checking.py`, `agent/`, `roster/`, `review/`)
- `tools/agent_tools/` (only if the split needs a field on `read_document`'s output)
- `apps/web/src/app/(app)/{approvals,admin/rules,admin/tools}/`
- `deploy/caddy/Caddyfile`
- docs: this spec, ADR-0047, `docs/specs/README.md`

## Context to read

- `docs/architecture.md` §8 (states, outbox), §9 (agent, `MULTIPLE_IDENTITIES`), §10 (flows 1 and 3), §17 (exactly-once actions), §19 (tools registry), §20 (security)
- `docs/product/prd.md` A (intake: forwarded emails, several people in one email), B (matching)
- ADR-0038 (exactly-once actions), ADR-0041 (read-only MCP server)
- `services/workflow/src/lanyard_workflow/actions/{plan,writer}.py`, `review/approvals.py`
- `services/workflow/src/lanyard_workflow/matching.py`, `apps/api/src/intake/auth-results.ts`
- `tools/registry/src/lanyard_tool_registry/{registry,spec}.py` (`enabled`, `always_on`)

## Builds

### 1. Approvals hold one current request per case and purpose

- New approval status `superseded`: contracts, a 0017 check constraint and `make gen`.
- In `actions/writer.py`, in the gate's transaction: before inserting a `candidate_request` or `resend_request` approval, set every older **pending** approval of the same case and purpose to `superseded`, with `decided_at` set and the approver null. That needs `ck_approvals_decided_by` to allow `superseded` without an approver.
- Record one case event: "An older request was replaced by a newer draft".
- `GET /approvals` (default `status=pending`) therefore shows one card per case and purpose. A decision on a superseded approval answers **409**: "A newer draft replaced this request; open the current one."
- **Web:** after Approve, Reject or Edit succeeds, remove the card from the list at once (optimistic update), then refetch. A 409 removes it quietly and shows "Already handled".
- **Cause of the re-runs:** find out why TB-2026-0001 was checked seven times overnight, and record the answer in the decisions log. If a pass with no new files and no rule change re-runs the agent, stop it in this spec, and say where.

### 2. The Rules page shows every layer

`ruleSets()` (`apps/api/src/admin/clients.ts`) also returns the latest **country** set for the client's country and the latest **agency** set (scope `shared`), each with its version and effective date. The existing "inherited" cards then render. The full redesign is SPEC-31.

### 3. The Tools page shows the effective state

- `GET /admin/tools` returns, per tool and client: `effective` (on or off), `source` (`always_on`, `client_settings`, `override`), and `locked` for tools the agent cannot work without:
  - `list_attachments`, `read_document`, `get_client_rules`, `search_policy`, `request_human_review`, `propose_route`
- The rule is the same as `ToolRegistry.enabled`. Keep one shared rule and test both sides against the same fixture.
- Switching a tool on or off writes an explicit override, `true` or `false`. A locked tool has no switch.

### 4. Sender authentication decides who can match by sender

- Matching step 4 (sender against candidate emails), roster import (`roster_sender`) and the forward rule ("use the original sender") count only when the email is **authenticated**: DKIM `pass` with the signing domain aligned to the `From` domain, or SPF `pass` aligned to it. The intake adds the aligned domain next to today's `spf` and `dkim` results.
- An email that is not authenticated:
  - is still accepted and scanned
  - cannot match by sender, and goes to **triage** with the reason "Sender could not be verified (SPF/DKIM)"
  - matches by thread headers (step 1) or by case reference in the subject (step 2) as today, because both carry Lanyard's own identifiers
- A forward is trusted only when the forwarder is an authenticated coordinator or client contact.
- The case page and the Live card show "Sender verified" or "Sender not verified".
- **Local and test adapters:** the test adapter marks its emails authenticated unless a test says otherwise. A setting `INTAKE_REQUIRE_SENDER_AUTH` (default `true`, `false` only for local demos) lives in `.env.example`.

### 5. One case per person

- **After reading**, the workflow groups the case's documents by **person**:
  1. keyed identity hash (NIC or passport) when found
  2. otherwise the normalised name plus date of birth
  3. otherwise the normalised name with `compare_names` `pass`

  A document with no identity stays with the case.
- **One group:** nothing changes.
- **Several groups:**
  1. The group that matches the case's placement stays.
  2. Every other group is matched to an **active placement**: by identity hash first, then by exact normalised name plus date of birth, within the clients the email could belong to. Never by name alone.
  3. A group that matches exactly one placement moves to that placement's case, created if needed. Its documents and upload files move with it, recorded on both cases, and that case is queued on its lane.
  4. A group with no single match goes to a new **triage** case holding only its documents.
  5. The original case continues with its own documents and gets a case event "Documents for 2 other people were moved to TB-…, TB-…".
- **One file with several people's pages** (a PDF holding two NICs): split at the document level, since `read_document` already splits a PDF into documents. A single document naming two people stays, with `MULTIPLE_IDENTITIES`, as today.
- **Never mix:**
  - A moved document is never read again for the original case.
  - The move happens in one transaction with the case events.
  - The source case's agent run ends with the remaining documents; a document moved during the run is dropped from its proposal.
- Writes happen in code, not by the model: the agent only reports identities.

### 6. The outward MCP health path

Caddy rewrites `/mcp/healthz` to `/healthz` for `mcp-server`, or the server also lets `/mcp/healthz` through. `curl https://api.<domain>/mcp/healthz` returns 200 `{"status":"ok"}`.

### 7. ADR-0047

Sender authentication in matching, and moving a person's documents to their own case.

## Acceptance

- [ ] Two gate passes on one case, each drafting a document request, leave exactly one pending approval; the older one is `superseded`, and deciding it answers 409. (Workflow and API tests.)
- [ ] After Approve, the card disappears at once and does not come back on refetch; a 409 removes it quietly. (Web test.)
- [ ] `GET /admin/clients/lumio/rules` returns the client, country (LK) and agency sets; the Rules page shows the three cards. (API and web tests.)
- [ ] With no overrides, `GET /admin/tools` reports `check_dates` on for Lumio (source `client_settings`) and `list_attachments` locked on; switching `check_dates` off for Lumio makes the agent's tool list for a Lumio case lack it. (API test, workflow test.)
- [ ] An email with `dkim=fail` and `spf=fail` from a candidate's address goes to triage with the sender reason; the same email with `dkim=pass` aligned matches the placement; a reply in the case's thread matches even with `spf=none`. (Workflow tests with fixtures.)
- [ ] A roster from a client contact's address that fails authentication becomes a triage case, not a batch. (Workflow test.)
- [ ] One email with Kasun's NIC and Priya's passport, from Kasun's address, ends with Kasun's documents on his case and Priya's on her placement's case, with an event on both; an unknown third person's ID card goes to a new triage case. No document appears on two cases. (Workflow test with the scripted fake LLM.)
- [ ] `curl https://api.<domain>/mcp/healthz` → 200. (Smoke test.)
- [ ] `make check` passes and `make gen-check` shows no drift.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `docs(specs): add SPEC-30 fixes and sender trust, and ADR-0047` | This spec, ADR-0047, `docs/adr/README.md`, `docs/specs/README.md` |
| 2 | `feat(approvals): supersede older requests and drop decided cards at once` | Contracts, migration 0017, `writer.py`, API decide routes, approvals view, tests |
| 3 | `fix(admin): show inherited rule layers and the effective tool state` | `clients.ts` `ruleSets()`, tools route and view, the shared enablement rule, tests |
| 4 | `feat(intake): match by sender only when the sender is authenticated` | Intake aligned domain, `matching.py`, roster sender, forward rule, case and Live labels, setting, tests |
| 5 | `feat(workflow): move each person's documents to their own case` | Grouping, placement match, move, events, tests |
| 6 | `fix(deploy): open the outward MCP health path` | Caddyfile or the server's open path, smoke test |

## Agent notes

- **Supersede only `pending` rows.** An approved but not yet sent approval belongs to the action runner; never touch it.
- **DMARC alignment:** relaxed alignment means the organisational domain matches. Use the public-suffix list, already a dependency or a pinned one (rule 6), not a hand-written split.
- **Gmail** writes its own `Authentication-Results` at the top. Keep reading only the topmost header (`auth-results.ts`).
- **Moving a document** moves its `documents` row, extractions and file references. Keep storage keys; never copy files.
- **Run order:** finish the source case's pass first, then queue the target cases. Never run two passes on one case at once.
- **Masking:** identity values stay hashed in logs and events (rule 12).

## Review additions

| ID | Requirement | Source | Acceptance | Commit |
| --- | --- | --- | --- | --- |
| R30-1 | Several people in one email become one case per person | PRD A3 "Several people's documents in one email"; owner, 2026-11-29 | The split test above | 5 |
| R30-2 | Unknown senders go through matching and review; authentication results are used | Build scope P7 "Sender authentication results … recorded, and unknown senders go through case matching and review" | The SPF/DKIM tests above | 4 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | Several people in one email: flag or split? | Split into one case per person | Owner |
| 2026-11-29 | Use SPF/DKIM in matching? | Yes. Sender matching, rosters and forwards need an authenticated sender; threads and case references stay trusted | Owner (from the review) |
| 2026-11-29 | Tests now or later? | Build it to work first; the spec's tests are deferred, so the acceptance boxes stay open until they are written | Owner |
| 2026-11-29 | Why was TB-2026-0001 checked seven times overnight? | From the code and the local copy of the case (production was not read from this session): a Checking pass runs only for an upload no pass has covered, a triage assignment, a named unknown document or a reopen. Every pass on TB-2026-0001 covered a new upload, so each new email from the candidate (or a reply in the thread) ran the agent once. No pass runs without new files or a rule change, so nothing else is stopped. The duplicates came from the gate and each regate (right-to-work check, correction) drafting a new request keyed by the case version; build 1's supersede fixes that | Agent |
| 2026-11-29 | Where does the split run? | In the Checking pass's own transaction, right after the reader stored its extractions (`agent/persist.py` calls `agent/split.py`), so the move, its events and the pass summary commit together. A moved document's evidence, citations and the resolved `MULTIPLE_IDENTITIES` reason leave the source proposal | Agent |
| 2026-11-29 | How does a target case notice moved documents? | `documents_moved_in` carries a `move_id` that `uncovered_uploads` treats like a new upload, so a paused case runs a pass for them; files stay on their original upload (no file is copied, no upload row is created) | Agent |
| 2026-11-29 | Name plus date of birth against a placement, when candidates hold no date of birth? | The date of birth must already have been read on one of that candidate's cases; otherwise only the identity hash can move a group. Never by name alone | Agent |
| 2026-11-29 | No group matches the case's placement? | Nothing moves and `MULTIPLE_IDENTITIES` stays for a person. A case with no placement keeps its largest group | Agent |
| 2026-11-29 | Public-suffix list | `tldts` 7.5.5 (pinned, released 2026-11-19) in the API | Agent |
| 2026-11-29 | Paths outside the spec | `apps/api/src/cases/` and `apps/api/src/activity/` (sender label on the case page and the Live card), `apps/web/src/app/(app)/cases/[id]/case-view.tsx`, `services/workflow/src/lanyard_workflow/graph.py` (`uncovered_uploads`), `tools/registry/` (the shared enablement rule and `sync_tools`), `deploy/compose/app.yml` and `.env.example` (`INTAKE_REQUIRE_SENDER_AUTH`) | Agent |
