# Review of the specs against the PRD, scope and architecture

Nov 27, 2026. Written when the implementation specs were split into one file per spec.

The 28 source specs cover the architecture well, but a line-by-line check against the PRD (functional requirements A1–I34, the edge-case table, the output schema), the build scope (R1–R11, A1–A8, P1–P7, the definition of done) and the architecture found **52 gaps** and **17 conflicts**. Every gap is now written into the spec it belongs to, under **Review additions**, with its acceptance check and the commit it lands in. Nothing in the source specs was removed or reworded.

The most important gaps, because the demo or a never-cut item depends on them:

| Gap | Why it matters | Placed in |
| --- | --- | --- |
| G02 No `placements` table and no seeded candidates or placements | The PRD assumes placements exist before documents arrive; Gate C runs Kasun at Lumio and Northbank | SPEC-03 |
| G03 Coordinators see only their assigned clients | Scope P1 and the definition of done; no table or filter existed | SPEC-03, SPEC-05, SPEC-08 |
| G04 No offer letter or contract schema | Lumio requires a signed contract; Act 2 matches Priya's name on her offer | SPEC-01, SPEC-11 |
| G21 The coordinator records the UK right-to-work check | The PRD blocks Ready until it is recorded; Act 2 depends on it | SPEC-15, SPEC-16, SPEC-17 |
| G23 Batch approval of drafted requests | Act 3 and the scope's definition of done | SPEC-16, SPEC-17 |
| G05, G06 No attachment, failed scans and file-sharing links turn into drafted requests | The bad-day clip; "never stop silently" | SPEC-06, SPEC-09, SPEC-15 |
| G14 Hidden-instruction detector | The bad-day clip and the security cases in the evaluation | SPEC-11, SPEC-15 |
| G26 Retention deletion | Scope P3 is Must | SPEC-18 |
| G36 One-command local start for every process | Scope P6; SPEC-27's fresh-clone acceptance | RULES rule 11, every service spec |

## Precedence

The architecture is the build baseline and wins when documents disagree. Where it is silent, the PRD and the scope document fill the gap.

## Conflicts and how they were resolved

| # | Topic | PRD / scope says | Architecture says | Resolution |
| --- | --- | --- | --- | --- |
| C01 | Several people's documents in one email | Split into one case per person | Several identities detected; Needs review | Architecture: Needs review, with the identities listed for the coordinator to split (SPEC-11, SPEC-15) |
| C02 | Field status values | `found`, `missing`, `unreadable` | `found`, `not_found`, `unreadable` | Architecture values in contracts; the PRD's "missing" maps to `not_found` (SPEC-01) |
| C03 | Batch approval | Approve many drafted requests in one action (PRD H31, scope DoD Act 3) | No "approve all" on the review screen (ASI09) | Both hold: per-reason case review is never batched; **action approvals** of templated candidate requests can be batched, each previewed (SPEC-16, SPEC-17) |
| C04 | File-sharing links | Download if it opens without sign-in | Never fetched (SSRF) | Architecture: never fetched; reply asks for attachments (SPEC-06) |
| C05 | Bad roster rows | Flagged rows go to review with reasons | Valid rows continue, bad rows listed | Rows with a fixable problem (missing email, invalid NIC, formula) become cases in Needs review; rows that cannot be parsed are listed on the batch page only (SPEC-19) |
| C06 | Roster format | Spreadsheet (CSV and XLSX accepted) | CSV | Accept CSV and XLSX; the demo uses CSV (SPEC-07, SPEC-19) |
| C07 | Document schemas | Includes offer letter or contract, bank letter | Omits offer or contract; has "bank details form" | Add `offer_contract`; `bank_details` covers bank letters and forms (SPEC-01) |
| C08 | Degree verification for Northbank | Verified with the issuing university | Outside registries out of scope | `check_university` checks the recognised list; verification with the university is a coordinator step, so Northbank always reviews it (SPEC-15) |
| C09 | Roles | Coordinator, admin (scope P1) | "Four roles", lists coordinator, compliance lead, admin | Three account roles; client HR uses signed links without an account (SPEC-03) |
| C10 | Scan worker and upload settlement | — | Scan worker emits `case.files_ready` but has no database access | Settlement tracked through verdict objects in storage; `case.files_ready` is idempotent by upload ID (SPEC-07) |
| C11 | Two outboxes | — | API and workflow each have an outbox; only a Python relay is specified | One `outbox` table with a `producer` column; the SPEC-04 relay drains both (SPEC-03, SPEC-04, SPEC-05) |
| C12 | Who publishes `ingest.requested` | — | "API outbox, after the policy file's scan", but the API never sees scan results | Uploads carry a `purpose` (`case` or `policy`); the scan worker emits `ingest.requested` for policy uploads instead of `case.files_ready` (SPEC-01, SPEC-07, SPEC-20) |
| C13 | Placement vs case | A placement exists before documents arrive; a case is the working file for it | `cases` holds one row per placement; no `placements` table | Add `placements`; a case references a placement (SPEC-03) |
| C14 | Emergency contact | The agency standard requires it | No document type for it | `emergency_contact` extraction from the email body or any form (SPEC-01, SPEC-11) |
| C15 | Oversized files | Never stop silently; ask for smaller files | Oversized file refused with its reason | A single oversized file is recorded as rejected and turned into a candidate request; HTTP 413 only when the whole payload exceeds the provider limit (SPEC-06) |
| C16 | Roster size | "A spreadsheet of 25 contractors" with "two duplicate rows"; scope DoD "25 cases from one spreadsheet; duplicates merged" | SPEC-19: "a 25-row roster creates 25 cases" | The sample has 27 rows for 25 contractors: two rows duplicate others, so merging gives 25 cases (SPEC-11, SPEC-19) |
| C17 | What `check_public_holiday` does | A start date on a Poya day is flagged, with the next working day suggested; the new tool changes a decision | Counts working days before a start date, for urgency | The tool returns both: working days until the start, whether the start date is a holiday, and the next working day; a start date on a holiday becomes a cited Needs-review reason (SPEC-26) |

