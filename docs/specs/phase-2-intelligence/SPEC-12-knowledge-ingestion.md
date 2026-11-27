# SPEC-12 · Knowledge ingestion

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 2 · Intelligence | Not started | Full · Must (scope A2, A3, A5) | `spec/12-knowledge-ingestion` |

## Goal

Policy documents become versioned, per-client Qdrant collections with dense and sparse vectors and contextual headers.

## Depends on

SPEC-07, SPEC-10.

## Paths

`services/ingestion/`, `data/policies/`.

## Context to read

- `docs/architecture.md` §12 (RAG design: knowledge sources, ingestion steps, collections and isolation)
- `docs/architecture.md` §13 (Models and fallbacks: embeddings stamp and mismatch rule)
- `docs/product/build-scope.md` — "Four kinds of configuration", A2, A3, A5
- `docs/product/prd.md` — "Clients and their rules"

## Builds

- A consumer of `ingest.requested` (policy files arrive after their own scan).
- Docling parsing; a section splitter with a token cap; a one- or two-sentence contextual header per chunk from the utility model, with the document prompt-cached.
- A collection template with a named dense vector and a `bm25` sparse vector (IDF modifier); dense from OpenAI, sparse from FastEmbed.
- Versioned physical collections behind aliases, with an atomic alias swap; full payload metadata (architecture section 12); registry rows.
- Synthetic policies for Lumio, Orbit, Northbank, the agency standard and the country summaries; `make ingest-demo`.
- `entities__clients` and `entities__institutions` collections.

## Acceptance

- [ ] Re-ingesting a policy builds version 2 and moves the alias in one step.
- [ ] Every point carries the full payload.
- [ ] A job for one client cannot write to another client's collection.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `feat(rag): add Qdrant collection template with dense and sparse vectors` | Template, client setup |
| 2 | `feat(rag): parse and split policy documents by section` | Parser, splitter |
| 3 | `feat(rag): add contextual chunk headers with prompt caching` | Header step, prompt |
| 4 | `feat(rag): embed, index and swap collection aliases` | Indexer, registry |
| 5 | `chore(data): add synthetic policies for three clients and shared rules` | `data/policies/` |
| 6 | `feat(rag): build client and institution entity collections` | Entity indexer |

## Agent notes

Qdrant removed JWT payload filters in 1.16; isolation is a collection per client. Check the current Qdrant Query API docs for sparse vectors and the IDF modifier.

## Review additions

**R12-1 · What the synthetic policies must say** (PRD clients table, Act 1, Act 2, scope "Four kinds of configuration"). The demo decisions depend on these clauses existing, with numbered sections so citations are exact. Lands in commit 5.

| Document | Must contain |
| --- | --- |
| `shared/agency-standard` | Photo ID, signed contract, bank details, emergency contact for every placement; layering rule (a stricter layer adds, never removes) |
| `shared/uk-right-to-work` | Check before work starts; BRPs not accepted; a share code from the online service is required; the employer performs and records the check |
| `shared/sri-lanka-requirements` | A valid national identity document (NIC, old and new formats) |
| `lumio/onboarding-policy` | Agency standard only; automatic approval when every check passes |
| `orbit/onboarding-policy` | Police clearance issued within 6 months; signed Orbit NDA; may start with items pending if all arrive by day 14 |
| `northbank/onboarding-policy` | Section 2.1 background-check consent; degree verification; right-to-work check; coordinator then Northbank HR sign-off |
| One acceptable-alternative clause | For example "a provisional degree plus a university letter is accepted for 30 days", so retrieval shows value beyond the settings |

Policies are a mix of PDF, DOCX and Markdown (scope A2), each with an effective date and version, watermarked "SPECIMEN – SYNTHETIC". The hard rules are mirrored in `config/clients/*/rules.yaml` (SPEC-03); the policy text holds the wording, exceptions and alternatives.

- [ ] Each clause above is a separate, citable chunk with its section number in the payload.

**R12-2 · Reference data** (REVIEW G15, scope A5). Add `data/reference/universities.yaml` (canonical name, alternative names and abbreviations, country, recognised flag) and `data/reference/lk-bank-branches.csv` (bank, branch, code; used by the rehearsed backup tool). `entities__institutions` is built from the universities file; `check_university` (SPEC-14) reads the same file by exact or alias match. Lands in commit 6.

- [ ] "University of Moratuwa" and "UoM" resolve to the same recognised institution.

**R12-3 · Embedding stamp and mismatch** (REVIEW G32, Arch §13). Each collection stores the embedding model name and dimensions in its metadata; the ingestion worker and the workflow worker refuse to start when their configured model differs from the active collection's. Lands in commit 1.

- [ ] Starting a worker configured with a different embedding model exits with a clear error.

**R12-4 · Container and write access** (RULES rule 11, Arch §12 isolation layer 3). The ingestion worker is the only holder of the Qdrant write key; it gets its own `Dockerfile` and `deploy/compose/app.yml` entry on `core` and `egress`, consuming the bulk lane. Lands in commit 1.

**R12-5 · Prompt caching for chunk headers on both providers** (SPEC-10 R10-6). The whole policy document goes first in the chunk-context prompt, and the chunk last, so the document prefix is identical for every chunk. OpenAI (the primary) caches that prefix automatically. The Anthropic fallback needs the `cache_control` breakpoint the factory adds after the document. Log `cached` input tokens per document to confirm caching works. Lands in commit 3.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
