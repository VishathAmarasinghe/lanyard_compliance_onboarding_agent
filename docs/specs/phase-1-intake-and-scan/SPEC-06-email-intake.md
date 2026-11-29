# SPEC-06 · Email intake and upload

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 1 · Intake and scan | In progress | Full · Must (scope R1, R2, P7) | `spec/06-email-intake` |

## Goal

Inbound emails and manual uploads land safely in quarantine, with a scan requested for every file.

## Depends on

SPEC-05.

## Paths

`apps/api/src/intake/`, `scripts/dev/`.

## Context to read

- `docs/architecture.md` §10 (End-to-end data flows: flow 1, email intake and scan)
- `docs/architecture.md` §18 (Frontend and API: `POST /webhooks/email`, `POST /intake/upload`)
- `docs/architecture.md` §20 (Security architecture: HMAC, upload limits, never fetching links)
- `docs/product/prd.md` — Functional requirements A (Intake), and the edge-case table
- `docs/product/build-scope.md` — R1, R2, "Security (P7)"

## Builds

- `POST /webhooks/email` behind an adapter interface, with one adapter for the chosen email provider and a test adapter; HMAC signature and timestamp checks.
- Dedupe by `Message-ID`; attachments and pasted images extracted; per-file and per-email size limits.
- Files stored in quarantine under `quarantine/{tenant}/{upload_id}/{sha256}`; upload records and one `scan.requested` per file written in the same transaction.
- File-sharing links recorded as found, never fetched.
- `POST /intake/upload` for coordinators.
- `make send-email FILE=...` posts a sample email to the local webhook.

## Acceptance

