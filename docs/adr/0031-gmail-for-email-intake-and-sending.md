# ADR-0031 · Gmail API with Pub/Sub for email intake and sending

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted (credentials superseded by ADR-0045) | 2026-11-27 | Vishath | — |

## Context and problem

The architecture left the inbound email provider open (§28), asking only for a webhook with attachments and signing (§10 flow 1). The demo must use a real inbox and real emails, and Lumio's spreadsheet already needs a Google Cloud project (ADR-0033).

## Decision drivers

- A real inbox for the recording, on a laptop without a public URL.
- Authenticated webhook calls (§20).
- No duplicated or lost emails (§17).
- Least privilege between the process that reads mail and the one that sends it.

## Considered options

1. A parse-webhook provider that posts the whole email with an HMAC signature.
2. Gmail API with Pub/Sub notifications.

## Decision

Option 2. A Gmail `users.watch` publishes to a Pub/Sub topic. On the VM a push subscription calls `POST /webhooks/email` with a Google-signed OIDC token, which replaces the HMAC check. On a laptop a pull subscription does the same without a public URL. The API then fetches new messages with `users.history.list` and `users.messages.get(format=raw)` from a stored history cursor, and parses the raw MIME as before. The API holds a `gmail.readonly` credential only. The action runner sends approved emails with `users.messages.send` and a `gmail.send`-only credential, threading replies so they match back to the case. Locally, tests use the test adapter and outbound mail goes to Mailpit.

## Consequences

- **Good:** a real inbox in the demo with no tunnel; one Google project for mail and the sheet; read and send rights split between two processes; a missed notification loses nothing because the next fetch starts from the stored cursor.
- **Bad:** the webhook receives a notification, not the email, so the API needs egress to Google; a watch expires after 7 days and is renewed daily; with a free Gmail account and an OAuth consent screen in "Testing", refresh tokens expire after 7 days.

## Confirmation

SPEC-06 R06-9 tests: a forged OIDC token gets 401; a notification delivered twice stores one email; a missed notification is recovered from the cursor.

## Links

- `docs/architecture.md` §10, §17, §20, §28
- SPEC-06 R06-9, SPEC-15 R15-8, SPEC-25 R25-2
