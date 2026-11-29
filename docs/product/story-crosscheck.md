# Lanyard: story cross-check

Nov 29, 2026 · checked against the code on `main` (plus the uncommitted working tree) and the live site

Every step of `story.md`, marked **Built**, **Partly** or **Missing**, with the evidence and what has to change. The last part turns the gaps into one prioritised work list. Details of the bugs and the MCP design are in `docs/specs/PLAN-PRODUCT-REVIEW-2026-11-29.md` (the "plan" below).

**Legend.** Built: works today as the story says. Partly: works, but not the way the story needs, or with a bug. Missing: not in the code.

---

## Summary

| Chapter | Built | Partly | Missing |
| --- | --- | --- | --- |
| 1 Agency setup | 1.1, 1.2 | 1.3 | |
| 2 New client | 2.2, 2.5 | 2.1, 2.3, 2.4 | |
| 3 Client's system over MCP | | 3 (fixed-secret, single tool) | Open MCP |
| 4 Who is coming | | 4.2 | 4.1, client contacts |
| 5 Good day | 5.2, 5.3, 5.4, 5.5 | 5.1 (no sender authentication) | |
| 6 Near miss | 6 | Approvals duplicates | |
| 7 Bad day | 11 of 13 rows | Several people in one email; fallback model | Forged sender |
| 8 Keeping cases moving | 8.1 to 8.7 | | |
| 9 Extending | | 9.1 | 9.2, 9.3 |
| 10 Proving it | 10.1, 10.2, 10.3 | 10.4 | |

**Verdict.** The **runtime** (intake, scan, extraction, RAG, agent, gate, actions, timers, review) is strong and matches the brief. The gaps are almost all on the **admin and product side**: what an agency needs to run Lanyard for real clients without a developer. On top of that:
- the **extension tool the brief asks for** (`check_public_holiday`, SPEC-26) is not built
- **sender authentication** is not enforced

---

## Chapter 1: Agency setup

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 1.1 Connect the inbox | **Built** | SPEC-28: `apps/api/src/mailbox/` (OAuth, sealed refresh token, Gmail watch); webhook `POST /webhooks/email` checks the Pub/Sub token | Finish SPEC-28's real-Google check (operator) |
| 1.2 Shared knowledge | **Built** | `admin/knowledge` page; scope "Shared (country and agency)"; scan, then ingestion, then versions; test search `POST /admin/knowledge/search` | **Decide:** only the compliance lead may upload shared policies (`knowledge-view.tsx:145`). In the story the admin does it. Keep the rule, or allow admin as well? |
| 1.3 Country and agency rules | **Partly** | The layers come only from `config/shared/rules.yaml` via the seed. The API returns only the client layer (`ruleSets()`, `apps/api/src/admin/clients.ts:157`). The page has no explanation, and editing is JSON | Plan 1.2 (show the layers) and 2.1 (explain, form editor, history). **New:** `PUT` for country and agency layers (versioned) |

## Chapter 2: New client

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 2.1 Register | **Partly** | `POST /admin/clients` requires `copy_from` and clones templates, rules and tool switches (`newClientSettings`, `copyFrom`) | Plan 2.3: drop `copy_from`, use neutral agency defaults, ask only name, ID, country, HR contact and tone |
| 2.2 Client policy | **Built** | Knowledge upload per client; `search_policy` filters by client, country, contract type and date | none |
| 2.3 Client rules | **Partly** | `PUT /admin/clients/:id/rules` works, but editing is raw JSON | Plan 2.1 form editor |
| 2.4 Risk appetite and settings | **Partly** | Settings form (`clients-view.tsx`): automation, quality thresholds, timers, sign-off, emails and records (tone, retention). **Hand-off destinations, Slack channel, sheet and MCP grants are only in the JSON tab.** Email templates have **no editor anywhere** (only copied, or the built-in defaults) | Add form sections: *Hand-off* (destinations, Slack channel, sheet, MCP actions with argument mapping, plan 5.5), *Email templates* (optional per-purpose override, preview), *Contacts* (4.2) |
| 2.5 Strict client, sign-off | **Built** | SPEC-18: `signoff` routes (`/signoff/:token`), the `client_signoff` state, `rtw-check` route | none |

## Chapter 3: The client's system over MCP

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| Add server from the UI | **Partly** | Register needs a `secret://` reference that must already exist on the server (`resolve_secret`); bearer only; Streamable HTTP only | Plan 5.3: auth variants, sealed credentials, OAuth, SSE |
| Reach any host | **Missing** | Squid allows a fixed host list (`deploy/egress/squid.conf`) | Plan 5.6, plus an ADR |
| Approve as read or write; pin | **Partly** | Pin on the description hash only; no read or write classification | Plan 5.2: pin the full contract; the admin confirms read or write |
| Tools page shows MCP tools | **Missing** | `api_tools` reads only the `tools` table (built-in registry) | Plan 5.4 |
| Agent uses MCP read tools | **Missing** | The harness builds tools from `REGISTRY` only (`agent/harness.py:245`) | Plan 5.5 |
| Write tool as a hand-off with mapped arguments | **Partly** | One ticket action: `allowed_mcp_tools[0]`, fixed arguments (`actions/plan.py:377-405`) | Plan 5.5 |

