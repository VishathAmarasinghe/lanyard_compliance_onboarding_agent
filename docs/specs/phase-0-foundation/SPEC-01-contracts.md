# SPEC-01 · Contracts

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | Done | Full · Must | `spec/01-contracts` |

## Goal

One Pydantic source of truth for every shape that crosses a boundary, with generated TypeScript and Zod.

## Depends on

SPEC-00.

## Paths

`packages/contracts/`, `packages/ts-common/src/contracts/`.

## Context to read

- `docs/architecture.md` §9 (Agent design: the proposal contract)
- `docs/architecture.md` §11 (Extraction design: `Evidence`, `Field`, document schemas)
- `docs/architecture.md` §16 (Data architecture: contracts paragraph)
- `docs/architecture.md` §17 (Messaging: the message envelope)
- `docs/architecture.md` §18 (Frontend and API: endpoints and bodies)
- `docs/product/prd.md` — "Data captured (output schema)", including the example case record
- `docs/product/prd.md` — "Clients and their rules" (what client settings must express)

## Builds

- Message envelope (architecture section 17) and events: `scan.requested`, `scan.passed`, `scan.failed`, `case.files_ready`, `case.review_decided`, `case.signoff_decided`, `case.timer_fired`, `action.requested`, `ingest.requested`.
- Case models: `CaseState` (seven states), case summary and detail.
- Document models: `DocumentType`, `Evidence`, `Field`, `CheckResult`, and one schema per type (passport, NIC, BRP, share code result, degree, police clearance, signed NDA, background-check consent, bank details).
- Proposal models: `Reason`, `ItemStatus`, `ProposedAction`, `ProposedRoute` (architecture section 9).
- API request and response models; client settings and approval rules.
- `make gen` exports JSON Schema and generates TypeScript types and Zod; `make gen-check` fails on drift.

## Acceptance

