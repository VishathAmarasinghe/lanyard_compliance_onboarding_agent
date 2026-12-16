# SPEC-12 · Knowledge ingestion

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 2 · Intelligence | Done | Full · Must (scope A2, A3, A5) |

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

- [x] Re-ingesting a policy builds version 2 and moves the alias in one step.
- [x] Every point carries the full payload.
- [x] A job for one client cannot write to another client's collection.

## Agent notes

Qdrant removed JWT payload filters in 1.16; isolation is a collection per client. Check the current Qdrant Query API docs for sparse vectors and the IDF modifier.

## Review additions

**R12-1 · What the synthetic policies must say** (PRD clients table, Act 1, Act 2, scope "Four kinds of configuration"). The demo decisions depend on these clauses existing, with numbered sections so citations are exact.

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

- [x] Each clause above is a separate, citable chunk with its section number in the payload.

**R12-2 · Reference data** (REVIEW G15, scope A5). Add `data/reference/universities.yaml` (canonical name, alternative names and abbreviations, country, recognised flag) and `data/reference/lk-bank-branches.csv` (bank, branch, code; used by the rehearsed backup tool). `entities__institutions` is built from the universities file; `check_university` (SPEC-14) reads the same file by exact or alias match.

- [x] "University of Moratuwa" and "UoM" resolve to the same recognised institution.

**R12-3 · Embedding stamp and mismatch** (REVIEW G32, Arch §13). Each collection stores the embedding model name and dimensions in its metadata; the ingestion worker and the workflow worker refuse to start when their configured model differs from the active collection's.

- [x] Starting a worker configured with a different embedding model exits with a clear error.

**R12-4 · Container and write access** (RULES rule 11, Arch §12 isolation layer 3). The ingestion worker is the only holder of the Qdrant write key; it gets its own `Dockerfile` and `deploy/compose/app.yml` entry on `core` and `egress`, consuming the bulk lane.

**R12-5 · Prompt caching for chunk headers on both providers** (SPEC-10 R10-6). The whole policy document goes first in the chunk-context prompt, and the chunk last, so the document prefix is identical for every chunk. OpenAI (the primary) caches that prefix automatically. The Anthropic fallback needs the `cache_control` breakpoint the factory adds after the document. Log `cached` input tokens per document to confirm caching works.