## Gaps and where they were placed

| ID | Requirement | Source | Placed in |
| --- | --- | --- | --- |
| G01 | Inbound email record: Message-ID, In-Reply-To, References, from, to, subject, body text, SPF/DKIM results, links found, forwarded original sender; upload files with purpose | Arch §7 ("upload records"), §10 flow 1; PRD A, B | SPEC-01, SPEC-03, SPEC-06 |
| G02 | `placements` table; seeded candidates, placements and past placements for the acts, with dates relative to today | PRD assumptions; scope A6 | SPEC-03, SPEC-27 |
| G03 | Coordinator-to-client assignment; API and inbox filter by it; cross-client test | Scope P1, P2; PRD client separation | SPEC-03, SPEC-05, SPEC-08 |
| G04 | Schemas for offer or contract, emergency contact, roster row, unknown document; a `CaseRecord` output model in the PRD's shape | PRD C8, data captured | SPEC-01 |
| G05 | Email without attachment: create or match the case, draft a polite request; use the email body as a source when it holds details | PRD A3, edge cases | SPEC-06, SPEC-09, SPEC-11 |
| G06 | Failed scans (corrupt, encrypted, unsupported, too large) and file-sharing links become drafted requests naming the file; infected files alert the coordinator and get a neutral resend request | PRD A3, edge cases; Arch §21 | SPEC-09, SPEC-14, SPEC-15 |
| G07 | Forwarded emails: attachments inside `message/rfc822` parts; match to the original candidate | PRD A3 | SPEC-06, SPEC-09 |
| G08 | Pasted logos and signature images ignored | PRD A3 | SPEC-06 |
| G09 | Per-email file-count limit; oversized single file recorded, not silently dropped | PRD A3 | SPEC-06 |
| G10 | Accepted formats listed exactly (PDF, JPG, PNG, HEIC, DOCX, CSV, XLSX, ZIP); system files in archives ignored | PRD A1, A3 | SPEC-07 |
| G11 | Stale ClamAV signatures fail closed | Scope P7; Arch §21 | SPEC-07 |
| G12 | DOCX reader; Sinhala, Tamil and handwriting-heavy documents marked unreadable and sent to review | PRD A1; scope R4 | SPEC-11 |
| G13 | Cross-document consistency (date of birth, start date); email and phone formats; signed before start | PRD D15, D16, data captured | SPEC-11, SPEC-14 |
| G14 | Hidden-instruction detector; a security flag freezes outbound actions | Arch §11, §15; PRD edge cases | SPEC-11, SPEC-15 |
| G15 | Reference data: recognised universities with alternative names, bank branch codes | Scope A5 | SPEC-12 |
| G16 | A client is a folder of files (settings, rules, templates, policies), validated with clear errors | Scope A1, A4 | SPEC-03 |
| G17 | Per-client email templates and tone; welcome email drafted on Ready | PRD F25, Act 1; scope R8 | SPEC-14, SPEC-15 |
| G18 | Outgoing email only to addresses already on the case | Scope P7 | SPEC-15 |
| G19 | Hand-off targets chosen from client settings (Northbank's email to HR) | PRD F23; Arch §2 | SPEC-15 |
| G20 | Orbit may start with items pending until day 14 | PRD clients table; Arch §2 | SPEC-03, SPEC-15, SPEC-18 |
| G21 | Coordinator records the UK right-to-work check; Ready blocked until it exists | PRD human control, Act 2 | SPEC-15, SPEC-16, SPEC-17 |
| G22 | Correct an extracted value, recorded in history | PRD H29 | SPEC-16, SPEC-17 |
| G23 | Batch approval of drafted requests | PRD H31; scope DoD | SPEC-16, SPEC-17 |
| G24 | Case page shows rule, prompt and model versions and cost; signed document URL endpoint | Scope DoD, P4; Arch §18 | SPEC-17 |
| G25 | Token and cost accounting per model call, stored per run, case and client | PRD NFR traceability; scope P4 | SPEC-03, SPEC-10, SPEC-14 |
| G26 | Retention deletion per client, on demand and scheduled; Ready to Closed when the start date passes | Scope P3; PRD lifecycle | SPEC-18 |
| G27 | Escalate when not Ready 5 working days before start; Slack message when the start date is at risk | PRD G27; Arch §15 | SPEC-18 |
| G28 | Personal data masked in logs at the source | Scope P3; Arch §20 | SPEC-04 |
| G29 | One client's surge cannot starve another client's urgent case | PRD NFR fairness | SPEC-09 |
| G30 | Files arriving during a run trigger one more Checking pass; stale events dropped by expected case version | Arch §8, §17 | SPEC-09 |
| G31 | Circuit breaker; all models down parks the case on a delay queue; refusal goes to review | Arch §13 | SPEC-10, SPEC-14 |
| G32 | Embeddings down means BM25-only and degraded; workers refuse to start on an embedding-model mismatch | Arch §13 | SPEC-12, SPEC-13 |
| G33 | Roster: XLSX, duplicate merge, returning-contractor link, formula cells as text; sheet writes escaped | PRD Act 3, edge cases | SPEC-15, SPEC-19 |
| G34 | Lanyard's read-only tools as an MCP server (Should) | Scope A8 | SPEC-19 |
| G35 | Reopen endpoint; withdrawal closes a case | Arch §8, §18 | SPEC-16, SPEC-20 |
| G36 | Dockerfile and compose entry for every process | Scope P6 | RULES rule 11; every service spec |
| G37 | Sampled audit of automatic approvals (5% of Lumio) (Should) | Arch §15 | SPEC-16 |
| G38 | Security cases in the evaluation set; cross-client leakage, straight-through rate, time to first response, cost per placement, coordinator touches in the report | Scope P5, P7; PRD success metrics | SPEC-23 |
| G39 | Load test with 200 placements and the fake LLM (Could) | Scope P5; Arch §24 | SPEC-23 |
| G40 | Online evaluators on sampled live runs (Should) | Arch §23 | SPEC-23 |
| G41 | Dead-letter replay script (Should) | Arch §21 | SPEC-04 |
| G42 | Fourth client added live with no code change (Could) | Scope A1 | SPEC-27 |
| G43 | SPF and DKIM results recorded; per-sender rate limit (Should) | Scope P7 | SPEC-06 |
| G44 | `Idempotency-Key` header on every POST; cursor paging | Arch §18 | SPEC-05 |
| G45 | Demo dates relative to today; the twist run names its placement so matching is not ambiguous | PRD acts | SPEC-27 |
| G46 | Queue-depth autoscaler (Could) | Arch §22 | SPEC-25 |
| G47 | SPEC-11 and SPEC-23 both build a sample generator | Specs | SPEC-11 starts it in `data/samples/generator/`; SPEC-23 extends it |
| G48 | SPEC-09 needs urgency before the working-day calendar exists (SPEC-18) | Specs | SPEC-09 uses calendar days; SPEC-18 switches to working days |
| G49 | Two placements fit one email: triage with both listed | PRD B6 | SPEC-09 |
| G50 | `resolve_client` and `resolve_institution` (SPEC-13) not in SPEC-14's tool list | Arch §9 | SPEC-14 |
| G51 | Image quality and evidence boxes: vision readers rarely return reliable boxes | Arch §11, §18 | SPEC-11, SPEC-17 (`bbox` nullable; viewer falls back to the page) |
| G52 | Backend for Lumio's "real" spreadsheet not chosen | Scope R7 | SPEC-15 decision |

## Open decisions to settle before the spec that needs them

| Decision | Needed by | Options | Note |
| --- | --- | --- | --- |
| ~~Primary and fallback LLM providers~~ | SPEC-10 | **Decided 2026-11-27:** OpenAI primary, Anthropic fallback (Opus 5.5 / Sonnet 5.5 / Haiku 5.5); ADR-032 | Exact OpenAI snapshot IDs still to pin at SPEC-10 commit 1 |
| ~~Inbound email provider~~ | SPEC-06 | **Decided 2026-11-27:** Gmail API with Pub/Sub (push on the VM, pull on a laptop); Gmail API for sending; ADR-031 | Still open: free Gmail account (OAuth refresh token) or Workspace mailbox (service account) |
| ~~Lumio spreadsheet backend~~ | SPEC-15 | **Decided 2026-11-27:** Google Sheets via a service account; XLSX for tests; ADR-033 | — |
| Slack workspace and webhook | SPEC-15 | Incoming webhook | Faked locally |
| VM provider and region | SPEC-25 | — | Latency to Colombo vs UK data expectations |
| Expose Lanyard as an MCP server | SPEC-19 | Build or cut | Cut line 4 |
| Starting budgets, thresholds and timer defaults | SPEC-14, SPEC-18 | — | Tuned from the first evaluation runs |
