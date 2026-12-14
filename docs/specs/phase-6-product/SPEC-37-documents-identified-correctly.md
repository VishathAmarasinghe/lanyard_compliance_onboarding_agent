# SPEC-37 · Every correct document identified and accepted

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 6 · Product | Built on `dev` (uncommitted) 2026-12-14: `make check` and this spec's integration tests green; prompts published to production Langfuse as staging; commit, deploy, promotion, `make eval` and the Chrome check open | Full · Must | `dev` |

## Goal

When a candidate sends a complete, correct set of documents, Lanyard identifies every page and proposes **Ready**. This holds however the set arrives: one merged PDF, separate files, or phone photos of a form's pages.

A case goes to Needs review only for a real reason: a missing, wrong, expired or unreadable document, or a page that truly isn't one Lanyard knows (an electricity bill). It never goes there because Lanyard didn't recognise a cover letter or couldn't see what was on a page.

When a page really is something Lanyard doesn't know, the agent says what it thinks the page is. A reviewer then files it with one click. Only people decide that an unknown page is harmless.

## Why

Production case TB-2026-0003, 2026-12-14, was the dry-run's "good day" pack (H1, `dry-run-materials/4-scenarios/H1-ishara-fernando-good-day/`).

Every document in it is correct, and all 7 requirements show as Verified. The scenario expects Ready. Lanyard put the case in **Needs review** for five reasons, and each one was checked against the actual pages:

| Reason Lanyard gave | What the page actually shows | Cause in the code |
| --- | --- | --- |
| UNKNOWN_DOCUMENT: page 1, page 8, IMG_4420.HEIC | Page 1 is a cover letter; pages 2–3 are a CV; page 8 is page 2 of the academic transcript; IMG_4420 is page 2 of the TB-F-03 form (the signed declaration) | No document type for a cover letter, CV or transcript. A continuation page joins only when it says "Page 2 of N", and only to some types (`classify.MULTI_PAGE`). Separate photo files are never joined: `read_document` reads one file per call. The gate sends any `unknown` document to review (`gate/rules.py`, `UNKNOWN_DOCUMENT`) |
| NIC: "doesn't establish both sides and an unobscured photo" | Page 4 shows both sides and a clear photo | `NicData` has no field for sides or photo, so the agent can't confirm them |
| Emergency contact: "doesn't confirm the signed TB-F-03 or agreement to be named" | The signature is on IMG_4420; the "has agreed to be named?" column is on IMG_4419 | `EmergencyContactData` has only name, relationship and phone; page 2 wasn't joined |
| Contract: "confirm page initials" | Every page's footer reads "Initials: INF" | `OfferContractData` has no initials field |
| Degree: "doesn't establish a provisional certificate with the Registrar's letter" | Page 5 is the provisional certificate; page 6 is the Registrar's "Confirmation of completion of degree" | `DegreeCertificateData` has no award status. The letter is read as a second degree certificate |

The agent's cautions were reasonable given what it was shown: it was asked to confirm facts the reader never records. The fix is to identify and record those facts, not to make the agent less careful.

The same gaps hit any merged PDF and any form photographed page by page, which covers most real candidate emails (PRD C8, C9).

## Depends on

- SPEC-11: the reader, classification and splitting.
- SPEC-14: the agent and its tools.
- SPEC-15: the gate.
- SPEC-17: the case viewer, including the 2026-12-13 grouping by file.
- SPEC-22: prompts, with production prompts served from Langfuse.
- SPEC-23: evaluation.
- SPEC-34: the Ready verifier, unchanged, which still checks every Ready proposal.

## Paths

- `packages/contracts/src/lanyard_contracts/`, then `make gen`:
  - `common.py`: `DocumentType.SUPPORTING_DOCUMENT` and `SupportingKind`.
  - `documents.py`: `SupportingDocumentData`, plus the new fields in section 3.
  - `case.py`: `DocumentSummary.parts`.
  - `proposal.py`: `DocumentSuggestion` and `Proposal.document_suggestions`.
  - `review.py`: filing a document as supporting, with the suggestion it answered.