## Decisions log

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Where do a policy's title, version and effective date come from? `ingest.requested` carries only files, and the API cannot write `knowledge_documents` | From a document control block in the policy (`Version`, `Effective date`, optional `Document type`, `Country`, `Contract types`); the title is the document's own title. A file without a version or a valid date is refused and marked `failed`; the upload's other files still ingest (ADR-0035) | Agent |
| 2026-11-27 | What does a new collection version hold when one document changes? | Every searchable version of the scope: staying documents are copied with their vectors, new ones embedded; per title each version is valid until the next one's effective date (`valid_until` in the payload); versions whose `valid_until` has passed are dropped and marked inactive. Re-sending the same version replaces its chunks. Builds of one alias are serialised by a Postgres advisory lock; two retired versions are kept for rollback (ADR-0035) | Agent |
| 2026-11-27 | How is the document prefix cached on both providers (R12-5)? | The system message is the fixed prompt then the whole document in `<document>` tags; the chunk is the last user message. OpenAI caches the identical prefix; `AnthropicPromptCachingMiddleware` tags the system message's last block, the document. The first chunk runs alone to write the cache. LangChain's OpenAI client does not accept a per-block `cache_control`, so a user-message breakpoint was not an option (ADR-0035) | Agent |
| 2026-11-27 | Where do the payload shapes live? | `lanyard_contracts.knowledge`: `PolicyChunkPayload`, `EntityPayload`, `University`/`UniversityList` (rule 4: ingestion writes them, SPEC-13 and SPEC-14 read them) | Agent |
| 2026-11-27 | Where does the embedding-stamp check live, given both workers need it (R12-3)? | `py_common.vectors.verify_embedding_stamps`, with `qdrant_client("read"/"write")`; py-common gains `qdrant-client`. The ingestion worker checks with the write key, the workflow worker with the read-only key; both exit with code 3 and the two stamps in the message. An unreachable Qdrant does not stop the workflow worker (retrieval degrades on its own) | Agent |
| 2026-11-27 | Docling needs PyTorch; the default Linux wheel brings several GB of CUDA libraries | `torch` and `torchvision` from PyTorch's CPU-only index on Linux (an explicit `pytorch-cpu` index in the root `pyproject.toml`, sourced in `services/ingestion`); macOS keeps PyPI wheels. Docling's layout and TableFormer models and the FastEmbed BM25 files are baked into the image; it runs with `HF_HUB_OFFLINE=1` | Agent |
| 2026-11-27 | Token counting for the chunk cap | About four characters per token, the model layer's own estimate. A real tokenizer (tiktoken) downloads its encodings at run time, and the cap only needs to keep chunks well inside the embedding and header limits | Agent |
| 2026-11-27 | PDF headings: Docling gives every heading level 1, and labels the title as a section header | Section depth comes from the heading's number (`2.1` is under `2.`); unnumbered headings use Docling's level. An unnumbered heading that opens the document is its title. A heading with no text of its own produces no chunk but stays in its children's section path | Agent |
| 2026-11-27 | A scope such as `lumio__v2` passes the slug pattern but `policies__lumio__v2` would name another alias's version | Scopes with `__` are refused before any collection is touched | Agent |
| 2026-11-27 | Markdown policy uploads: the scan worker's allow-list has no Markdown type | The ingestion worker accepts Markdown when the scan reports UTF-8 text (`text/plain`, `text/csv`, `text/markdown`) and the name ends in `.md`. Allowing `.md` through the scan path is a change to SPEC-07's allow-list, left to SPEC-20 (the knowledge upload screen); the demo policies use `make ingest-demo` | Agent |
| 2026-11-27 | "Consuming the bulk lane" (R12-4) | The worker consumes its own queue, `ingest.requested`, and its model and embedding calls never use `urgent_priority`, so they spend only the non-reserved share of the shared rate limit, like the bulk lane | Agent |
| 2026-11-29 | The demo policies had no original file to open (SPEC-20 policy viewer) | `lanyard_ingestion demo --store-originals` puts each `data/policies` file in the clean bucket at `<tenant>/policies-demo/<scope>/<file>` and records `clean_key` in the registry. It writes with the S3 admin identity, because the ingestion identity may only read the clean bucket and the demo files never went through the scan path. `make ingest-demo` and the production `ingest-demo` job pass the flag | Agent (user asked) |
| 2026-12-13 | Production dry run: the 37-page LK Shop and Office Act (about 25,500 tokens, ~100 chunks) failed four times and was dead-lettered. Every chunk-header call sent the whole document, about 2.5 million tokens a try, more than the shared limiter lets ingestion spend before its 30-second wait limit (`RateLimitWaitExceeded`); the Anthropic fallback had no key in production; a failed header call left the others calling the model (calls ran two minutes after the dead letter; 386 calls, 9.8 million input tokens in all); the version stayed `ingesting` for ever | (A) A document over `INGESTION_HEADER_WINDOW_TOKENS` (8,000) is sent in parts: consecutive chunks grouped up to the window, each group with the document's outline (every section path, at most 1,500 tokens) and its own text, tagged `part="n of m"`; each part's calls share one cached prefix. The Act drops from ~29,000 to ~10,000 tokens a call. The prompt is unchanged (its "whole document" wording is a follow-up with a prompt release); the evaluation's policies are all under 500 tokens, so its scores cannot move. (B) `py_common.llm.patient(max_wait_s)` (SPEC-10 paths), a context like `urgent_priority`: header calls wait up to `INGESTION_HEADER_MAX_WAIT_S` (900 s) for room instead of failing; the urgent reserve still protects live cases. (C) The header calls of a part run through `_all_or_none`: on the first failure the others are cancelled and awaited before the error goes up. (D) `py_common.messaging.consumer.gives_up` (SPEC-04 paths) is the consumer's own dead-letter rule, now shared; on that failure the worker marks the upload's versions still `ingesting` (never a live one) `failed` and records an `ingest_failure_reason` on its files, in its own transaction. (E) The missing `ANTHROPIC_API_KEY` is the owner's to add to SOPS | Agent (user asked) |
| 2026-12-13 | Production dry run on the shared VPS: a 7-page PDF showed "Scanning" for its whole 5½-minute ingestion; a 65-page PDF (LK PDPA) read for 20 minutes and was then refused for having no version or effective date; the first upload after a start waited ~70 s for Docling to import (43.6 s measured) and load its models; Docling read 7–15 s a page on 2 shared CPUs; a long PDF could pass RabbitMQ's 30-minute acknowledgement timeout and be redelivered | (1) `IngestWorker` takes the `Database` and writes the scan verdicts in a short transaction of its own, committed before the job, not in the consumer's transaction (which commits only when the handler returns); the list shows "Ingesting" during the job, and a redelivery rewrites the same values. (2) Before Docling, a PDF's text layer (first 10 pages, pypdfium2, now a direct dependency) is checked: with no version or date typed in the form and no word "version" or "effective" in it, the file is refused at once with the same message `read_control` gives. Every way `read_control` finds them needs those words, so the check never refuses a file the parse would accept; it ran in 2–63 ms on the dry-run PDFs. Word and Markdown skip it. (3) `INGESTION_DOCLING_TABLE_MODE`, default `fast`: on the VPS the 7-page PDF read in 70 s instead of 108 s, with the same 13 tables and 211 cells; `accurate` stays available. (4) The worker loads Docling and its PDF models before it consumes (`DoclingParser.warm`, logged as "docling ready"); the health check reads the heartbeat, which keeps beating meanwhile. (5) `deploy/rabbitmq` (SPEC-02 paths): a `consumer-timeout` policy of 90 minutes on `ingest.requested` only, a policy rather than a queue argument so the existing queue takes it in place. Giving the worker more CPUs did not help (4 CPUs were no faster on the loaded host); a much faster path for long PDFs (text layer, Docling only for table pages) or a dedicated host is a separate decision | Agent (user asked) |
| 2026-11-29 | A policy file refused by the scan, or one that passed but failed before a version row existed (no control block, unreadable), stayed `pending`/"Ingesting" forever: nothing wrote a policy upload's verdicts | `ingest.requested` carries `refused` beside `files` (at least one of the two; SPEC-01 contract). The handler records every verdict on `upload_files` in the consumer's transaction (`registry.record_scan_verdict`), returns when nothing passed, and records `ingest_failure_reason` for files refused before registration (`registry.record_ingest_failure`). Migration 0016 (SPEC-03 paths) adds the column (at most 500 characters), a column-level `GRANT UPDATE` of the scan-result columns to `lanyard_ingestion`, and a RESTRICTIVE policy limiting those updates to policy uploads. The knowledge list (SPEC-20) shows "waiting for the scan", "being indexed", "refused by the scan: <reason>" or "could not be read: <reason>". Old stuck rows are not repaired by the migration | Agent (user asked) |