- [x] A repeated webhook creates nothing new.
- [x] A bad signature gets 401; an oversized file is refused with its reason.
- [x] A test proves no outbound request is made for a link in the email body.
- [x] Upload rows and outbox rows commit together or not at all.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(api): add email adapter interface with signature checks` | Adapter interface, provider and test adapters |
| 2 | `feat(api): store inbound attachments in quarantine with dedupe` | Intake handler, storage calls |
| 3 | `feat(api): request scans through the outbox` | Outbox writes, tests |
| 4 | `feat(api): add manual upload endpoint for coordinators` | Upload route |
| 5 | `chore(dev): add script to send sample emails to the webhook` | Dev script, Makefile target |

## Agent notes

The email provider is still an open question (architecture section 28); keep the adapter thin so the choice is one file.

## Review additions

**R06-1 · Store the email, not just the files** (REVIEW G01). Write an `inbound_emails` row (thread headers, sender, recipients, subject, body text, received time) in the same transaction as the upload. Case matching (SPEC-09) and body-as-source extraction (SPEC-11) read it. The body is untrusted data and is never rendered as HTML. Lands in commit 2.

- [x] A webhook with `In-Reply-To` and `References` headers stores both.

**R06-2 · Email with no attachment** (REVIEW G05, PRD A3). When no file goes to scan (no attachment, or every file rejected at intake), the API writes `case.files_ready` with zero passed files to the outbox in the same transaction, so the workflow still matches the case and drafts a polite request. Nothing stops silently. Lands in commit 3.

- [x] An email with no attachment produces one `case.files_ready` with an empty file list.

**R06-3 · Oversized files and too many files** (REVIEW G09, C15). Per-file size, per-email total size and per-email file count are settings. A file over its limit is not stored; it gets an `upload_files` row with `intake_rejection='too_large'` (or `too_many_files`) so the case asks for smaller or fewer files. Return HTTP 413 only when the whole request exceeds the provider payload limit. Lands in commit 2.

- [x] An email with one 40 MB file and one small PDF stores the PDF, records the large file as rejected, and returns 202.

**R06-4 · Forwarded emails** (REVIEW G07, PRD A3). Attachments of type `message/rfc822` (and `.eml`) are opened in the API only to the MIME level: their own attachments are extracted as `forwarded_attachment` files, and the original sender is stored in `forwarded_from`. The API never parses document contents. Lands in commit 2.

- [x] A forwarded email with a PDF inside yields one `scan.requested` for the inner PDF and stores the original sender.

**R06-5 · Pasted images, logos and signatures** (REVIEW G08, PRD A3). Inline images are kept as `inline_image` files only when they pass a size and dimension floor (settings, for example 30 KB and 400 px on the short side); smaller inline images (logos, signature images, tracking pixels) are recorded as ignored and not scanned. Lands in commit 2.

- [x] An email with a 4 KB logo and a phone photo pasted inline sends only the photo to scan.

**R06-6 · File-sharing links** (PRD A3, REVIEW C04). Detect links to Google Drive, OneDrive, Dropbox, WeTransfer and similar hosts; store host and kind in `links_found`, never the full URL in logs, and never fetch them. The case then asks for the files as attachments (SPEC-14, SPEC-15). Lands in commit 2.

**R06-7 · Sender checks** (REVIEW G43, Should). Record SPF and DKIM results from the provider payload on `inbound_emails`. Rate-limit each sender address in Valkey (setting); over the limit, store the email but mark it `rate_limited` for triage instead of creating scan work. Lands in commit 1, or cut if behind.

- [x] SPF and DKIM results appear on the stored email.

**R06-8 · Upload purpose** (REVIEW C12). `POST /intake/upload` takes `purpose=case` (with an optional `placement_id` or case ID, used by the twist run in SPEC-27) or, for the compliance lead in SPEC-20, `purpose=policy` with a client or `shared`. Lands in commit 4.

- [x] A manual upload naming a placement carries the placement ID through to `case.files_ready`.

**R06-9 · The Gmail adapter** (decided 2026-11-27). Gmail has no inbound-parse webhook that posts the email. It sends a push notification, and the API then fetches the email. The adapter interface stays the same: the adapter's output is the same parsed email, and everything after it (R06-1 to R06-8) is unchanged. Lands in commit 1, with fetch and parse in commit 2.

> **Superseded in part by ADR-0045 (SPEC-28, 2026-11-29):** the static `GMAIL_READ_CREDENTIALS` credential is gone. The adapter reads the mailbox an admin connects in Settings → Email, with the refresh token sealed in `mailbox_connections`; `invalid_grant` marks it `needs_reconnect`. The signed test adapter stays available beside push whenever `WEBHOOK_HMAC_SECRET` is set.

1. **Watch.** `users.watch` on the compliance mailbox publishes to a Google Cloud Pub/Sub topic; `gmail-api-push@system.gserviceaccount.com` is granted publish on that topic. A watch expires after 7 days, so the API renews it once a day. Renewal is idempotent.
2. **Receive.** Two modes behind one setting, `EMAIL_MODE`:
   - `push` (VM): a Pub/Sub push subscription posts to `POST /webhooks/email`.
   - `pull` (laptop, for recording the demo against a real inbox without a public URL): a small loop in the API pulls the same subscription.
   - `test` (default for tests and CI): the existing test adapter.
3. **Verify.** In push mode the request carries a Google-signed OIDC token. Verify its signature, issuer, audience (the webhook URL) and the push service account's email. This replaces the HMAC check: a missing or bad token gets 401. The replay window uses the Pub/Sub `publishTime`.
4. **Fetch.** The notification carries only the mailbox and a `historyId`. Call `users.history.list` from the last stored history ID, then `users.messages.get(format=raw)` for each added message, and parse the raw MIME with the same parser as before. Store the new history ID in `mailbox_cursors` in the same transaction as the uploads. Dedupe on both the Pub/Sub message ID and the email's `Message-ID`, because Pub/Sub delivers at least once.
5. **Sender checks for free.** Read SPF and DKIM from Gmail's `Authentication-Results` header (R06-7).
6. **Limits.** Gmail caps an email at 25 MB, so the per-email total limit defaults to 25 MB.
7. **Credentials.** The API holds a credential with the `gmail.readonly` scope only. Sending is done by the action runner with a separate `gmail.send` credential (SPEC-15), so neither process can do both.
   - For a free Gmail account, use an OAuth client and a stored refresh token. If the OAuth consent screen is in "Testing" status, Google expires refresh tokens after 7 days, so re-authorise before recording the video and after deploying.
   - For a Google Workspace mailbox, use a service account with domain-wide delegation instead.
   - Credentials come from the secret store, never from files in the repository.

- [x] A push request with a forged or missing OIDC token gets 401 and creates nothing.
- [x] One Pub/Sub notification delivered twice fetches and stores the email once.
- [ ] In `pull` mode, an email sent to the real test mailbox becomes an upload within one pull interval.
- [x] Missing a notification loses nothing: the next notification's `history.list` from the stored cursor picks up the skipped message.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Which inbound email provider? | Gmail API with Pub/Sub notifications (push on the VM, pull on a laptop); the API holds `gmail.readonly` only; ADR-031 | You |
| | Free Gmail account or Workspace mailbox? | _Decide before commit 1: OAuth refresh token, or a service account with delegation_ | |
| 2026-11-27 | Free Gmail account or Workspace mailbox? | Both, chosen by the credential in the secret store: Google's `authorized_user` JSON (OAuth client and refresh token) or `service_account` JSON (domain-wide delegation, `subject` = the mailbox) | Claude (agent) |
| 2026-11-27 | Test adapter format? | `POST /v1/webhooks/email` with `{raw: base64 RFC 5322, spf?, dkim?, received_at?}`, signed `x-lanyard-signature: v1=<hex HMAC-SHA256 of timestamp.body>` with `x-lanyard-timestamp`; several signatures allowed while rotating | Claude (agent) |
| 2026-11-27 | Whole-request limit? | `WEBHOOK_MAX_BODY_BYTES` = 100 MB: the raw email is base64 inside JSON, so a 40 MB attachment arrives as about 72 MB (R06-3 acceptance); only over this is the answer 413 | Claude (agent) |
| 2026-11-27 | Reason for too many files? | `rejected_at_intake`: the `FailureReason` contract has no `too_many_files`; the per-file reason stays `too_large` | Claude (agent) |
| 2026-11-27 | Where do `rate_limited` and ignored inline parts live? | New columns `inbound_emails.rate_limited` and `ignored_parts` in migration 0006 (packages/db, outside this spec's paths, needed by R06-5 and R06-7) | Claude (agent) |
| 2026-11-27 | How does a manual upload's placement reach the workflow? | On `uploads.placement_id` (the `FilesReady` contract has no placement field); the workflow reads the upload row when it settles, and checks the uploader may see that client | Claude (agent) |
| 2026-11-27 | Which links are recorded? | File-sharing hosts only (Drive, OneDrive, Dropbox, WeTransfer and similar), by host and kind; ordinary links (signatures, websites) are not "links found" | Claude (agent) |
| 2026-11-27 | Pub/Sub without a client library? | Gmail and Pub/Sub REST calls through google-auth-library; pull mode uses a separate subscriber credential (`GMAIL_PUBSUB_CREDENTIALS`); notifications older than `GMAIL_REPLAY_WINDOW_SECONDS` (1 day) are dropped, which loses nothing because the history cursor picks their mail up | Claude (agent) |
| 2026-11-27 | Watch renewal and the cursor? | A renewal never moves an existing cursor forward (that would skip unprocessed mail); it only starts the cursor when there is none. A cursor older than Gmail keeps triggers a re-read of the last 8 days, deduplicated by Message-ID | Claude (agent) |
| 2026-11-27 | Email without a Message-ID? | A stable one is derived from the raw bytes' SHA-256, so it still deduplicates | Claude (agent) |
| 2026-11-27 | Open item | Pull mode against the real test mailbox needs the Gmail and Pub/Sub credentials in the secret store; it is the one acceptance check not yet run | Claude (agent) |
