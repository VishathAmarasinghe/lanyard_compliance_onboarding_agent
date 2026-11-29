# SPEC-28 · Connect the mailbox from the app

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built; real-Google check passed; `make check` and production SOPS open | Full · Should | `spec/28-mailbox-connection` |

## Goal

An admin connects, checks, reconnects and disconnects the agency's Gmail mailbox from **Settings → Email**, and Lanyard reads and sends mail through it with no engineer and no redeploy.

## Depends on

SPEC-06 (Gmail intake), SPEC-15 (action runner email), SPEC-20 (admin screens), SPEC-25 (deployment).

## Paths

`packages/contracts/` (mailbox shapes), `packages/db/src/lanyard_db/migrations/` (migration 0013), `apps/api/src/mailbox/`, `apps/api/src/intake/` (the Gmail adapter reads the connected mailbox), `apps/api/src/{app,server,config}.ts`, `apps/api/src/db/schema.generated.ts`, `services/workflow/src/lanyard_workflow/actions/` (sending from the connected mailbox), `apps/web/src/` (the Email page), `deploy/` (settings and runbook), `.env.example`, docs.

## Context to read

- `docs/product/prd-mailbox-connection.md` (the requirements, R1 to R14)
- `docs/adr/0045-mailbox-connection-from-the-app.md`, `docs/adr/0031-gmail-for-email-intake-and-sending.md`, `docs/adr/0039-api-admin-writes.md`
- `docs/architecture.md` §10 (flow 1), §18 (API), §20 (security)
- SPEC-06 R06-9, SPEC-15 R15-8, SPEC-20

## Builds

- **Contracts:** `MailboxConnectionView` (status, address, can read, can send, who and when, last check, last error, watch expiry, intake mode, whether Google sign-in is set up) and `MailboxConnectResponse` (the authorisation URL).
- **Migration 0013:** `mailbox_connections` (one active row per tenant, row-level security, the sealed token), with grants: the API reads and writes it, and the workflow role reads it and updates only its status columns.
- **API `apps/api/src/mailbox/`:**
  - `crypto.ts`: AES-256-GCM seal and open (`v1.<base64url>`), with the tenant and row bound as additional data.
  - `google.ts`: the authorisation URL (PKCE), the code exchange, token revocation, `users.getProfile` and `users.stop`, behind a small interface so tests use a fake.
  - `repository.ts` and `service.ts`: connect, check, disconnect, mark needs reconnect, and the current reader for the Gmail sync.
  - `routes.ts`: `GET /admin/mailbox`, `POST /admin/mailbox/connect`, `GET /admin/mailbox/oauth/callback`, `POST /admin/mailbox/check`, `DELETE /admin/mailbox`, admin only, each change audited.
- **Intake:** the Gmail sync and runtime read the connected mailbox on each run instead of a static credential; `invalid_grant` marks the connection `needs_reconnect`. The webhook accepts a Pub/Sub push (OIDC) and, when `WEBHOOK_HMAC_SECRET` is set, the signed test adapter, in any mode.
- **Action runner:** `ACTIONS_EMAIL_TRANSPORT` gains `auto`. The Gmail transport loads the connected mailbox (address and token) from Postgres, sends from that address, and marks the connection `needs_reconnect` on `invalid_grant`.
- **Web:** `/admin/email`, the Email page in the admin section, with Connect, Check, Reconnect and Disconnect (a confirmation dialog, not a browser dialog).
- **Deploy:** the new settings in `.env.example`, `deploy/compose/app.yml` and the production env generator; a runbook section for the one-time Google Cloud setup.

## Acceptance

- [x] `POST /admin/mailbox/connect` as a coordinator gets 403; as an admin it returns a Google URL carrying `state`, `code_challenge` (S256), `access_type=offline` and `prompt=consent`.
- [x] A callback with an unknown, reused or another admin's `state` changes nothing and redirects with an error.
- [x] A callback whose grant lacks `gmail.readonly` stores nothing; one lacking `gmail.send` stores a connection that cannot send.
- [x] After a successful callback, `GET /admin/mailbox` shows the address, and no response, log line or database column holds the refresh token in plain text.
- [x] The sealed token opens only with the same key, tenant and row; a changed byte fails.
- [x] A Gmail sync whose token refresh fails with `invalid_grant` marks the connection `needs_reconnect` with a reason.
- [x] Disconnect stops the watch, revokes the token, clears the ciphertext and writes an audit entry; a revoke failure still disconnects.
- [x] With `EMAIL_MODE=push`, a signed test-adapter request is still accepted when `WEBHOOK_HMAC_SECRET` is set.
- [x] Action runner: `auto` with no connection sends by SMTP; with a sendable connection, by Gmail from the connected address; with `needs_reconnect`, dead-letters (`AdapterConfigError`) and opens no connection.
- [x] The Email page shows each status and its buttons (web unit tests for the view logic).
- [ ] `make check` passes and `make gen-check` shows no drift. SPEC-28's own files pass every step, and `make gen-check` shows no drift. On 2026-11-29 the shared tree still failed on the parallel UI session's work: ESLint `react-hooks/set-state-in-effect` in `app-topbar.tsx` and `use-mobile.ts`, and missing contract fixtures for `ClientCreate` and three `Knowledge*` models.
- [x] Against a real Google account: Connect, then an email sent to the mailbox becomes a case. Checked on 2026-11-29 on the laptop (`EMAIL_MODE=pull`, Google Cloud project `lanyard-mailbox-test`, External consent screen in Testing): Connect showed "Connected", reads and sends allowed, a watch until 6 Dec; the row holds a `v1.` sealed token and `mailbox.connected` is audited; an email with a synthetic PDF became case TB-2026-0540 (scan passed, triage: no placement match) within 10 seconds; Check connection updated the last check. Not exercised against Google: Disconnect, Reconnect, and a reply sent through the connected mailbox.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `docs(specs): add the mailbox connection PRD, ADR-0045 and SPEC-28` | PRD, ADR, spec, indexes |
| 2 | `feat(contracts): add mailbox connection shapes` | Contracts and generated files |
| 3 | `feat(db): add mailbox connections with a sealed token` | Migration 0013, its tests, the API's generated schema |
| 4 | `feat(api): connect a Gmail mailbox with OAuth from the admin screen` | `apps/api/src/mailbox/`, config, app wiring, tests |
| 5 | `refactor(api): read mail from the connected mailbox` | Gmail sync, runtime, server, webhook, tests |
| 6 | `feat(actions): send email from the connected mailbox` | Action runner email adapter, settings, tests |
| 7 | `feat(web): add the email settings screen` | The Email page, API client, navigation, tests |
| 8 | `build(deploy): wire mailbox connection settings and runbook` | `.env.example`, compose, env generator, `deploy/README.md` |

