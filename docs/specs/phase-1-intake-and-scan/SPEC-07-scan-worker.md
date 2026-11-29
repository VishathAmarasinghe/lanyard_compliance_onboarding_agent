# SPEC-07 · Scan worker

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 1 · Intake and scan | Done | Full · Must (scope R2, P7; never cut) | `spec/07-scan-worker` |

## Goal

Every file is checked and scanned before anything else reads it; any failure keeps it in quarantine.

## Depends on

SPEC-02, SPEC-04.

## Paths

`services/scan/`.

## Context to read

- `docs/architecture.md` §5 (High-level architecture: path of a file)
- `docs/architecture.md` §7 (Services and boundaries: the scan worker must never reach the internet or the database)
- `docs/architecture.md` §10 (End-to-end data flows: flow 1, steps 4 and 5)
- `docs/architecture.md` §11 (Extraction design: messy-input table)
- `docs/architecture.md` §20 (Security architecture: ASI05, network zones)
- `docs/architecture.md` §21 (Failure handling: ClamAV down, infected, corrupt)
- `docs/product/build-scope.md` — "Security (P7)"

## Builds

- A consumer of `scan.requested` that runs on the `scan` network only.
- Checks in order: size, true type against an allow-list, archive limits (depth, file count, expansion ratio, no encrypted archives), ClamAV `INSTREAM`, Office macros (oletools), PDF active content and encryption (PyMuPDF).
- Image normalisation: HEIC to JPEG, metadata stripped, re-encoded.
- Clean copy to the `clean` bucket with `scan.passed`, or `scan.failed` with a reason; `case.files_ready` when every file in an upload is settled.
- Scanner errors retry and then dead-letter; a file is never passed on error.

## Acceptance

