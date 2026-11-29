# PRD · Connect a mailbox from the app

| Status | Date | Owner | Spec | Decision |
| --- | --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | SPEC-28 | ADR-0045 |

## Problem

Lanyard reads candidates' emails from one compliance mailbox and sends its replies from the same mailbox (ADR-0031). Today, connecting that mailbox is engineering work: someone creates Google credentials by hand, writes them into the production secrets, changes `EMAIL_MODE` and redeploys. An agency admin cannot do it, cannot see whether the mailbox is working, and cannot fix it when Google expires the token. Until an engineer does it, the live system reads no real email and every email it sends goes to Mailpit.

## Goal

An agency admin connects the agency's Gmail mailbox from **Settings → Email** in a few clicks, sees at any time whether the mailbox is working, and can reconnect or disconnect it without an engineer or a redeploy.

## Users

| Who | Does |
| --- | --- |
| **Agency admin** (role `admin`) | Connects, checks, reconnects and disconnects the mailbox |
| Compliance lead, coordinators | Nothing new. They see the cases that come from the mailbox, as today |
| Candidates and client HR | Nothing. They email the compliance address and get replies from it |
| **Operator** (whoever runs Lanyard) | Sets up Lanyard's own Google Cloud project once per deployment (OAuth client, Pub/Sub topic and subscription). Customers never see this |

## User stories

1. As an admin, I open **Settings → Email** and see the mailbox status: not connected, connected (with the address), or needs reconnecting (with the reason).
2. As an admin, I click **Connect Gmail**, sign in with Google, approve, and come back to the page showing "Connected: compliance@agency.com".
3. As an admin, if I unticked "send email" on Google's consent screen, the page tells me Lanyard can read but not send, and offers to reconnect.
4. As an admin, when Google stops accepting the stored sign-in (token revoked or expired), I see a banner saying the mailbox needs reconnecting. One click on **Reconnect** fixes it, and no email is lost because reading resumes from the stored history cursor.
5. As an admin, I click **Check connection** and Lanyard confirms that it can reach the mailbox now.
6. As an admin, I click **Disconnect**, confirm, and Lanyard stops watching the mailbox, revokes its access at Google and deletes the stored sign-in. Cases already opened stay as they are.
7. As an admin, every connect, reconnect and disconnect appears in the audit log with who did it.

## Requirements

### Connecting

- R1. Only `admin` users see the page and can call its endpoints.
- R2. **Connect Gmail** starts Google's OAuth authorisation code flow with PKCE and a single-use `state`. It requests offline access and always shows the consent screen, so Google returns a refresh token every time.
- R3. Scopes requested: `openid`, `email`, `gmail.readonly` (to read mail) and `gmail.send` (to send replies). No broader Gmail scope.
- R4. On return, Lanyard checks the scopes Google actually granted. Without `gmail.readonly` the connection is refused with a plain message. Without `gmail.send` it is saved as "can read, cannot send".
- R5. Lanyard asks Gmail for the mailbox address (`users.getProfile`) and starts the watch at once, so new mail flows within seconds.
- R6. One mailbox per agency. Connecting again replaces the earlier connection. Connecting a different address switches mail intake to the new address.

### Keeping it safe

- R7. The refresh token is encrypted (AES-256-GCM) with a key from the secret store before it is written. It is never logged, never returned by any endpoint and never shown on screen.
- R8. The `state` is bound to the admin who started the flow, expires after 10 minutes and works once. A callback with a missing, reused or foreign `state` changes nothing.
- R9. Email bodies and Google's error text are data. Error text is stored short and shown as text, never as HTML.

### Running

- R10. Inbound mail is read from the connected mailbox in `push` mode (the VM) and `pull` mode (a laptop). With no mailbox connected, intake waits quietly and the page says so.
- R11. Outbound email goes through the connected mailbox when sending is allowed. If no mailbox has ever been connected, a deployment can keep sending to Mailpit. If a connected mailbox needs reconnecting, sends stop and are dead-lettered for a person, never silently sent elsewhere.
- R12. When Google refuses the stored token (`invalid_grant`), the connection moves to **needs reconnecting** with the reason, from either the reader or the sender.
- R13. The test adapter (signed webhook) keeps working beside a connected mailbox, so the smoke test and `make eval` run unchanged.

### Disconnecting

- R14. Disconnect stops the Gmail watch, revokes the token at Google (best effort: a failure is recorded, and the local token is deleted anyway) and deletes the stored ciphertext. The row stays for the audit trail.

## The page

```
Settings → Email
┌──────────────────────────────────────────────────────────────┐
│ Compliance mailbox                         ● Connected        │
│ compliance@talentbridge.example                               │
│ Reads mail ✓   Sends replies ✓                                │
│ Connected 29 Nov 2026 by Asha Perera · watch renews daily     │
│ Last checked 2 minutes ago                                    │
│                                                               │
│ [Check connection]  [Reconnect]  [Disconnect]                 │
└──────────────────────────────────────────────────────────────┘
How email reaches Lanyard: push (Gmail notifies Lanyard)
```

Not connected: a short explanation and **Connect Gmail**. Needs reconnecting: a red banner with the reason and **Reconnect**. Sign-in with Google not set up on this server: the page says so and names the settings the operator must add.

## Out of scope

- Microsoft 365 or IMAP mailboxes (the adapter interface leaves room for them).
- More than one mailbox per agency, or one per client.
- Google's verification of the restricted Gmail scopes. Until Lanyard's OAuth app is verified, Google allows at most 100 test users, and with the consent screen in "Testing" refresh tokens expire after 7 days. The page's reconnect flow covers that, and the runbook says how to publish the app.
- Domain-wide delegation for Google Workspace. Workspace users connect through the same OAuth flow.
- A "send test email" button. Every outbound email goes through the outbox and the policy gate (rule 8), so the page checks reading only.

## Success measures

- An admin connects a mailbox in under two minutes with no engineer involved.
- A revoked token shows on the page within one sync attempt, and reconnecting loses no email.
- No refresh token appears in any log, API response or database column in plain text (tested).

## Risks

| Risk | Mitigation |
| --- | --- |
| One token can read and send, unlike ADR-0031's two credentials | ADR-0045: the API never sends and the action runner never reads mail; database grants and code paths keep them apart; the key lives in the secret store |
| Google expires tokens after 7 days in "Testing" | Needs-reconnect status, banner and one-click reconnect; the runbook explains publishing the app |
| A stolen database backup | The token is encrypted with a key that is not in the database or the backups |
| Login CSRF: an attacker links their own mailbox | `state` bound to the admin's session, single use, 10 minutes; PKCE |
