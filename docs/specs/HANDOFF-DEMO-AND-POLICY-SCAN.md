# Handoff: demo walkthrough and the policy-scan fix (2026-11-29)

Temporary file for the next session. Delete it once the work below is committed and the demo is recorded.

## 1. Context

- The user is preparing the submission video. The first half is slides (`ppt.content.txt`); the second half is a live demo.
- The demo plan is `docs/recording-checklist.md` (SPEC-27 R27-4). It has 12 segments, a full cut (about 16 min) and a tight cut (about 9 min), and an open-decisions table (D1 to D6).
- The user chose the **hosted site** (`https://lanyard.vishathamarasinghe.com`) and **their Gmail in Chrome**.
- Claude must not type the Lanyard password on the hosted site (production). The user signs in themselves; they are currently signed in as admin in Chrome.

## 2. Walkthrough so far (hosted site, Chrome)

Done:
- **Knowledge → test search.** "Is a biometric residence permit accepted as right-to-work evidence?" returns UK RTW §2.2 at score 0.999. This works.
- **Tools page.** 16 tools, each with description, risk, approval and timeout. No `check_public_holiday` yet.
- **Case TB-2026-0001** (Kasun, Lumio). The PDF viewer, values with confidence, and cited reasons all work.

Blockers found on the hosted site:

| # | Blocker | Needed |
| --- | --- | --- |
| 1 | Admin → Email: mailbox **Not connected**. | The user clicks Connect Gmail and approves OAuth. A **second** Gmail account is needed to send as the candidates. |
| 2 | Policy upload stuck on "Scanning". | **Fixed in code** (section 3), not yet deployed. |
| 3 | Act 1 can't reach Ready: the contract says start **11 Dec 2026**, the placement record says **14 Dec**; no **emergency contact** in Kasun's PDF. The agent flagged both correctly. | Seed the start date to 11 Dec, and put the emergency contact in Kasun's email body (it is read as a document). |
| 4 | TB-2026-0001 holds the same PDF six times (24 documents), left over from smoke tests. | A demo reset on production, after the user's explicit OK. |
| 5 | No MCP connection registered (Orbit), although `lanyard-fake-orbit-mcp-1` runs on the VPS. | Register it in Admin → MCP for segment 7. |
| 6 | SPEC-26 (`check_public_holiday`) not built. | Build it for segment 9. |
| 7 | SPEC-27 demo targets (`make demo-*`) are still stubs. | `demo-reset` at least. |

A stray row stays on production: `onboarding-policy.md` (Lumio, upload `01a225bf-1c94-…`, file `01a225bf-1c95-…`) with `scan_status = 'pending'`. The fix does not repair old rows. After deploying, set it to `failed` / `unsupported` by hand with the user's OK, or leave it.

## 3. The policy-scan fix (built, uncommitted)

### Root cause, from the VPS logs at 05:20:11

1. **Markdown refused.** `services/scan/src/lanyard_scan/filetypes.py` had no text kind, so `.md` came out as `unsupported: unrecognised content`, although the Knowledge page says "PDF, DOCX or Markdown". `make ingest-demo` skips the scanner, which hid it.
2. **The refusal was never recorded.** For a policy upload, `worker.py._settle` logged "no passed file; nothing to ingest" and returned. Only the case workflow writes `upload_files.scan_status`, and `scan.failed` has no queue binding. The row stayed `pending`, shown as "Scanning", forever.
3. **The same shape in ingestion.** A file that passed the scan but failed parsing or the control block before `register_version` would show "Ingesting" forever.

### Changes, by owning spec