## Agent notes

- Read Google's OAuth web-server guide before writing the flow. `google-auth-library` 11 provides `OAuth2Client.generateAuthUrl`, `generateCodeVerifierAsync`, `getToken({ code, codeVerifier })` and `revokeToken`; check the installed typings, not memory.
- The callback is a top-level GET from Google, so the Lax session cookie arrives; the CSRF header does not, which is why the callback is a GET that only consumes a server-held `state`.
- Two API replicas run in production: connection changes must be read from Postgres on use, not held in memory past a short cache keyed by the row's `updated_at`.
- Never log the token, the code, the verifier or Google's raw token response.

## Review additions

_None yet._

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-29 | Who connects the mailbox? | An admin, from Settings → Email, with Google OAuth (PRD, ADR-0045) | You |
| 2026-11-29 | One consent or two (read, send)? | One consent and one refresh token: Google's docs do not promise separately scoped tokens from two consents (ADR-0045) | Claude (agent) |
| 2026-11-29 | Static credentials kept as a fallback? | No: `GMAIL_READ_CREDENTIALS` and `GMAIL_SEND_CREDENTIALS` are removed, so there is one way to connect | Claude (agent) |
| 2026-11-29 | What does `auto` sending do with no mailbox? | Mailpit (SMTP), as before; with a mailbox that needs reconnecting it dead-letters, never falls back | Claude (agent) |
| 2026-11-29 | Test adapter beside push? | Yes, whenever `WEBHOOK_HMAC_SECRET` is set, so the smoke test and `make eval` keep working on the VM | Claude (agent) |
| 2026-11-29 | How does Google's redirect reach the API? | A GET callback on the web origin (`https://<domain>/v1/admin/mailbox/oauth/callback`; Caddy sends `/v1` to the API), authorised by the single-use state and the Lax session cookie. It always answers with a 303 redirect, and sends a signed-out browser to `/login?next=/admin/email` | Claude (agent) |
| 2026-11-29 | Revoke the old token on reconnect? | No: for the same Google account, revoking the old grant revokes the new one too. Only Disconnect revokes, best effort | Claude (agent) |
| 2026-11-29 | Which scopes does each process refresh for? | The action runner refreshes for `gmail.send` only (`Credentials(scopes=[gmail.send])`); the API refreshes with the full grant | Claude (agent) |
| 2026-11-29 | Can a check repair the connection? | Yes: `POST /admin/mailbox/check` with a working token restores `needs_reconnect` to `connected`, audited as `mailbox.restored` | Claude (agent) |
| 2026-11-29 | How does the webhook tell the test adapter from push? | A request with `x-lanyard-signature` is the test adapter; any other request in push mode is a Pub/Sub push | Claude (agent) |
| 2026-11-29 | How do the TypeScript and Python seals stay compatible? | A shared vector (key `0x07`×32, row `0197c0de-0000-7000-8000-000000000001`, token `rt-SPECIMEN-SYNTHETIC`) is tested in both `crypto.test.ts` and `test_actions_mailbox.py` | Claude (agent) |
| 2026-11-29 | What stops production from sealing with `.env.example`'s public key? | The VM reads `.env.example` before the SOPS file, so an older settings file would inherit the dummy key. With `LANYARD_ENVIRONMENT=production` and an OAuth client set, the API refuses to start with it; `new-production-env.py` generates a real one | Claude (agent) |
| 2026-11-29 | Where does the Pub/Sub subscriber key come from in pull mode? | `LANYARD_SECRET_GMAIL_PUBSUB`, now passed to the API container (it never was before, so pull mode could not run in Docker) | Claude (agent) |
| 2026-11-29 | How does the VM receive Gmail notifications first? | `EMAIL_MODE=pull` on the laptop test's subscription (`lanyard-gmail-sub`, service account `lanyard-pull`), with no push subscription yet; the laptop moved to `EMAIL_MODE=test` and `ACTIONS_EMAIL_TRANSPORT=smtp` so the two never split one subscription or both send. `ACTIONS_EMAIL_TRANSPORT=auto` on the VM. Push (the runbook's mode) waits for a subscription created in Google Cloud | You |
| 2026-11-29 | The API calls Google directly, not through the egress proxy (R25-2) | Accepted for now: the API sits on `edge`, which has a route out, and it carries no proxy settings, so its OAuth, Gmail and Pub/Sub calls skip Squid's allow-list (checked from the VM's API container: all three hosts answer). The action runner already goes through the proxy. Follow-up: send the API's Google calls through the proxy, and take the API off any network with a direct route | You |
