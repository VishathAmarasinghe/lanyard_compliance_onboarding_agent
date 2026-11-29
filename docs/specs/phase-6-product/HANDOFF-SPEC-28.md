# Handoff · SPEC-28 · Connect the mailbox from the app

Written 2026-11-29 when the session ended mid-build. Read this first, then `SPEC-28-mailbox-connection.md`, `docs/product/prd-mailbox-connection.md` and `docs/adr/0045-mailbox-connection-from-the-app.md`. Delete this file when SPEC-28 is done.

## What the user asked

Real email was switched off: production runs `EMAIL_MODE=test` and `ACTIONS_EMAIL_TRANSPORT=smtp` with placeholder Gmail values, and connecting Gmail took an engineer and a redeploy. The user asked for an admin **Settings → Email** page with a "Connect Gmail" button (Google OAuth), a PRD for it, and a full implementation. The repo rules still apply: never `git add`, `git commit` or `git push`. The user stages and commits.

## Design in one paragraph (ADR-0045)

1. An admin clicks Connect. `POST /v1/admin/mailbox/connect` stores a single-use `state` and a PKCE verifier in Valkey for 10 minutes, bound to the admin's tenant, user and session, and returns Google's URL (`access_type=offline`, `prompt=consent`, scopes `openid email gmail.readonly gmail.send`).
2. Google redirects to `GET /v1/admin/mailbox/oauth/callback` on the web origin. The callback checks the state, exchanges the code, checks the granted scopes (no `gmail.readonly` means refused; no `gmail.send` means connected but cannot send) and reads the address with `users.getProfile`.
3. It stores a `mailbox_connections` row with the refresh token sealed by AES-256-GCM (`v1.<base64url(iv‖ct‖tag)>`, additional data `lanyard.mailbox.v1|<tenant>|<connection id>`, key in `MAILBOX_TOKEN_KEY`), starts `users.watch`, and redirects to `/admin/email?mailbox=<outcome>`.
4. The API's Gmail sync reads the connected mailbox on every run. The action runner sends from it.
5. `invalid_grant` marks the row `needs_reconnect`. Reconnecting resumes from the history cursor, so no email is lost.
6. The signed test-adapter webhook keeps working beside push when `WEBHOOK_HMAC_SECRET` is set, so the smoke test and `make eval` don't change.

## Done (all uncommitted)

