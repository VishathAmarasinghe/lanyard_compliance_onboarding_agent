# SPEC-17 · Case, review and approval screens

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 3 · People and flows | Not started | Simple (plain screen, full behaviour) · Must (scope R10) | `spec/17-review-screens` |

## Goal

A coordinator can see why a case is where it is and decide each reason with the evidence in view.

## Depends on

SPEC-08, SPEC-16.

## Paths

`apps/web/app/cases/`, `apps/web/app/approvals/`.

Added in review: `apps/api/src/cases/` (signed document URL endpoint, R17-1).

## Context to read

- `docs/architecture.md` §15 (Human-in-the-loop: review screen built against rubber-stamping, ASI09)
- `docs/architecture.md` §18 (Frontend and API: screens, document viewer, signed URLs)
- `docs/product/prd.md` — Functional requirements H (Review), Dilini's goal in one sentence
- `docs/product/build-scope.md` — R10, definition of done ("Every case shows its history, trace, rule versions and cost")

## Builds

- `/cases/[id]`: timeline from case events, documents, extracted fields with confidence badges, the requirement checklist, reasons with links to the cited policy text, a trace link.
- A pdf.js viewer that draws evidence boxes from each field's `bbox`.
- `/cases/[id]/review`: one decision card per reason; reject needs a reason code; a panel saying what the agent could not verify; a degraded banner; no approve-all.
- `/approvals`: email preview, edit in a sheet, approve or reject.

## Acceptance

- [ ] The submit button stays disabled until every reason has a decision.
- [ ] Clicking a field highlights its evidence box on the page.
- [ ] The Playwright flow approves Northbank's reasons one by one and edits an email.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(web): add case page with timeline and documents` | Case page |
| 2 | `feat(web): show evidence boxes on documents` | Viewer |
| 3 | `feat(web): add review screen with one decision per reason` | Review page |
| 4 | `feat(web): add approvals queue with email editing` | Approvals page |
| 5 | `test(web): add Playwright flow for review and approval` | Tests |

## Agent notes

The review screen is a security control (architecture section 15, ASI09); do not add shortcuts that approve several reasons at once.

## Review additions

**R17-1 · Signed document URLs** (Arch §18). `GET /cases/{id}/documents/{docId}/url` returns a short-lived signed URL to the clean copy (minutes), for users who can see the case. The viewer loads documents only through it. Lands in commit 1, as an API change staged with the case page.

- [ ] A coordinator not assigned to the client gets 404; a URL older than its expiry is refused by storage.

**R17-2 · What the case page must show** (REVIEW G24, scope DoD, P4). Besides the source list: route and priority with time left to start; every version used (model snapshots, prompt versions, index, rule set, settings); cost and tokens per run and in total; a "download case record" button for the `CaseRecord` JSON; failed files with their reasons; security and degraded banners; `bbox`-less fields open the page without a box. Lands in commits 1 and 2.

- [ ] Kasun's Ready case shows its rule set version, prompt versions and cost.

**R17-3 · Coordinator actions on the review screen** (REVIEW G21, G22, PRD H29, Act 2).

- A right-to-work check form on UK cases (method, date, result, reference), required before a Northbank case can move on.
- Inline correction of any extracted field, with a required reason, showing old and new values.
- A triage panel to pick the placement for an unmatched email, and a document-type picker for `unknown` documents.

Lands in commit 3.

- [ ] The Playwright flow records Priya's right-to-work check and corrects one field.

**R17-4 · Batch approval on `/approvals`** (REVIEW G23, C03, Act 3). Filter by client and template; select many drafted candidate requests; each selected item shows its preview in a list before the batch button enables; sign-off requests and client-system writes cannot be selected. This is an action queue; the review screen still has no approve-all. Lands in commit 4.

- [ ] The Playwright flow batch-approves the Orbit roster requests after previewing them.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