- [x] Example fixtures validate against every model.
- [x] Schema export is deterministic (same output twice).
- [x] Generated TypeScript compiles under strict settings.
- [x] Changing a model without running `make gen` fails `make gen-check`.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(contracts): add message envelope and event models` | `envelope.py`, `events.py` |
| 2 | `feat(contracts): add case, document and extraction models` | `case.py`, `documents.py` |
| 3 | `feat(contracts): add proposal, settings and API models` | `proposal.py`, `settings.py`, `api.py` |
| 4 | `build(contracts): generate JSON Schema, TypeScript and Zod` | Generator scripts, `schema/`, generated TS |
| 5 | `test(contracts): add fixtures and a drift check` | Fixtures, tests, `make gen-check` |

## Agent notes

Generic `Field[T]` produces messy JSON Schema; define concrete aliases (`StrField`, `DateField`) so generated TypeScript stays readable.

## Review additions

**R01-1 · Inbound email and upload models** (REVIEW G01, G07, C12). Lands in commit 1.

- `InboundEmail`: `message_id`, `in_reply_to`, `references`, `from`, `to`, `cc`, `subject`, `body_text` (untrusted), `received_at`, `spf`, `dkim`, `links_found` (URL host and kind only), `forwarded_from` (original sender when the email is a forward), `is_forward`.
- `UploadFile`: `upload_id`, `file_id`, `sha256`, `filename`, `declared_type`, `size`, `source` (`attachment`, `inline_image`, `archive_member`, `forwarded_attachment`, `manual_upload`), `parent_file_id` (for archive members), `purpose` (`case` or `policy`).
- `scan.requested` carries `upload_id`, `file_id`, `expected_file_count`, `purpose` and, for policy uploads, `client_id` (or `shared`).
- `case.files_ready` carries the upload ID, the inbound email reference and one `FileVerdict` per file: `passed` (with `clean_key`, true type, page count, image-quality hints) or `failed` with a reason from a closed enum: `infected`, `encrypted`, `unsupported`, `too_large`, `corrupt`, `macro`, `active_content`, `archive_limit`, `rejected_at_intake`.
- `case.files_ready` is also valid with zero files (an email with no attachment, REVIEW G05).
- `ingest.requested` is emitted by the scan worker for `purpose=policy` uploads (REVIEW C12).

- [x] A fixture with zero files and one with every failure reason validate.

**R01-2 · Missing document types and output shapes** (REVIEW G04, C02, C07, C14). Lands in commit 2.

- `DocumentType` adds `offer_contract`, `emergency_contact`, `joiner_roster`, `right_to_work_evidence` and `unknown`. `bank_details` covers bank letters and bank details forms.
- `OfferContract` schema: candidate name, client, role, contract type, start date, end date, location, `signed` (bool), signed date, pay (marked sensitive, never sent to Slack).
- `EmergencyContact` schema: name, relationship, phone; may come from the email body.
- `RosterRow` schema: name, email, phone, role, start date, NIC or passport number, contract type, plus `row_number` and `raw_cells`.
- `Field.status` uses `found`, `not_found`, `unreadable` (the PRD's "missing" is `not_found`).
- `Evidence.file_id` may point at the email body (`source="email_body"`), so a share code typed in a reply is a sourced value.
- `Evidence.bbox` is nullable (vision readers rarely return reliable boxes, REVIEW G51).
- `CaseRecord`: the PRD's case record shape (case ID, client, placement, candidate fields, documents with type and quality, checks with rule citations, route, priority, reasons, next actions, versions used, cost). This is the JSON the brief asks to see.

- [x] The PRD's example case record (Priya, TB-2026-0142) validates as a `CaseRecord` fixture.

**R01-3 · Settings, review and approval models** (REVIEW G16, G17, G19, G20, G21, G22, G23). Lands in commit 3.

- `ClientSettings` (validated, scope A4): country, auto-approval allowed, automation switch, per-field confidence thresholds, sign-off required and the HR contact, urgent window in working days, reminder interval, chase limit, review time limit, escalation days before start, retention rule (`days_after_close` or `days_after_start`), tone, template set, hand-off destinations (`sheet`, `mcp_ticket`, `email`, `slack`), approval rules per action, enabled tools, allowed MCP tools, Slack channel.
- `Requirement.conditions` supports `max_age_days` (police clearance within 6 months), `accepted_types`, and `pending_allowed_until_day` (Orbit: day 14 after start).
- Review API bodies: per-reason decisions (`approve`, `edit`, `reject` with a reason code), `ask_for_more`, `withdraw`, field correction (`field_path`, new value, reason), right-to-work check record (`method`, `checked_at`, `result`, `reference`, `checked_by`), `assign_placement` (triage: the coordinator picks the placement for an unmatched email, PRD B6) and `set_document_type` (an `unknown` document named by the coordinator, PRD edge cases).
- Approval API bodies: single approve, edit or reject; batch approve of a list of approval IDs.
- Invalid settings fail validation with a message naming the field and the rule.

- [x] A settings fixture for each demo client validates; a broken one fails with a readable message.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | `case.review_decided` and `case.signoff_decided` (commit 1) carry the review, approval and sign-off decisions that R01-3 places in commit 3. Where do those shapes go? | In `review.py`, landing in commit 1 with the events; `api.py` (commit 3) reuses them as request bodies. Inbound email and upload models (R01-1) are in `intake.py`, also commit 1. | Agent |
| 2026-11-27 | How does an action approval reach the workflow, with no `approval.decided` event in the list of nine? | As `case.review_decided` with decision kind `decide_approval` (approval ID, optional batch ID, the decision). A batch approval sends one event per approval. | Agent |
| 2026-11-27 | Events need `DocumentType` and `ActionType` before `documents.py` exists. | The shared vocabulary (`DocumentType`, `ActionType`, `EmailPurpose`, `Country`, `ContractType`) is in `common.py` (commit 1); `documents.py` re-exports `DocumentType`. | Agent |
| 2026-11-27 | The case detail and the case record show reasons and item statuses, which are proposal models (commit 3). | `Reason`, `ItemStatus` and `ItemState` are defined in `case.py` (commit 2), and `proposal.py` reuses them. | Agent |
| 2026-11-27 | Architecture §11 names the generic `Field[T]`, which clashes with `pydantic.Field`. | Named `ExtractedField[T]` and used only through concrete aliases: `StrField`, `DateField`, `BoolField`, `SexField`, `ContractTypeField`, `RtwEvidenceKindField`, `ClearanceResultField`, `PayField` (agent notes). | Agent |
| 2026-11-27 | Which tool generates TypeScript and Zod? | Our own generator in `lanyard_contracts.codegen`, reading the exported JSON Schema: deterministic, no extra Node dependencies, and every Zod schema `satisfies z.ZodType<T>`, so types and schemas cannot drift. It fails on any JSON Schema keyword it does not translate rather than emitting a looser type. | Agent |
| 2026-11-27 | Pydantic marks union discriminators (`kind`, `type`, `status`, `document_type`) optional because the classes give them defaults. | The export marks every field a union discriminates on as required. Inside a union a message without it cannot be parsed, and TypeScript needs it to narrow the union. Other defaulted fields, such as `schema_version`, stay optional with the same default in Zod. | Agent |
| 2026-11-27 | How is personal and pay data marked? | `x-lanyard-sensitive: true` in the JSON Schema, and `@sensitive` in the generated TypeScript docs (identity, passport, bank and MRZ numbers, dates of birth, addresses, phones, emails, pay, passwords). | Agent |
| 2026-11-27 | The PRD's example case record uses names that are not contract values (`biometric_residence_permit`, `offer_letter`, country `UK`, plain-text reasons). | `CaseRecord` keeps the PRD's top-level keys, but uses contract values (`brp`, `offer_contract`, ISO country `GB`) and structured `Reason` (code, text, citations), so every reason in the record is cited. The fixture is the PRD example expressed in those values. | Agent |
| 2026-11-27 | `EmailStr` (email-validator) rejects the reserved `.test` domain that the demo data uses. | Email addresses are checked with a simple pattern (`EmailAddress` in `common.py`). Deliverability is not the contract's job. | Agent |
| 2026-11-27 | Paths outside `packages/contracts/` and `packages/ts-common/src/contracts/` had to change. | Root `pyproject.toml` and `uv.lock` (workspace member); `Makefile` (`gen`, `gen-check`, and running mypy only on folders that hold Python files, which failed once the first Python file existed); `packages/ts-common/package.json`, `tsconfig.json` and `pnpm-lock.yaml` (the package scaffold the generated code needs; SPEC-08 owns the rest of ts-common). | Agent |
| 2026-11-27 | Can a client require sign-off and still allow automatic approval? | No: settings validation rejects that combination, so Northbank's "never automatic" rule cannot be misconfigured. | Agent |
