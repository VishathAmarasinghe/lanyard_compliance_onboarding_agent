# ADR-0033 · Google Sheets for Lumio's spreadsheet

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

Lumio's hand-off on Ready is a spreadsheet row (§2), and the build scope requires that spreadsheet to be real in the demo (scope R7). No backend was chosen.

## Decision drivers

- A real, shareable spreadsheet in the video.
- Exactly-once writes (§8): an action retried after a timeout must not add a second row.
- No formula injection from extracted values (PRD edge cases).
- Tests and CI must run without a Google account.

## Considered options

1. A local XLSX or CSV file only.
2. Google Sheets API, with a local XLSX backend behind the same adapter.

## Decision

Option 2. A service account in the same Google Cloud project as Gmail (ADR-0031), with the `spreadsheets` scope and access to the Lumio sheet only. Rows are written with `valueInputOption=RAW`, so no value is parsed as a formula, plus prefix escaping as a second layer. Each row carries the action's idempotency key in a last column, which the adapter checks before appending on a retry. Tests and CI use the XLSX backend.

## Consequences

- **Good:** a real spreadsheet for the demo; formulas cannot run; retries are safe; tests stay offline.
- **Bad:** `values.append` is not idempotent by itself, so the adapter must search for the key before a retry; one more credential to keep in the secret store.

## Confirmation

SPEC-15 R15-5 tests: a retried action after a simulated timeout leaves one row; a value starting with `=` is written as text; the XLSX backend passes the same tests offline.

## Links

- `docs/architecture.md` §2, §8
- SPEC-15 R15-4 and R15-5
