# SPEC-38 · Decide, don't defer

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built on `dev` (uncommitted) 2026-12-15: `make check` green; `make eval`, the Chrome check, prompt publish and deploy open | Full · Must | `dev` |

## Goal

At the end of a run, the agent weighs every finding and picks the route the findings support. It does not send a case to Needs review because something might be wrong.

- If something is missing that the candidate can fix, the case goes to **Waiting**.
- If a person must decide, it goes to **Needs review**.
- If only Lanyard's own record is incomplete, the coordinator completes it. The candidate is never made to wait for that, and the case is never Ready.

## Why

Production case TB-2026-0013, 2026-12-15, was the dry run's H3 pack (Ruwan, Harbour). It went to Needs review for two reasons, and neither one was a real doubt:

| Reason | What is true | Cause |
| --- | --- | --- |
| E-signature certificate unreadable | The contract is signed by hand, so it has no signing-service certificate | The reader treated the model's "no" with a quote as an unreadable field, and the prompt never said that a hand-signed contract has no certificate |
| Site and pay must match the placement | The contract's site HH-HQ and pay of LKR 690,000 a month were read correctly | The placement had no site, and there was no pay field at all. The agent could not compare, so it asked for review |

Every `request_human_review` the agent made forced a review, even after its own later reading answered the doubt.

## Depends on

- SPEC-11: the reader.
- SPEC-14: the agent and its tools.
- SPEC-15: the gate.
- SPEC-22: prompts, with production prompts served from Langfuse.
- SPEC-31: people and placements.
- SPEC-37: the shape of the reading.

## What it does

1. **Reader: an absent e-signature certificate is `not_found`.** `PRESENCE_FIELDS` in `tools/read_document/.../convert.py` turns a "no" or "none" answer into `not_found`, quote or not. A "yes" still needs its quote. The offer and contract prompt says that a hand-signed contract has no certificate and that this is not a problem.
2. **Withdrawable review requests.** `request_human_review` (version 1.2.0) returns a `review_id` (`review:N`; a repeated request keeps its ID).
   - `propose_route` takes `withdrawn_reviews: [{review_id, why}]`, and the proposal records them (`ProposedRoute.withdrawn_reviews`, with `why` masked).
   - The harness forces only `standing_reviews` (the requests the last accepted proposal didn't withdraw).
   - Suspected injection and multiple identities can never be withdrawn. The same goes for an unknown ID or an ID withdrawn twice; the proposal is refused.
3. **`RECORD_INCOMPLETE`**, a new agent reason code. Lanyard's own placement record lacks a detail that a rule compares against.
   - The gate makes it a Ready blocker: Ready or Client sign-off becomes Needs review.
   - It never turns a Waiting route into a review.
   - `validate_proposal` refuses it on a Ready or Client sign-off proposal.
4. **The final decision in the prompt.** "Before you propose: decide, do not defer" sorts every finding into four groups:
   - satisfied;
   - the candidate can fix it;
   - a person must decide;
   - our record is incomplete.

   It names what is not a reason for review: being unable to prove that nothing is wrong, a field that does not apply, and a doubt already answered. The route then follows in that order. Both variants are changed.
5. **Site and pay on placements.**
   - Migration 0026 adds `pay_amount`, `pay_currency` and `pay_period` to placements. Pay is all or nothing, the amount is above 0, the currency has three letters, and the period comes from `PayPeriod`. The migration also adds `location` and pay to `api_people_placements`.
   - The contracts add `location` and `pay` to `PlacementCreate`, `PlacementUpdate` and `PlacementInfo`.
   - The workflow RPC writes them; the API returns them; the person page shows and edits them.
   - The agent's `PlacementFacts` carries pay.
   - `compare_fields` (1.1.0) takes `location` and `pay`, run by `check_sites` and `check_pay` in `lanyard_checks`. Site matches on a shared site code (`HH-HQ`), or when one name contains the other after case and punctuation are ignored. Pay compares the normalised amount, the currency and the period.
   - When the record lacks a site or pay, the check is inconclusive and its detail says RECORD_INCOMPLETE.

## Acceptance

- A hand-signed contract's reading has `esign_certificate` as `not_found`, not unreadable (`test_read_units.py`).
- A withdrawn review request no longer forces a review. Security and identity requests are never withdrawn. Unknown or repeated withdrawals are refused (`test_agent_withdrawn_reviews.py`).
- RECORD_INCOMPLETE keeps a case from Ready and never turns Waiting into a review (`test_gate_rules.py`).
- Site and pay pass when they match, fail when they differ, and report RECORD_INCOMPLETE when the record has none (`test_checks_rules.py`, `test_agent_tools.py`).
- The database refuses partial pay and an unknown period (checked by hand against the local database, 2026-12-15).
- `make eval`: no fall in correct Ready routes and no rise in wrong-Ready routes. H3 with the placement's site and pay set expects Ready (open).

## Commit plan

1. **Routing:** the reader fix, withdrawable review requests, RECORD_INCOMPLETE, the decision prompt, and the generated contracts and tool manifest.
2. **Record:** site and pay on placements (migration, contracts, workflow, API, web, `compare_fields`, the prompt lines, this spec).

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-12-15 | The owner's proposal: the prompt should weigh every finding critically and decide clearly | Agreed. The prompt gets a final decision, but the real causes (reader, record) are fixed in code too. Review requests become withdrawable rather than ignored, so a doubt the agent raised and then answered no longer forces review | Owner, on Claude's recommendation |
| 2026-12-15 | Should Waiting rank above Needs review in the gate | Not changed here. The safest route still wins; the prompt puts "a person must decide" first only when that is true. Left to the owner | Owner (open) |
| 2026-12-15 | What a record gap does | Needs review (`RECORD_INCOMPLETE`): never Ready, never a candidate chase, and the coordinator completes the record | Claude |
| 2026-12-15 | Which review requests can be withdrawn | All except suspected injection and multiple identities, which only a person can clear | Claude |
| 2026-12-15 | Where pay is stored | Three typed columns on `placements` (not JSON), so the database enforces all-or-nothing pay. Pay is sensitive (PRD F24): shown to staff on the person page, never in Slack or logs | Claude |
| 2026-12-15 | How sites match | A shared site code wins when both sides have one; otherwise one name must contain the other once case and punctuation are ignored. A loose match fails, and a person decides | Claude |
| 2026-12-15 | Clearing a site or pay once set | Not in this spec: PATCH ignores null fields (as it does for `end_date`), so a value can be changed but not cleared | Claude (follow-up) |
| 2026-12-15 | TB-2026-0013 rerun after the release: the agent proposed needs_review for a missing bank confirmation plus two record gaps, and filed the gaps as review requests (H3 email-05 expects Waiting on candidate) | Enforced in code, not only the prompt: `request_human_review` (1.3.0) refuses RECORD_INCOMPLETE, and `validate_proposal` refuses needs_review when every reason is a record gap or something the candidate fixes, at least one is a record gap, no review request stands and a candidate request is drafted. The gate is unchanged (it still only makes a route safer) | Claude |
| 2026-12-15 | Numbering | SPEC-38, migration 0026 | Checked |