## Chapter 4: Who is coming

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 4.1 Add a placement by hand | **Missing** | No route or page for candidates or placements; only the seed and the roster importer insert them | **People page:** add or edit a candidate and placement, close a placement, CSV upload; API under `/people` or `/placements`; identity numbers encrypted and keyed-hashed like the roster importer |
| 4.2 Roster from a client contact | **Partly** | `roster/importer.py` is built (duplicates, returning person, formula, flags, bulk lane, batch approve). But `client_contacts` rows come only from the seed, and roster senders are not authenticated | *Contacts* section in client settings; require DKIM or SPF pass for roster senders (plan 5.10) |

## Chapter 5: Good day

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 5.1 Intake and matching | **Partly** | Intake, threads, case reference and sender matching are built (`matching.py`). **SPF and DKIM are parsed and stored (`intake/auth-results.ts`) but never used** | Plan 5.10 item 3 |
| 5.2 File safety | **Built** | `services/scan`: ClamAV, content type (`filetypes.py`), HEIC (`images.py`), macros (`office.py`), encrypted PDFs (`pdf.py`), archives (`archive.py`), inline-image floor (`intake/plan.ts`) | none |
| 5.3 Extraction and code checks | **Built** | `read_document` (split, typed fields with source, confidence and status); `validate_nic`, `check_passport_mrz`, `compare_names`, `check_dates`, `compare_fields`, `check_university` | none |
| 5.4 RAG changes the answer | **Built** | `get_client_rules`, `search_policy` (hybrid plus rerank, client clauses first); eval reports with vs. without | none |
| 5.5 Gate and actions | **Built** | `gate/`, outbox, `save_record`, sheet, Slack, email, MCP ticket, welcome draft (`plan.py:427`) | Generalise the MCP hand-off (chapter 3) |

## Chapter 6: Near miss

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| Name variation, BRP rule, urgency | **Built** | `compare_names`; shared UK policy; lanes and priority | none |
| Review, edit and approve the email | **Partly** | Works (`/approvals/:id`, edit sheet), but each agent re-run adds another pending request, and the card stays after approve | Plan 1.1 |
| Reply joins the case | **Built** | Thread matching | none |
| Right-to-work check recorded; Ready blocked until then | **Built** | `/cases/:id/rtw-check` | none |
| Client sign-off | **Built** | SPEC-18 | none |

## Chapter 7: Bad day

| Row | Status | Evidence |
| --- | --- | --- |
| No attachment | Built | `checking.py:83` (asks for documents) |
| Password-protected PDF | Built | `scan/pdf.py` |
| Unsupported formats | Built | `filetypes.py` |
| Disguised program | Built | content-type check |
| ZIP | Built | `archive.py` (one level, limits) |
| Infected file | Built | ClamAV, quarantine, fail closed |
| Blurred photo | Built | low confidence, then a request |
| Hidden instructions | Built | `SECURITY_SUSPECTED_INJECTION`; outbound frozen (`plan.py`, `decision.frozen`) |
| Several people in one email | **Partly** | Flagged `MULTIPLE_IDENTITIES` and sent to review. The PRD (A3) says *split into one case per person*; the build scope did not promise it. Decide: keep "flag" or build the split |
| Forged sender | **Missing** | SPF and DKIM are not used (5.1) |
| Unknown sender | Built | triage case |
| Scanner down | Built | fails closed |
| Model provider down | **Partly** | Fallback is built (ADR-0032), but production has **no Anthropic key** (`ANTHROPIC_API_KEY` is empty in `deploy/env/production.sops.env`), so there is no fallback in production. Add the key or accept the risk |

## Chapter 8: Keeping cases moving

All **Built**:
- reminders and escalation (`scheduler/timers.py`)
- start-date escalation
- urgency in working days by country calendar (`lanes.py`, `py_common/calendar`)
- per-client cap and the bulk lane (`lanes.py`)
- exactly-once actions (ADR-0038)
- live board (SPEC-29)
- daily retention sweep (`app.yml:350`) and nightly backup

## Chapter 9: Extending

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 9.1 New client, no code | **Partly** | Blocked by `copy_from`, the JSON-only hand-off, no contacts, no People page | Chapters 2 and 4 changes |
| 9.2 New tool over MCP, no code | **Missing** | Chapter 3 | Plan Part 5 |
| 9.3 `check_public_holiday` | **Missing** | SPEC-26 *Not started*. The tool name is already in the activity labels and the security list, and `data/reference/holidays.yaml` and `py_common/calendar` exist | **Build SPEC-26.** The brief asks for it ("how you would extend with at least 1 tool"), and the PRD marks it Must |

## Chapter 10: Proving it