| Spec | File | Change |
| --- | --- | --- |
| SPEC-01 | `packages/contracts/src/lanyard_contracts/events.py` (+ `make gen`: `lanyard.schema.json`, ts-common `types.ts`, `zod.ts`) | `IngestRequested.files` may be empty; new `refused: list[FailedVerdict]`; at least one of the two is required. |
| SPEC-07 | `services/scan/src/lanyard_scan/filetypes.py` | New `Kind.TEXT` (`text/plain`) and `Kind.MARKDOWN` (`text/markdown`); `_as_text` helper; `allowed` excludes TEXT. |
| SPEC-07 | `services/scan/src/lanyard_scan/pipeline.py` | `scan(..., purpose=)`. A policy accepts PDF, DOCX and ZIP, plus UTF-8 text or CSV named `.md`/`.markdown` (passed as `text/markdown`, clean key `.md`). Anything else is `unsupported` with "a policy must be a PDF, DOCX or Markdown (.md) file". A case upload refuses TEXT as "plain text file". ClamAV still runs first. |
| SPEC-07 | `services/scan/src/lanyard_scan/worker.py` | Passes `purpose`. A policy upload always publishes `ingest.requested` with `files` and `refused`; a missing `client_id` is a PermanentError. |
| SPEC-12 | `services/ingestion/src/lanyard_ingestion/worker.py` | Records every verdict on `upload_files` in the consumer's transaction (`context.connection`), returns if nothing passed, and records `ingest_failure_reason` for files refused before registration. |
| SPEC-12 | `services/ingestion/src/lanyard_ingestion/registry.py` | `record_scan_verdict`, `record_ingest_failure`. |
| SPEC-12 | `services/ingestion/src/lanyard_ingestion/pipeline.py` | `FailedFile` gains `file_id` and `registered`. |
| SPEC-03 | `packages/db/src/lanyard_db/migrations/versions/v0016_policy_upload_status.py` | New column `upload_files.ingest_failure_reason` (at most 500 characters); a column-level `GRANT UPDATE` of the scan-result columns to `lanyard_ingestion`; a RESTRICTIVE policy `ingestion_policy_files` limiting it to policy uploads. Local DB is now at 0016. |
| SPEC-20 | `apps/api/src/admin/knowledge.ts` (+ regenerated `apps/api/src/db/schema.generated.ts`) | The version column shows "waiting for the scan", "being indexed", "refused by the scan: <reason>" or "could not be read: <reason>"; status is `failed` for both refusals. |

Tests added:
- `services/scan/tests/test_scan_filetypes.py`, `test_scan_pipeline.py` (five policy and Markdown tests) and `test_scan_worker.py` (all-refused upload settles; Markdown reaches ingestion).
- `packages/db/tests/test_db_policy_uploads.py` (new: four tests on the grant and RLS).
- `services/ingestion/tests/test_ingestion_integration.py` (a refused file recorded; Markdown with no control block recorded as unreadable while the good file still indexes).
- `apps/api/src/people.int.test.ts` (the Knowledge list in its four states).

### Results

| Suite | Result |
| --- | --- |
| `uv run pytest services/scan/tests` (minus the clamav integration test) | 73 passed |
| `uv run pytest packages/contracts` | 200 passed |
| `uv run pytest packages/db/tests services/ingestion/tests -m "integration or not integration"` | 193 passed |
| `pnpm --filter @lanyard/api test:integration` | 61 passed |
| `make check` | Last run: one mypy error, fixed (a typed `verdicts` list in the ingestion worker). The final rerun is in section 4. |

Note: `-p no:warnings` breaks pytest collection in this repo (`filterwarnings` marker); don't use it.

## 4. Still to do

1. **`make check` is green** (second session, 2026-11-29): exit 0; 1134 Python tests, api 88, web 41, ts-common 127. `test:integration` for the API: 61 passed. A review fix went in: `replaceAll` for the refusal reason in `knowledge.ts`.
2. Not done yet:
   - ~~decisions-log rows~~ done: SPEC-07 (Markdown policy rule; ZIP policy known limitation) and SPEC-12 (verdict recording, migration 0016);
   - no ADR: the change fits the existing SPEC-07/12 decisions.
3. **The user commits** (never `git add`/`commit` here). Suggested grouping: contracts (SPEC-01), scan (SPEC-07), migration plus DB test (SPEC-03), ingestion (SPEC-12), API (SPEC-20).
4. **Deploy to the VPS, after the user commits** (`deploy.sh` takes only a commit SHA). Follow `deploy/README.md`; migration 0016 runs in the deploy. Rebuild the scan-worker, ingestion-worker and api images. SSH: `ssh -i ~/.ssh/lanyard_vps_ed25519 vishamar@77.216.143.58`; `docker ps` and `docker logs` work without sudo.
5. **Re-test on the hosted site.** Upload `data/policies/lumio/onboarding-policy.md` in Knowledge (scope Lumio): it should go from Scanning to Ready as version 1.0 (or a new version). A `.txt` should show "refused by the scan: unsupported".
6. Resolve blockers 1 and 3 to 7 in section 2, then continue the Chrome walkthrough from segment 3 of `docs/recording-checklist.md`.
7. Open decisions for the user: D2 (sender Gmail accounts), D3 (a real Lumio Google Sheet: `LUMIO_SHEET_ID` is a dummy locally), D4 (build SPEC-26), D5 (build the SPEC-27 demo targets), and a demo reset on production.

## 5. Gotchas

- Markdown policies need a control block near the top: `Version:`, `Effective date: YYYY-MM-DD` (optional `Document type`, `Country`, `Contract types`). Without it the file now shows "could not be read: document control block has no version".
- The `activity/routes.ts` TypeScript diagnostic in the IDE (`sender: string | null | undefined`) comes from SPEC-29 work, not this change. Check it in `make check`'s typecheck output.
