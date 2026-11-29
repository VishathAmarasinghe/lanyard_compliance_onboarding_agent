# ADR-0047 · Sender authentication decides who may match by address, and each person's documents go to their own case

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | Architecture §10 flow 1 (matching step 4), PRD A3 (flag only) |

## Context and problem

Matching step 4 trusts the `From` address alone. SPF and DKIM are parsed and stored (SPEC-06 R06-7), but anyone can write a candidate's address in `From`, and the documents then land on that candidate's case. A roster from a client contact's address becomes a batch of cases on the same trust, and a forward from a coordinator lets the forwarded sender decide the case.

An email with several people's documents (a candidate sends their own NIC and a friend's passport) is only flagged with `MULTIPLE_IDENTITIES`; a person has to sort it out. The PRD (A3) asks for one case per person, and the owner chose to build it (SPEC-30).

## Decision drivers

- A forged `From` must never put documents on someone else's case.
- Replies in a case's thread and emails with a case reference must keep working, whatever SPF says (forwarders and mailing lists break SPF).
- Code, not the model, decides where documents go; the agent only reports identities.
- Never guess between people: a name alone never moves a document to a placement.
- Exactly-once: a move is one transaction, and no document is ever on two cases.

## Considered options

1. **DMARC-style alignment computed at intake**: the API records the `From` organisational domain when DKIM passes with an aligned signing domain or SPF passes with an aligned envelope domain (relaxed alignment, public-suffix list), as `inbound_emails.auth_domain`. Matching by sender, roster import and forward trust need it.
2. Trust the provider's `dmarc=` result only.
3. Keep trusting `From`, and only show the SPF/DKIM results on the case page.

For several people:

A. **Split after reading**: group the case's documents by person (identity hash, then name and date of birth, then name with `compare_names` and no conflicting date of birth), keep the group that matches the placement, move each other group to its own placement's case (identity hash, then exact name and a date of birth already read for that candidate), or to a new triage case.
B. Split at intake, before reading (impossible: nothing is known about the person yet).
C. Keep the flag and let a person split by hand.

## Decision

Options 1 and A.

- The API parses every `spf=` and `dkim=` result in the topmost `Authentication-Results` header with its domain (`smtp.mailfrom`, `header.d` or Gmail's `header.i`), and `tldts` gives organisational domains. The test adapter marks emails authenticated unless a test says otherwise. `INTAKE_REQUIRE_SENDER_AUTH=false` turns the check off for local demos only.
- An email that is not authenticated is still accepted and scanned. It cannot match by sender (it goes to triage with "Sender could not be verified (SPF/DKIM)"), cannot be imported as a roster, and its forwarder is not trusted. Thread headers and case references still match, because they carry Lanyard's own identifiers.
- The split runs in the Checking pass's own transaction, after the reader stored its extractions (`agent/split.py`). Documents and extractions change `case_id`; storage keys and files stay where they are. The source case records "Documents for N other people were moved to …"; each target records `documents_moved_in` with a move ID that counts as new work for its next pass, and is queued on its lane through the outbox. The source pass's proposal drops the moved documents' evidence and citations, and the `MULTIPLE_IDENTITIES` reason the split resolved. A single document naming two people is not split.

## Consequences

- Good: forged senders reach triage, never a candidate's case; rosters need an authenticated contact.
- Good: one email, one case per person, with the history on both cases; the agent never writes.
- Bad: mail from a domain with broken SPF and no DKIM now needs a person to choose the placement.
- Bad: when no group matches the case's placement, nothing moves and the flag stays (a person decides).
- The case page and the Live card show "Sender verified" or "Sender not verified".
