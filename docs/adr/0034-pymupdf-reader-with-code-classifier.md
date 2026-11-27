# ADR-0034 · PyMuPDF for candidate documents, a code classifier for text pages

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

Architecture §11 reads digital PDFs "through Docling (text and layout)". SPEC-11's agent notes keep Docling out of the reader, because it is heavy on the CPU-only VM and is needed only for policy ingestion (SPEC-12). The reader also needs a classifier that never forces a page into a schema (PRD edge cases, R11-1), and evidence boxes that the review screen can draw.

## Decision drivers

- Every value needs a page, an exact quote and, for digital PDFs, a box (§11, PRD C11).
- A page that is not clearly a known type must be `unknown` (R11-1).
- Cheap and fast on a CPU-only VM; image reading only where needed (PRD non-functional "Cost").
- Hidden text (white, tiny, off-page) must be detectable (R11-5), and must not reach the model.

## Considered options

1. Docling for text and layout, the model for classification.
2. PyMuPDF for text, words, spans and rendering; a weighted-signal classifier in code for text pages; the vision model only for photos, scans and pages in scripts whose text extraction is unreliable.

## Decision

Option 2. PyMuPDF (already in the scan worker) gives span colour, size and position for the hidden-text detector, word boxes for evidence, and page rendering for scans. Classification of text pages is code: each type's signals (title, issuer, number formats, MRZ) are weighted, a title in the first lines counts more, and a page is placed only above a minimum score and margin; anything else is `unknown`. Photos and scans are classified by the vision model under the same rule (low confidence is `unknown`). The model still reads every field; code verifies each quote on the page and finds its box.

## Consequences

- **Good:** no model call to classify a digital PDF; deterministic, testable classification; hidden text is filtered out before the model sees the page; one PDF library across scan and reader.
- **Bad:** the signals are written per document type, so a new type needs its signals as well as its schema and prompt (§19 "New document type" gains one table entry). Unusual layouts of a known type may come out `unknown` and go to review, which is the safe direction.

## Confirmation

`tools/read_document/tests`: Kasun's four-page PDF splits into NIC, degree, contract and bank letter; an unrelated utility bill is `unknown` with no model call; a file named "passport" holding a NIC reads as a NIC with the mismatch noted; white hidden instructions produce a `security` result and never appear in the model input. SPEC-23's extraction evaluation measures classification on the evaluation set.

## Links

- `docs/architecture.md` §11, §14, §19, §20
- `docs/specs/phase-2-intelligence/SPEC-11-extraction.md` (agent notes, R11-1, R11-5)
- SPEC-12 keeps Docling for policy ingestion
