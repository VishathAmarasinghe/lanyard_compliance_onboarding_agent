# ADR-0045 · Connect the mailbox from the app with Google OAuth

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | ADR-0031 (credentials part only) |

## Context and problem

ADR-0031 chose Gmail with Pub/Sub. Its credentials were static: a `gmail.readonly` credential for the API and a `gmail.send` credential for the action runner, both written into the secret store by an engineer, plus `EMAIL_MODE` and a redeploy. An agency admin cannot connect, check or repair the mailbox, and on a free account Google expires the token every 7 days while the consent screen is in "Testing". See `docs/product/prd-mailbox-connection.md`.

## Decision drivers

- An admin connects the mailbox without an engineer or a redeploy.
- Tokens are never stored or logged in plain text.
- The mailbox's health is visible, and a broken token is fixed with one click without losing mail.
- The existing intake (history cursor, dedupe, push and pull) stays as it is.

## Considered options

1. Keep static credentials and write a runbook.
2. OAuth from the app, one consent for reading and sending, one encrypted refresh token in Postgres.
3. OAuth from the app with two consents (read, then send), giving two refresh tokens.

## Decision

Option 2.

- **Flow.** `POST /v1/admin/mailbox/connect` (admin only) creates a single-use `state` and a PKCE verifier in Valkey for 10 minutes, bound to the admin, and returns Google's authorisation URL (`access_type=offline`, `prompt=consent`, `include_granted_scopes=false`; scopes `openid email gmail.readonly gmail.send`). Google redirects the browser to `GET /v1/admin/mailbox/oauth/callback` on the web origin, where the Lax session cookie arrives. The API checks that the session is the one that started the flow, exchanges the code with the verifier, checks the granted scopes, reads the address with `users.getProfile`, stores the connection, starts the watch and redirects to `/admin/email`.
- **Storage.** `mailbox_connections` holds one active row per tenant: address, status (`connected`, `needs_reconnect`, `disconnected`), granted scopes, and the refresh token sealed with AES-256-GCM. The key comes from the secret store (`MAILBOX_TOKEN_KEY`), and the additional data binds the ciphertext to its tenant and row.
- **Use.** The API reads mail with the token (`push` and `pull` modes, unchanged otherwise). The action runner sends with it when `ACTIONS_EMAIL_TRANSPORT` is `gmail`, or `auto` with a connected mailbox that may send. `auto` sends to Mailpit only when no mailbox is connected. A connected mailbox that needs reconnecting stops sending: the action is dead-lettered for a person, never redirected.
- **Failure.** Google's `invalid_grant` from either process marks the connection `needs_reconnect` with a short reason. Reconnecting replaces the token, and the history cursor picks up everything that arrived meanwhile.
- **Vendor setup.** The OAuth client, the Pub/Sub topic and subscription, and the push service account belong to the deployment, configured once in the settings (`deploy/README.md`). Customers only click Connect.
- **Test adapter.** The signed webhook stays available beside a connected mailbox whenever `WEBHOOK_HMAC_SECRET` is set, so the smoke test and evaluation keep working.

## Consequences

- **Good:** no engineer and no redeploy to connect or repair the mailbox; status on screen; tokens encrypted with a key outside the database and the backups; the intake code path is unchanged after the credential.
- **Bad:** one token can both read and send, which gives up ADR-0031's split between two Google credentials. The split now rests on code and grants: the API has no send path, the action runner has no read path, and each process loads only what it uses. Google's documentation does not promise that two consents (option 3) would yield two separately scoped refresh tokens, so option 3 would add a second consent screen for an unproven gain.
- **Bad:** the restricted Gmail scopes need Google's verification before the app may serve more than 100 users; until then tokens in "Testing" expire after 7 days. Reconnecting covers this for the demo.
- **Bad:** the static `GMAIL_READ_CREDENTIALS` and `GMAIL_SEND_CREDENTIALS` and Workspace domain-wide delegation are removed. Workspace mailboxes connect with OAuth like any other.

## Confirmation

SPEC-28 tests: a reused or foreign `state` changes nothing; a missing `gmail.readonly` refuses the connection; no refresh token appears in a response, a log line or a database column in plain text; `invalid_grant` marks the connection `needs_reconnect`; `auto` never falls back to Mailpit for a mailbox that needs reconnecting.

## Links

- `docs/product/prd-mailbox-connection.md`
- ADR-0031, ADR-0039 (admin writes)
- SPEC-06 R06-9, SPEC-15 R15-8, SPEC-28