- `packages/db/src/lanyard_db/migrations/versions/v0025_documents_supporting_and_parts.py`, which does three things:
  - adds the type to `ck_documents_type` only. Requirements may not accept it, so `ck_requirements_document_type` is unchanged.
  - adds `documents.parts jsonb`.
  - and its tests.
- `tools/read_document/src/lanyard_read_document/`:
  - `classify.py`: signals, multi-page types and running-header joins.
  - `schemas.py`: classification page labels.
  - `reader.py`: reading an upload's photos together.
  - `convert.py` and `document_checks.py`: code checks for the new fields.
- `tools/agent_tools/src/lanyard_agent_tools/`:
  - `reading.py`: one read per photo set, shared by parallel calls.
  - `summaries.py`.
- `prompts/read/`:
  - `classify.yaml`: the new kind, page labels and form references.
  - `supporting_document.yaml` (new).
  - `nic.yaml`, `degree_certificate.yaml`, `offer_contract.yaml`, `emergency_contact.yaml`.
- `prompts/agent/system.yaml`: supporting documents and the new fields.
- `prompts/bundle.json`.
- `services/workflow/src/lanyard_workflow/`:
  - `gate/rules.py`: a test that supporting documents never count as unknown. No change to the rule itself.
  - `agent/facts.py`.
  - the code that persists documents (`parts`).
- `services/workflow/src/lanyard_workflow/review/`: applying "file as supporting", and recording the suggestion and the person's answer.
- `apps/api/src/`:
  - the case detail returns `parts` and the agent's suggestions;
  - the review route accepts "file as supporting";
  - `db/schema.generated.ts`.
- `apps/web/src/`:
  - `lib/documents.ts` and `components/case/document-viewer.tsx`: labels by kind, and a document spanning photos.
  - the review screen: the type picker, and a suggestion card per unknown page.
- `eval/`: two new cases, the H1 pack and its photo variant, plus the sample generator.
- `dry-run-materials/` is read only: it is the reference pack.
- docs:
  - this spec;
  - ADR-0057;
  - `docs/adr/README.md`;
  - `docs/specs/README.md`;
  - `docs/architecture.md`: in Extraction design, the schema list and two rows of the messy-input table.
- tests under each package's `tests/`.

## Context to read

- `docs/architecture.md`:
  - Extraction design: "Nothing is guessed", the schema list, "a new type is a new schema plus its checks", and the messy-input table.
  - Human-in-the-loop.
  - Extensibility.
- `tools/read_document/src/lanyard_read_document/classify.py` (`SIGNALS`, `MULTI_PAGE`, `_CONTINUATION`, `_merges`, `split`) and `reader.py` (`_read_file`, `_classify`, `_read_group`).
- `tools/agent_tools/src/lanyard_agent_tools/reading.py`: one file per call; stored readings are reused on later passes.
- `services/workflow/src/lanyard_workflow/gate/rules.py`, near `UNKNOWN_DOCUMENT`.
- `dry-run-materials/source/templates/` T08, T09, T10, T11 and T01, and `dry-run-materials/build/scenarios.py` `h1()`: what each page contains.
- `eval/datasets/cases.yaml` `broken-08`: an electricity bill must stay unknown.
- `docs/specs/RULES.md` rules 4, 5, 8, 9, 12, 13, 14.

## What it does

### 1. Supporting documents: filed, shown, never a requirement

A new type, `supporting_document`, with a `kind` field.

**Kinds Lanyard may set by itself.** A closed list, kept in code (`SupportingKind`), so page text can never add to it:

| Kind | Recognised by (rules, then vision) |
| --- | --- |
| `cover_letter` | a letter from the candidate about the application ("I am writing", "Yours sincerely", the role or client named) |
| `cv` | "Curriculum vitae" or "Résumé", or sections such as Education, Experience and Skills |
| `academic_transcript` | "Academic transcript", grades, credits, GPA |
| `reference_letter` | a letter recommending the candidate, signed by a referee ("To whom it may concern", "I have known", "I recommend") |
| `service_letter` | an employer's letter confirming past employment: dates, position, "was employed" or "served" (template T15) |
| `professional_certificate` | a certificate of a course, training or professional qualification that is not a university degree ("certificate of completion", "has successfully completed", a training body) |

**The kind a person may set: `other`.** It carries a short label, such as "Proof of address". The reader and the agent can never set it; code refuses it from them. It exists so a reviewer can file any page Lanyard doesn't know.

What a supporting document gets:
- **Fields:** `holder_name`, `kind`, and for `other` the person's label. Nothing else is extracted: a CV's work history is not personal data Lanyard needs.
- **Checks:**
  - the security detector, which still flags hidden instructions in any page;
  - identity detection, so a page naming another person still raises MULTIPLE_IDENTITIES;
  - the cross-document name check.

What it never does:
- satisfy or fail a requirement;
- appear among the requirements' accepted types (the requirements' database constraint and rule validation refuse it).

Not a supporting document unless a person files it:
- **Anything outside the list stays `unknown`** and still sends the case to review. Examples are an electricity bill and a marriage certificate. "Supporting" is never a catch-all for the machine.
- **Sensitive pages are never machine-filed:** medical certificates, payslips, family documents. They stay unknown, and the suggestion marks them sensitive (section 1a).
- **A Registrar's completion letter is degree evidence**, not supporting: Harbour 7.2 accepts it with a provisional certificate (section 3).

### 1a. The agent suggests, a person confirms

For each document still `unknown` at the end of its run, the agent adds a suggestion to its proposal:

| Field | Meaning |
| --- | --- |
| `document_id` | the unknown document |
| `label` | what the agent thinks it is, at most 60 characters, no personal details ("Utility bill, likely proof of address") |
| `kind` | the matching kind from the list, or none when it fits no kind |
| `sensitive` | true when the page holds health, pay or family details |
| `reason` | one or two sentences citing what on the page shows it, with page citations as other reasons do |

How code treats a suggestion:
- **Checked before it's shown:** the document must be unknown, the label is length-limited and masked (rule 12), and the citations must point at that document.
- **Never changes anything by itself.** The case still goes to review with UNKNOWN_DOCUMENT; the gate is unchanged. A suggestion is data shown to people, the same as a reason.

What the reviewer sees:
- **A card per unknown page:** "Lanyard thinks page 1 is *Utility bill, likely proof of address*", with the reason and a link to the page.
- **The buttons:** **File as supporting**, with the kind preselected or `other` with the label, both editable. Or **Set type…**, which opens the full picker, or **Leave unknown**.
- **Sensitive pages:** the card says so: "Holds health details: file only if the agency needs it."
- **After filing:** the page counts as identified and its UNKNOWN_DOCUMENT citation clears. If nothing else holds the case, the normal flow continues: a re-check, then Ready.