| Step | Status | Evidence | Change |
| --- | --- | --- | --- |
| 10.1 History, versions, cost | **Built** | Case page and record; SPEC-21 traces. SPEC-17 still has one open check (Kasun's case shows rule-set version, prompt versions and cost) | Tick SPEC-17's open check |
| 10.2 Evaluation | **Built** | `eval/`, `make eval` (SPEC-23); the judge and bake-off were not run (no Anthropic key) | Optional: run them once the key exists |
| 10.3 Separation | **Built** | isolation tests in ingestion, MCP server and intake; row-level security views (v0005) | none |
| 10.4 Outside-assistant tokens | **Partly** | The server is live and refuses unauthenticated calls. Tokens are only in `MCP_SERVER_TOKENS`, created for the three demo clients. `/mcp/healthz` returns 401 | Plan 1.4 and 5.7 |

## Production state (not in the story, found on the live site)

- Demo data is loaded: four demo clients, three demo candidates, two coordinators, and seven approvals on TB-2026-0001. Plan Part 3.
- `fake-orbit-mcp` runs in production. Plan Part 3, item 5.
- Unfinished specs: SPEC-06 (pull-mode check), SPEC-17 (one check), SPEC-20 (policy-upload check), SPEC-24 (first CI run), SPEC-26, SPEC-27.

---

## The work list

Ordered so the system stays usable at every step. Sizes: S is under a day, M is 1 to 3 days, L is more than 3 days.

### A. Fix what's broken (SPEC-30, *fixes from the product review*)

| # | Item | Size | Ref |
| --- | --- | --- | --- |
| A1 | Approvals: older pending requests marked superseded; card removed after a decision | M | plan 1.1 |
| A2 | Rules page shows the country and agency layers | S | plan 1.2 |
| A3 | Tools page shows the effective state; core tools locked | S | plan 1.3 |
| A4 | Outward MCP health path | S | plan 1.4 |
| A5 | Sender authentication in matching, roster and forwards | M | plan 5.10 item 3 |

### B. Make it usable for any client (SPEC-31, *client setup and people*)

| # | Item | Size | Ref |
| --- | --- | --- | --- |
| B1 | Create a client without `copy_from`; neutral defaults | M | plan 2.3 |
| B2 | Client settings form: hand-off, Slack, sheet, contacts, email-template overrides | M | 2.4, 4.2 |
| B3 | People page and API: candidates, placements, CSV upload | L | 4.1 |
| B4 | Rules page: explanation, form editor, history; country and agency layers editable | M to L | plan 2.1 |

### C. Clean production (SPEC-31 or ops)

| # | Item | Size | Ref |
| --- | --- | --- | --- |
| C1 | Split the seed into a production bootstrap and a demo seed; the demo seed refuses in production | M | plan Part 3 |
| C2 | Purge script (database, Qdrant, SeaweedFS); dry run on dev | M | plan Part 3 |
| C3 | Owner runs the backup and purge on production; remove `fake-orbit-mcp` and `ingest-demo` from the production steps | owner | plan Part 3 |
| C4 | Decide on the Anthropic fallback key for production | owner | 7 |

C3 must wait for B1 and B3; otherwise nobody can be onboarded after the purge.

### D. The brief's extension example (SPEC-26, already specified)

| # | Item | Size | Ref |
| --- | --- | --- | --- |
| D1 | `check_public_holiday`, switched on for Sri Lankan clients, changes a decision | S to M | SPEC-26 |

### E. Open MCP (SPEC-32 and 33, plus ADRs)

| # | Item | Size | Ref |
| --- | --- | --- | --- |
| E1 | ADRs: outbound MCP to admin-registered hosts (egress); third-party read tools for the agent | S | plan 5.6, 5.5 |
| E2 | Connections: auth variants, sealed credentials, OAuth, SSE, URL guard, status, sync | L | plan 5.2, 5.3 |
| E3 | Tool approval: full-contract pin, read or write, diff on change, rate limit | M | plan 5.2 |
| E4 | Tools page: built-in and MCP tools, groups, per-client switches | M | plan 5.4 |
| E5 | Agent uses MCP read tools (harness, schema check, fencing, budget) | M | plan 5.5 |
| E6 | MCP write tools as hand-off actions with argument mapping (replaces the ticket special case) | M | plan 5.5 |
| E7 | Outside-assistant tokens issued and revoked in the UI | M | plan 5.7 |

### F. Close the open specs

| # | Item | Size |
| --- | --- | --- |
| F1 | SPEC-06 pull-mode check | owner |
| F2 | SPEC-17 case-page check | S |
| F3 | SPEC-20 policy-upload check | S |
| F4 | SPEC-24 first GitHub run | owner |
| F5 | SPEC-27 demo and submission | last |

### Suggested order

1. **A** (fixes)
2. **D** (small, and the brief needs it)
3. **B1, B2, B3** (any client, people)
4. **C** (clean production)
5. **B4** (rules UX)
6. **E** (open MCP)
7. **F**

### Decisions needed from the owner

1. Shared knowledge uploads: compliance lead only (today), or the admin too?
2. Several people in one email: keep "flag for review", or build "split into one case per person" (PRD A3)?
3. Anthropic fallback key in production: add it, or accept no fallback?
4. Open MCP: egress option A or B, approval per agency or per client, and who may approve (plan 5.11)?
5. The agency name "TalentBridge": keep it or rename?
6. Audit-log rows of the demo: keep them or purge them?