| Commit point | Files | Verified |
| --- | --- | --- |
| 1 docs | `docs/product/prd-mailbox-connection.md`, `docs/adr/0045-…md`, ADR-0031 status line, `docs/adr/README.md` row 045, `docs/specs/phase-6-product/SPEC-28-mailbox-connection.md`, `docs/specs/README.md` (SPEC-28 row, "29 specs") | — |
| 2 contracts | `packages/contracts/src/lanyard_contracts/api.py` (`MailboxStatus`, `EmailIntakeMode`, `MailboxConnectionView`, `MailboxConnectResponse` and their `__all__` entries), `make gen` outputs (schema JSON, ts-common `types.ts`, `zod.ts`) | `make gen` ran |
| 3 db | `packages/db/src/lanyard_db/migrations/versions/v0013_mailbox_connections.py` (down_revision `0012`), `packages/db/tests/test_db_mailbox.py`, `packages/db/tests/test_db_schema.py` (added to `EXPECTED_TABLES`), `apps/api/scripts/db-codegen.mjs` (+`mailbox_connections`), `apps/api/src/db/schema.generated.ts` (regenerated) | 11 DB integration tests pass; local DB migrated to 0013 |
| 4–5 api | New: `apps/api/src/mailbox/{crypto,google,service,routes}.ts`, `crypto.test.ts`, `google.test.ts`, `apps/api/src/mailbox.int.test.ts`. Changed: `config.ts` (new `GOOGLE_OAUTH_*`, `MAILBOX_TOKEN_KEY`, `MAILBOX_OAUTH_STATE_TTL_SECONDS`; removed `GMAIL_READ_CREDENTIALS`; push/pull now need the OAuth client), `app.ts` (builds `MailboxService` and `GmailSync`, registers `mailboxRoutes`), `server.ts` (`mailboxGoogle()` resolves the secrets), `intake/adapters/gmail/{client,sync,runtime,credentials}.ts`, `sync.test.ts`, `intake/routes.ts` (HMAC beside push), `intake/webhook-push.test.ts`, `testing/fixtures.ts` (cleanup table, `mailbox` in `startApp` extras) | `tsc` clean; unit tests: intake 42, mailbox 12; `mailbox.int.test.ts` 9 pass against the local stack |
| 6 actions | New: `services/workflow/src/lanyard_workflow/actions/mailbox.py`, `services/workflow/tests/test_actions_mailbox.py`. Changed: `actions/adapters/email.py` (per-send sender resolution, `MailboxRefused`, `email_adapter()`; the static `gmail_credentials` path is gone), `actions/settings.py` (`auto` transport, `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `MAILBOX_TOKEN_KEY`), `actions/__main__.py`, `services/workflow/pyproject.toml` (+cryptography), `uv.lock` | 31 unit and DB tests pass; `test_actions_integration.py` 5 pass; ruff clean |
| 7 web | New: `apps/web/src/app/(app)/admin/email/{page,email-view}.tsx`, `apps/web/src/lib/mailbox.ts`, `mailbox.test.ts`. Changed: `lib/api/client.ts` (4 mailbox methods at the end, 2 schema imports), `lib/access.ts` (nav "Email" `/admin/email`, admin only), `lib/access.test.ts` ("Email" after "MCP connections"), `components/shell/nav-icons.tsx` (Mail icon) | tsc, vitest and eslint clean for these files; Docker api and web rebuilt on 2026-11-29, `/admin/email` checked as the admin (not-connected state, "not set up" banner), coordinator 403, connect 409 without OAuth |
| 8 deploy | `.env.example` (mailbox block; `GMAIL_READ/SEND_CREDENTIALS` removed; `auto` documented), `deploy/compose/app.yml` (api and action-runner settings; `LANYARD_SECRET_GMAIL_PUBSUB` for pull mode), `deploy/scripts/new-production-env.py` (token key, redirect URI), `deploy/README.md` ("Connect a mailbox"), `apps/api/src/server.ts` (refuses the dummy key in production) | compose config valid; generator run checked |
| also | `packages/contracts/tests/fixtures/Mailbox{ConnectionView,ConnectResponse}/*.json` (commit 2); notes on SPEC-06 R06-9 and SPEC-15 R15-8; SPEC-28 acceptance, decisions and status (commit 1 or a docs commit) | contracts tests: only the UI session's 4 models still lack fixtures |

## Still to do

1. ~~**Real check**~~ Done 2026-11-29 on the laptop (Google Cloud project `lanyard-mailbox-test`; the OAuth client also lists the production redirect `https://lanyard.vishathamarasinghe.com/v1/admin/mailbox/oauth/callback` and origin). Email became case TB-2026-0540. Still untested against Google: Disconnect, Reconnect, a reply sent from the mailbox, and push mode on the VM (needs a push subscription to `https://api.lanyard.vishathamarasinghe.com/v1/webhooks/email` and a `lanyard-push` service account).
2. **Production SOPS file:** it still has `GMAIL_READ_CREDENTIALS` and `GMAIL_SEND_CREDENTIALS` (harmless, unused) and lacks `LANYARD_SECRET_MAILBOX_TOKEN_KEY`, the OAuth client and the redirect URI. Add them with `sops edit` when the Google Cloud setup is done.
3. **`make check` on the whole tree** still fails on the UI session's work: ESLint `react-hooks/set-state-in-effect` in `app-topbar.tsx` and `use-mobile.ts`, and missing contract fixtures for `ClientCreate`, `KnowledgeChunkView`, `KnowledgeDocumentContent` and `KnowledgeDocumentFile`. That session owns these fixes.

## Decisions taken during the build (also write them into SPEC-28's log)

- The callback is a GET, authorised by the single-use state and the Lax session cookie. It always answers with a 303 redirect, and sends a signed-out browser to `/login?next=/admin/email`.
- Reconnecting never revokes the old token at Google: for the same account, that would revoke the new grant too. Only Disconnect revokes, best effort.
- The action runner refreshes access tokens for the `gmail.send` scope only (`Credentials(scopes=[gmail.send])`). The API refreshes with the full grant.
- `POST /admin/mailbox/check` with a working token restores `needs_reconnect` to `connected`.
- The webhook treats a request with `x-lanyard-signature` as the test adapter, and any other request in push mode as a Pub/Sub push.
- A shared seal vector (key `0x07`×32, row `0197c0de-0000-7000-8000-000000000001`, token `rt-SPECIMEN-SYNTHETIC`) is tested in both `crypto.test.ts` and `test_actions_mailbox.py`, so the two languages stay compatible.

## Watch out

- **A parallel session (`lanyard-compliance-agent-b6`, UI and admin work) edits the same repo.** Its uncommitted work includes migration `v0012_client_lifecycle.py`, `admin/clients.ts`, `admin/knowledge.ts`, `admin/routes.ts` (signer), the web shell, and ingestion `search_rpc.py` and `demo.py`. Don't revert it. Migration 0013 depends on its 0012, so 0012 must be committed first or together. Re-read shared files before editing them: `app.ts`, `api/client.ts`, `access.ts`, `nav-icons.tsx`, `test_db_security.py`.
- Stage only SPEC-28 files. `git diff` on the shared files will show both sessions' changes, so use `git add -p` there.
- Never log a token, an authorisation code, a verifier or a state (rule 12).