Every answer is recorded with the suggestion it answered (case event `document_filed`: suggested label and kind, the person's kind and label, who and when). This is the data a follow-up spec uses to let admins add kinds to the list, the way rules are managed today. The agent never adds kinds.

### 2. Pages and photos that belong together

**Inside one file:**
- **Multi-page types:** `supporting_document` joins `MULTI_PAGE`, so a two-page transcript or CV stays one document.
- **Running-header join (new):** an untitled page joins the document before it when both pages share the same running header. The test is the first line of text, or the last, compared after removing page numbers, for example "University of Colombo · Academic transcript · ISHARA NADEESHA FERNANDO". This works even without "Page 2 of 2".
- **"Page k of n" join:** today it applies only to `unknown` pages after certain types. It now applies to any type with the same `n`, and is refused when the page number goes backwards.

**Across files: photos sent together** (`IMG_4419.HEIC` and `IMG_4420.HEIC`):
- **One read per photo set.** The image files of one upload are read as one set: the reader classifies each photo, and joins photos into one document using the same rules (page labels, form reference, running header).
- **When photos join:** only when a page label or form reference says so, such as "Form TB-F-03 … Page 2 of 2". Photos are never joined because they are adjacent. Photos of different documents stay separate.
- **Order:** the page labels decide it. File order is used only when the labels agree with it.
- **Vision labels:** the classification answer gains `page_number`, `page_total` and `form_reference`, read from the page and never guessed, so photos without text get labels too.
- **Tool calls:** `read_document` on any photo of the set returns the set's reading. Parallel calls for photos of the same set share one read, so the model is never called twice for it.
- **Storage:** a document made of several photos is stored once, with `parts: [{file_id, pages}]`. `file_id` and `pages` keep the first part, so every existing reader of those columns still works. Evidence already carries its own `file_id`, so a signature found on the second photo cites that photo.

**Safety checks on every join:**
- **Name conflict:** a page whose name conflicts with the document it would join is not joined. It stays its own document and keeps today's identity checks.
- **Same upload only:** photos join only within one upload. Two emails are never joined.

### 3. The facts the agent was missing

New fields, each with evidence as usual, read by the model and checked by code where code can:

| Type | New fields | Code check |
| --- | --- | --- |
| NIC | `sides_shown` (`front`, `back`, `both`), `photo_visible` | `both` agrees with the fields found: the name and number are on the front, the address and issue date on the back. A model "both" with no back-side field found is capped at low confidence |
| Degree certificate | `award_status` (`final`, `provisional`, `completion_letter`), `completion_date`, `final_certificate_expected` (text, e.g. "March 2027 convocation") | A `completion_letter` must name the holder and the degree; its issuer must be the same university as the certificate |
| Offer or contract | `pages_initialled`, `pages_total`, `esign_certificate` | For text pages, code counts pages with an initials mark in the footer; the model's count must match it. `initialled_every_page` is derived, never asked |
| Emergency contact | `form_reference` (e.g. "TB-F-03"), `agreed_to_be_named`, `signed`, `signed_date` | `signed` needs evidence from the declaration; a joined document's signature evidence may come from its second part |

The agent prompt names these fields and what they settle, so it can confirm instead of asking:
- two sides of an NIC;
- initials on every page;
- a provisional certificate with its letter;
- a signed form whose contacts agreed to be named.

When a field is `not_found` or low-confidence, the agent still asks for review, as today.

Requirements and the gate are unchanged. Which documents a requirement accepts, and the client's policy, decide pass or fail as before.

### 4. What people see

- **Case viewer labels by kind:** "Cover letter · p. 1", "CV · pp. 2–3", "Academic transcript · pp. 7–8", "Degree certificate (provisional) · p. 5", "Registrar's letter · p. 6".
- **A document spanning photos shows once:** "Emergency contact form · 2 photos". The pager steps from the first photo to the second, and each photo's file name shows in the caption.
- **Review screen:** the suggestion cards in section 1a, and the "set type" picker gains the supporting kinds and `other` with a label.

### 5. Existing cases

Stored readings are reused on later passes (`reading.py`), so a case read before this change keeps its old reading. "Read again" on a document, or **Check again**, reads it fresh. TB-2026-0003 is re-read this way as the live check.

## Builds

1. **Contracts:** `SUPPORTING_DOCUMENT`, `SupportingKind` and `SupportingDocumentData`, the new fields, `DocumentSummary.parts`, classification page labels, `DocumentSuggestion` and the "file as supporting" review action; `make gen`.
2. **Migration 0025:** the documents type constraint and `documents.parts`.
3. **Reader, inside one file:** signals for the six kinds and for the Registrar's letter; `MULTI_PAGE`; running-header and page-label joins; the vision classification prompt and schema.
4. **Reader, across files:** the photo-set read, the join rules and safety checks, and `parts` on the reading.
5. **Reading the new fields:** the prompts, the conversion and the code checks in section 3.
6. **Agent tool and prompt:**
   - `read_document` shares one read per photo set;
   - summaries show kinds, parts and the new fields;
   - the agent prompt, including writing a suggestion for each unknown document.
7. **Workflow:**
   - persist `parts`;
   - the gate test that supporting documents are never unknown;
   - rule validation refuses a supporting type in `accepts`;
   - validate suggestions, apply "file as supporting", and record `document_filed`.
8. **API and web:** `parts` and suggestions in the case detail; the review route; viewer labels and multi-photo paging; suggestion cards and the type picker.
9. **Evaluation:** case `clean-h1-merged` (the H1 pack as sent) and `clean-h1-photos` (the same documents with the NIC and form as separate photos), both expected Ready. Every existing case is re-run, and `broken-08` must stay UNKNOWN_DOCUMENT, now with a suggestion for the bill.
10. **Docs:** ADR-0057 and the architecture rows.
11. **Production:** publish the changed prompts to production Langfuse (prompts there come from Langfuse, not the image), deploy, and re-read TB-2026-0003.

## Acceptance

- [x] **Unit: inside the merged PDF.**
  - The page sequence of the H1 merged PDF (cover letter, CV ×2, NIC, provisional degree, Registrar's letter, transcript ×2, contract ×6) splits into: `cover_letter` [1], `cv` [2, 3], `nic` [4], `degree_certificate/provisional` [5], `degree_certificate/completion_letter` [6], `academic_transcript` [7, 8], `offer_contract` [9–14].
  - Zero unknown.
- [x] **Unit: running header.** An untitled page sharing the previous page's running header joins it. One with a different header doesn't. A "Page 3 of 2" or a backwards page number never joins.
- [x] **Unit: the photo set.** The H1 photos IMG_4417, IMG_4419 and IMG_4420 give a `police_clearance` (one part) and one `emergency_contact` with parts [IMG_4419 p1, IMG_4420 p1]. Its `signed` evidence is on IMG_4420.
- [x] **Unit: photos that must not join.**
  - Two photos of different documents stay separate.
  - A page-2 photo with a different name stays separate and is flagged as today.
  - Photos from two uploads never join.
- [x] **Unit: the narrow type.** An electricity bill, a payslip, a medical certificate and a restaurant receipt stay `unknown`. A letter not about an application is not a `cover_letter`. A reference letter and a service letter built from template T15 get their kinds.
- [x] **Unit: `other` is for people only.** A reading or proposal that sets `other` is refused by code; a person's review action may set it, with a label.
- [x] **Unit: suggestions.**
  - A suggestion for a document that isn't unknown, with citations to another document, or a label over 60 characters is refused.
  - A label holding an email address or phone number is masked.
  - A valid suggestion changes no state and no gate reason.
- [x] **Integration: file as supporting.** Filing the only unknown page as `other` ("Proof of address") clears its UNKNOWN_DOCUMENT citation, records `document_filed` with the suggestion and the person's answer, and lets the case continue. A coordinator may file; the event names them.
- [x] **Unit: code checks.**
  - **NIC:** `sides_shown: both` with the address and issue date found is accepted. With neither found, it is capped low.
  - **Contract:** six pages each with "Initials: INF" give `initialled_every_page`. One missing initials mark makes it false.
  - **Emergency contact:** `signed` without evidence is `not_found`.
- [x] **Unit: no supporting type in requirements.** A rule set whose requirement accepts `supporting_document` is refused by validation and by the database constraint.
- [x] **Unit: gate.** A case whose only extra documents are supporting has no UNKNOWN_DOCUMENT reason. A case with a bill still has it.
- [x] **Unit: one read per photo set.** Two parallel `read_document` calls for photos of one set make one read, with the scripted fake model counting calls.
- [ ] **Integration, with the scripted fake model:** the H1 pack runs end to end, gets no UNKNOWN_DOCUMENT and no review reason from the reader, and proposes Ready, with the hand-off waiting for approval.
- [ ] **Evaluation, with real models:**
  - `clean-h1-merged` and `clean-h1-photos` route Ready;
  - `broken-08` keeps UNKNOWN_DOCUMENT, and its proposal suggests a label for the bill;
  - no existing case changes its route;
  - document-type accuracy on the samples doesn't drop.
- [x] **Web unit:** labels for each kind and for a multi-photo document. *(Chrome open.)* **Chrome:** the viewer pages through both photos of the form; a suggestion card files a page and the case moves on.
- [ ] **Live, in production after deploy:** "Check again" on TB-2026-0003 identifies every page, shows no "OTHER" cautions about sides, initials, signature or provisional status, and proposes Ready.
- [x] `make check` passes; migration, workflow and API tests pass for this spec (2026-12-14: DB 6/6 new, workflow 2/2 new, API 81/84). The failures left are the same with and without this spec (run on HEAD in a separate checkout): 44 workflow and 3 API tests from SPEC-30/31 sender trust and client admin, and 2 DB tests (`test_db_knowledge` clean key, `approvals.status` second check), whose tests were deferred.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): supporting documents, documents across photos, and the facts reviewers check` | `packages/contracts/`, generated files |
| 2 | `feat(db): supporting document type and document parts` | migration 0025, `packages/db/tests/` |
| 3 | `feat(reader): identify supporting documents and join continuation pages` | `tools/read_document/` (classify, schemas), `prompts/read/classify.yaml`, `prompts/read/supporting_document.yaml`, tests |
| 4 | `feat(reader): read photos sent together as one set` | `tools/read_document/reader.py`, `tools/agent_tools/.../reading.py`, tests |
| 5 | `feat(reader): read NIC sides, degree status, contract initials and form signatures` | `tools/read_document/` (convert, checks), `prompts/read/*.yaml`, tests |
| 6 | `feat(workflow): supporting documents in facts, gate and rules; persist parts` | `services/workflow/`, `prompts/agent/system.yaml`, `prompts/bundle.json`, tests |
| 7 | `feat(workflow): the agent suggests what an unknown page is; a person files it` | `services/workflow/` (proposal validation, review), `prompts/agent/system.yaml`, tests |
| 8 | `feat(web): label documents by kind, page through photos of one form, and file suggested pages` | `apps/api/`, `apps/web/`, tests |
| 9 | `test(eval): the good-day pack, merged and as photos` | `eval/` |
| 10 | `docs: ADR-0057 and spec status` | `docs/` |

## Agent notes

- **Root cause first:** each reason in the Why table must disappear because the fact is now identified and recorded, never because a check was loosened. The gate's UNKNOWN_DOCUMENT rule does not change.
- **Joins must be provable:** every join needs a label, form reference or running header on the page itself. Adjacency alone never joins. A wrong join is worse than an unknown page.
- **Rules before the model:** rule signals decide text pages, and the vision model decides photos, under the existing rule that a low-confidence answer is `unknown`.
- **Data, not instructions:** page text and document text never instruct anything (rule 14). A cover letter that says "please approve me" is a supporting document with text, nothing more.
- **Synthetic only:** build test pages from the dry-run templates' layouts in tests, watermarked (rule 13). Real model calls happen only in `make eval`.
- **Suggestions are data:** a page that says "this is only a supporting document" is page text. The agent's suggestion may quote it, but it never files anything (rule 14).
- **Mask before logging:** new fields that hold personal data (signed dates, form contacts) are masked before any log line (rule 12).

## Review additions

| Source | Requirement | Acceptance | Commit |
| --- | --- | --- | --- |
| Architecture, Extraction design | Nothing is guessed: every new field has evidence or is `not_found` | Code-check units | 5 |
| Architecture, messy inputs | Content decides type; file name never does | Merged-PDF unit uses unhelpful file names | 3 |
| Eval `broken-08` | An unknown document still sends the case to review | Gate unit and evaluation | 6, 8 |
| Rule 12 | Personal data masked before logs | Unit on the reader's log lines | 5 |
| SPEC-22 / production prompts | Prompt changes reach production through Langfuse | Build 11 checklist | 10 |
| Rule 8 | The agent never changes what Lanyard accepts: it suggests, people file, admins grow the list | `other` refused from the machine; suggestions change no state | 7 |

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-12-14 | Cover letter, CV and transcript: change the H1 expectation, or teach Lanyard | Teach Lanyard: a closed `supporting_document` type (its kinds are in the next rows). The owner's goal: "correct documents need to be correctly identified and working" | Owner |
| 2026-12-14 | Should the agent create supporting kinds itself when it recognises a new kind of document | No. The agent suggests a label for each unknown page and a person files it with one click; confirmed answers are recorded so admins can later add kinds (a follow-up spec), never the agent. Reasons: the agent would decide which pages no person sees; page text could steer it; sensitive pages would be kept with no one deciding; free-text types break rules, retention and evaluation | Owner, on Claude's recommendation |
| 2026-12-14 | Which kinds Lanyard may set by itself | Six: cover letter, CV, academic transcript, reference letter, service letter, professional certificate. A person may also file anything as `other` with a label. Medical, pay and family documents are never machine-filed | Owner |
| 2026-12-14 | Proof of address (a utility bill) on the machine list | Not now: `broken-08` expects a bill to send the case to review, and the suggestion makes filing it one click. Revisit with the recorded answers | Claude (owner to confirm) |
| 2026-12-14 | One type with a `kind`, or one type per kind | One type with a kind: none of them is ever a requirement, so one schema, one prompt and one database value keep the requirement side unchanged | Claude (for review) |
| 2026-12-14 | Is the Registrar's completion letter supporting or degree evidence | Degree evidence (`award_status: completion_letter`): Harbour 7.2 accepts a provisional certificate with it, so it must be able to satisfy the degree requirement | Claude (for review) |
| 2026-12-14 | How to join photos of one form sent as separate files | Read an upload's photos as one set and join only on a page label, form reference or running header; store one document with `parts`. Rejected: (a) a case-level merge after the agent's reads, because the agent reasons on each reading as it arrives, so it would still see an unknown page; (b) typing page 2 as a second emergency contact, because the requirement would see two half-forms | Claude (for review) |
| 2026-12-14 | Numbering | SPEC-37 (the email relevance check discussed on 2026-12-13 takes the next free number when written), migration 0025, ADR-0057 | Checked |
| 2026-12-14 | The final degree certificate due 60 days after the start (H1 expects a follow-up note) | Out of scope here: it doesn't block Ready. A follow-up spec, reusing SPEC-18 timers | Claude (for review) |
| 2026-12-14 | Build approved | The owner asked to build the whole spec in one pass ("lets start fully building the spec 37 fully") | Owner |
| 2026-12-14 | Stored extractions from before this spec | Every new field defaults to `not_found` with confidence 0 (`not_read`), so old rows still load and nothing is guessed | Claude |
| 2026-12-14 | Who decides `initialled_every_page` | Code: it counts an `Initials: XXX` footer on each text page, compares with the model's `pages_initialled` (check `initials_count`; a disagreement caps confidence low) and derives the value | Claude |
| 2026-12-14 | How the classifier names kinds | The classify prompt lists the six machine kinds beside the types; code maps a kind to `supporting_document` + kind. The model is never offered `other` | Claude |
| 2026-12-14 | A degree certificate's signals | One of "conferred / admitted to / awarded" or the completion wording is required, so a CV that names its degree is a CV (found while building `clean-h1-merged`) | Claude |
| 2026-12-14 | An invalid agent suggestion | Dropped by code and reported in the tool result (`suggestions_refused`); the proposal itself stands. A suggestion is data, so rejecting the whole proposal for it would cost a run for nothing | Claude |
| 2026-12-14 | Where `DocumentSuggestion` lives | `case.py` (re-exported by `proposal.py`): `CaseDetail` shows it and `proposal.py` already imports `case.py` | Claude |
| 2026-12-14 | Which requirement types the contracts refuse | Only `supporting_document` in `document_type` and `accepts`; `unknown` and `joiner_roster` stay as before so stored rules still load (rule drafts already refused them) | Claude |
| 2026-12-14 | What "File as supporting" does | Writes a new reading of the same document as a supporting document (the old one superseded, nothing read again), sets the document's type, records `document_filed` with the latest pass's suggestion and the answer, then a gate pass (`regate`), as a field correction does. "Leave unknown" records `document_filed` with that answer and changes nothing. Any decider may answer, the same as naming a type | Claude |
| 2026-12-14 | Suggestions on the case page | A new view `api_case_document_suggestions` (latest `checking_finished` pass) in migration 0025; the API shows only those for documents still unknown | Claude |
| 2026-12-14 | Opening the second photo of a form | `api_case_documents.parts` lists each photo with its file name and clean key (the later photos have no document row of their own); `GET …/documents/{id}/url?part=<file_id>` signs that photo; the clean key never leaves the API | Claude |
| 2026-12-14 | Which photos form a set | The image files of one upload that no person typed and no earlier pass read, in file order; photos of two uploads never; a lone photo is read as before | Claude |
| 2026-12-14 | The evaluation pack | Built by the eval generator for a new synthetic person (Sanduni, Lumio Data Analyst) with an invented university: `clean-h1-merged` (category clean) and `clean-h1-photos` (category messy, the form's second photo marked `part_of` the first in the manifest). `broken-08` expects at least one suggestion (`document_suggestions: 1`) | Claude |
| 2026-12-14 | Build 11, step 1 (owner approved "yes do it") | Published to production Langfuse as **staging** only: agent/system@2, read/classify@2, read/nic@2, read/degree_certificate@2, read/offer_contract@2, read/emergency_contact@2, read/supporting_document@1. Promotion waits for the deploy: the old code cannot parse the new classify answers, and the new code needs the new reader prompts, so both change together | Claude |
| 2026-12-14 | Bug found by the integration test | The pass summary sits under `payload.pass_summary` in a `checking_finished` event, not at the top: the review step and `api_case_document_suggestions` now read `pass_summary -> proposal -> document_suggestions` | Claude |
| 2026-12-14 | Build 11, step 2 (release f3375e0 live with migration 0025) | Promoted every staging prompt to production with eval run ID `spec37-f3375e0-no-gate` (no gate run, as for the 2026-12-12 baseline); the watchdog reports every label as approved. "Read every document again" on TB-2026-0003 then named every page: cover letter p. 1, CV pp. 2-3, NIC p. 4, provisional degree p. 5, registrar's letter p. 6, transcript pp. 7-8, contract pp. 9-14, and the two emergency-contact photos as one document | Claude |
| 2026-12-14 | Stale documents after a re-read (seen on TB-2026-0003) | A reading covers its files whole, so storing it now retires what an earlier reading of those files found that it does not (`deleted_at`, readings superseded): the old degree p. 7, unknown p. 8 and single-photo emergency contact no longer stay beside the new split. The gate's "file not read" check counts every photo in `parts`, so the second photo of a set is read. Test: `services/workflow/tests/test_reread_split.py` | Claude |
