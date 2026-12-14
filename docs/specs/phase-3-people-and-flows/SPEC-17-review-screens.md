# SPEC-17 · Case, review and approval screens

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 3 · People and flows | In progress | Simple (plain screen, full behaviour) · Must (scope R10) |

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

- [x] The submit button stays disabled until every reason has a decision.
- [x] Clicking a field highlights its evidence box on the page.
- [x] The Playwright flow approves Northbank's reasons one by one and edits an email.

## Agent notes

The review screen is a security control (architecture section 15, ASI09); do not add shortcuts that approve several reasons at once.

## Review additions

**R17-1 · Signed document URLs** (Arch §18). `GET /cases/{id}/documents/{docId}/url` returns a short-lived signed URL to the clean copy (minutes), for users who can see the case. The viewer loads documents only through it.

- [x] A coordinator not assigned to the client gets 404; a URL older than its expiry is refused by storage.

**R17-2 · What the case page must show** (REVIEW G24, scope DoD, P4). Besides the source list: route and priority with time left to start; every version used (model snapshots, prompt versions, index, rule set, settings); cost and tokens per run and in total; a "download case record" button for the `CaseRecord` JSON; failed files with their reasons; security and degraded banners; `bbox`-less fields open the page without a box.

- [ ] Kasun's Ready case shows its rule set version, prompt versions and cost.

**R17-3 · Coordinator actions on the review screen** (REVIEW G21, G22, PRD H29, Act 2).

- A right-to-work check form on UK cases (method, date, result, reference), required before a Northbank case can move on.
- Inline correction of any extracted field, with a required reason, showing old and new values.
- A triage panel to pick the placement for an unmatched email, and a document-type picker for `unknown` documents.

- [x] The Playwright flow records Priya's right-to-work check and corrects one field.

**R17-4 · Batch approval on `/approvals`** (REVIEW G23, C03, Act 3). Filter by client and template; select many drafted candidate requests; each selected item shows its preview in a list before the batch button enables; sign-off requests and client-system writes cannot be selected. This is an action queue; the review screen still has no approve-all.

- [x] The Playwright flow batch-approves the Orbit roster requests after previewing them.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Spec paths say `apps/web/app/...` | The web app keeps routes under `apps/web/src/app/(app)/` (SPEC-08's layout); the public sign-off page is `apps/web/src/app/signoff/[token]` outside the signed-in group | Agent |
| 2026-11-27 | Signed document URLs | `GET /cases/{id}/documents/{docId}/url` signs a GET on the clean copy for `S3_PUBLIC_ENDPOINT` (the address browsers use) for `DOCUMENT_URL_TTL_SECONDS` (300 s); only users who can see the case get one (404 otherwise). The viewer refreshes links before expiry. SeaweedFS CORS allows only the web origins (`S3_ALLOWED_ORIGINS`) | Agent |
| 2026-11-27 | pdf.js | `pdfjs-dist` 6.5.438 with the worker bundled; evaluation of PDF scripts off; a field without `bbox` opens its page without a box | Agent |
| 2026-11-28 | How does the batch button know each preview was seen? | Each selected item's preview is rendered in a batch panel; an `IntersectionObserver` marks it read once a sentinel after it scrolls into view (the reader reached its end, however long it is), and the button enables only when every selected item is read and still selectable. Selections that leave the queue on a refresh are dropped. Single approvals of an email also need the preview opened first | Agent |
| 2026-11-28 | Approval reject codes | `WRONG_RECIPIENT`, `WRONG_CONTENT`, `NOT_NEEDED`, `DUPLICATE_ACTION`, `OTHER` (with a note) | Agent |
| 2026-11-28 | Playwright and the model | The Northbank review flow runs against the stack on the stub checker (`WORKFLOW_AGENT=false make up`, `E2E_STUB_AGENT=1`) so no model is called (rule 5); a fixture script (`scripts/dev/e2e_fixture.py`) adds one specimen passport reading so a value can be corrected. The Orbit batch flow needs no model and runs on the normal stack | Agent |
| 2026-11-28 | Local `next build` fails on Node 22.13.1 | Tailwind's loader `require`s an ESM-only `magic-string`; Node 22.13 cannot. The image (Node 22.23.5) builds every route; locally use Node 22.12+ with `require(esm)` working (22.23 recommended) | Agent |
| 2026-11-28 | R17-2 box: Kasun's Ready case | The case page renders versions (rule set, settings, models, prompts, indexes, policies, tools) and cost per run and in total from `CaseDetail`; a Ready case for Kasun needs a real agent run, which tests may not make (rule 5). Left open until the Act 1 demo run (Gate D) shows it | Agent |
| 2026-11-29 | Leaving a case or review page with a PDF showed "This page couldn't load" | pdf.js 6 moved `destroy()` from the document to the loading task; the viewer's cleanup called the missing `document.destroy()` and threw. The viewer keeps the loading task and its cleanup never throws. Playwright `leaving a case that shows a PDF keeps the app working` (e2e/review.spec.ts) guards it | Agent (user asked) |
| 2026-12-13 | TB-2026-0003: five files showed as twelve identical tabs, eight named `Ishara_Fernando_Documents.pdf`, and a split document opened at page 1 of the file (the degree tab showed the cover letter) | The viewer groups documents by file: a file with one document keeps one button with its name; a split file shows its name and document count once, then one button per document named by type and pages ("NIC · p. 4", "Offer or contract · pp. 9–14"). A document opens on its own first page; the caption says "pages 5 of the file". Evidence pages were already pages of the whole file, so a highlight still lands on the right page. Helpers in `apps/web/src/lib/documents.ts` with tests | Owner |