- [x] EICAR fails as infected; a password-protected PDF fails as encrypted; a generated archive bomb fails.
- [x] A HEIC photo comes out as a JPEG with no metadata.
- [x] With ClamAV stopped, the job dead-letters and nothing appears in `clean`.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(scan): add scan worker with file type allow-list` | Worker skeleton, type checks |
| 2 | `feat(scan): add ClamAV scanning with fail-closed handling` | ClamAV client, error path |
| 3 | `feat(scan): add archive limits and nested file handling` | Archive module |
| 4 | `feat(scan): add macro and PDF active-content checks` | Office and PDF checks |
| 5 | `feat(scan): normalise images and write clean copies` | Image module, clean writer |
| 6 | `feat(scan): emit files-ready when an upload is settled` | Upload tracking |
| 7 | `test(scan): add EICAR, encrypted, archive-bomb and outage tests` | Tests |

## Agent notes

Build the EICAR string and the archive bomb at test time; never commit them as files, or scanners will flag the repository.

## Review additions

**R07-1 · The allow-list, exactly** (REVIEW G10, PRD A1). True types allowed: PDF, JPEG, PNG, HEIC/HEIF, DOCX, XLSX, CSV (as UTF-8 text), and ZIP as a container only. Everything else fails as `unsupported`, including Apple Pages, RAR, 7z, video, executables, and macro-enabled Office types (`.docm`, `.xlsm`, and any OOXML with a `vbaProject.bin`), which fail as `macro`. A file whose name says one type and whose content is another is judged by content, and the mismatch is recorded on the verdict. Lands in commits 1 and 4.

- [x] A PNG renamed `passport.pdf` passes as PNG with `name_mismatch=true`; an executable renamed `.pdf` fails as `unsupported`.

**R07-2 · Archives in detail** (PRD A3). One level of nesting (a ZIP inside a ZIP is allowed, a third level fails as `archive_limit`). Ignore system entries (`__MACOSX/`, `.DS_Store`, `Thumbs.db`, `desktop.ini`) without counting them. Each accepted member becomes its own file with a new `file_id`, `source='archive_member'` and `parent_file_id`, and goes through every check including ClamAV. A password-protected archive fails as `encrypted`. Lands in commit 3.

- [x] A ZIP with a PDF, a JPEG and `__MACOSX/` entries yields two verdicts, both scanned.

**R07-3 · Stale signatures fail closed** (REVIEW G11, scope P7). Before scanning, check the ClamAV signature age (`VERSION` command); older than a setting (default 24 hours) is treated like a scanner outage: retry, then dead-letter, never pass. Expose the age as a metric for SPEC-21. Lands in commit 2.

- [x] With the signature-age limit set to zero, a clean PDF dead-letters and nothing reaches `clean`.

**R07-4 · Images: fix rotation, keep quality hints** (PRD C12, Arch §11). Apply EXIF orientation before stripping metadata, so rotated phone photos arrive upright. Record image-quality hints on the verdict (pixel size, a blur score such as Laplacian variance, mean brightness) for the SPEC-11 confidence function. Lands in commit 5.

- [x] A JPEG with EXIF orientation 6 comes out rotated upright with no EXIF block.

**R07-5 · Settlement without a database** (REVIEW C10). The scan worker has no database access, so it tracks settlement in storage: after each verdict it writes `verdicts/{upload_id}/{file_id}.json` to the quarantine bucket and counts the prefix against `expected_file_count` (plus archive members it created). When all are settled it emits `case.files_ready` with `idempotency_key = upload_id`; two workers finishing at once may both emit, and the SPEC-04 inbox makes the second one harmless. Lands in commit 6.

- [x] Two scan workers finishing the last two files of one upload at the same moment lead to one case update.

**R07-6 · Policy uploads go to ingestion** (REVIEW C12). For uploads with `purpose=policy`, emit `ingest.requested` (with client or `shared`) instead of `case.files_ready`, and only for passed files. Lands in commit 6.

**R07-7 · Container** (RULES rule 11). `Dockerfile` (non-root, read-only root filesystem, no network except `scan`) and the `deploy/compose/app.yml` entry. Lands in commit 1.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | python-magic for the true type? | No: in-house sniffing against the exact allow-list (magic bytes, ISO-BMFF brands, the OOXML content types), with no native library; anything not recognised is `unsupported` | Claude (agent) |
| 2026-11-27 | PyMuPDF version? | 1.28.x: PyMuPDF 2.x bundles onnxruntime and layout models, which a minimal scanner should not carry | Claude (agent) |
| 2026-11-27 | Settlement markers? | `verdicts/{tenant}/{upload_id}/{file_id}.json` in quarantine, one per uploaded file holding all its verdicts (archive members are checked inline in the same job), counted against `expected_file_count`; `case.files_ready` has a deterministic message ID | Claude (agent) |
| 2026-11-27 | Order of ClamAV and type refusals? | Bomb limits first, then ClamAV for every file, then type refusals, so an infected file is always reported as infected (the EICAR file is plain text) | Claude (agent) |
| 2026-11-27 | Archive member identity? | `uuid5(parent_file_id, path)`, so a redelivered job produces the same verdicts; `parent_file_id` is the uploaded archive, also for members of a nested archive | Claude (agent) |
| 2026-11-27 | Signature age limit? | 24 hours by default (R07-3); the local `.env.example` allows 72 because a laptop's ClamAV volume can lag upstream, which published about every two days here | Claude (agent) |
| 2026-11-27 | A consumer without a database? | `StatelessConsumer` in py-common (outside this spec's paths): the same parse, retry and dead-letter path as the inbox consumer, with idempotency from deterministic keys instead of the inbox | Claude (agent) |
| 2026-11-27 | More active content? | Also refused: ActiveX controls, embedded OLE packages and remote templates in Office files; `/XFA`, `/SubmitForm`, `/ImportData` and `/GoToE` in PDFs | Claude (agent) |
| 2026-11-27 | Clean copies? | Images are re-encoded from raw pixels (HEIC to JPEG, JPEG and PNG kept); other files are copied byte for byte; the verdict's SHA-256 is the original file's | Claude (agent) |
| 2026-11-28 | ClamAV published nothing for 3 days (found by the SPEC-23 run): every file was refused and dead-lettered although freshclam reported the signatures current. How should freshness work? | ADR-0044: a separate `clamav-updater` (the only ClamAV process with internet; clamd has none) records each successful check; signatures up to `SCAN_SIGNATURE_MAX_AGE_HOURS` are trusted alone, up to `SCAN_SIGNATURE_HARD_MAX_AGE_HOURS` (168) only while the updater checked within `SCAN_UPDATER_MAX_SILENCE_HOURS` (6) and clamd loaded what it found, never after; a scanner outage holds files (`SCAN_OUTAGE_HOLD_HOURS`, 24) instead of dead-lettering them in minutes; alerts for a silent updater and held files | Vishath |
| 2026-11-29 | A Markdown policy uploaded on the knowledge screen (which says "PDF, DOCX or Markdown") was refused as `unsupported: unrecognised content`, and the refusal never reached the screen, so it showed "Scanning" forever (found on the hosted site; `make ingest-demo` skips the scanner) | Detection gains `text` (any UTF-8 text that is not CSV) and `markdown`. `text` is not allowed on its own. A policy upload accepts PDF, DOCX and ZIP, plus UTF-8 text or CSV named `.md`/`.markdown`, passed as `text/markdown` with the clean key `.md`; anything else is `unsupported` ("a policy must be a PDF, DOCX or Markdown (.md) file"). A case upload refuses plain text. ClamAV still runs first. A settled policy upload always publishes `ingest.requested`, with `refused` beside `files`, so ingestion records every verdict; a policy upload without its scope is a PermanentError, not a silent drop. This supersedes SPEC-12's 2026-11-27 row on Markdown | Agent (user asked) |
| 2026-11-29 | A ZIP policy upload (API only: the knowledge screen accepts `.pdf`, `.docx`, `.md`) | Its members are scanned and indexed, but the workflow is the only writer of member rows (case uploads), so the archive's own row keeps `pending` on the knowledge screen. Known limitation, left open: the screen never offers ZIP | Agent |
