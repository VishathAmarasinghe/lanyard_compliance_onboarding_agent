# ADR-0035 · Policy ingestion: metadata from the document, whole-scope collection versions

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-27 | Vishath | — |

## Context and problem

Architecture §12 has each client's policies in a versioned collection behind an alias, with an effective date, version and active flag per document, and a contextual header per chunk with the document prompt-cached. It leaves open three things SPEC-12 had to settle: where a policy's version and effective date come from (`ingest.requested` carries only files), what a new collection version holds when one document of a client changes, and how the chunk-header prompt keeps the document prefix cacheable on both providers (R12-5).

## Decision drivers

- A rule with no effective date cannot be filtered by start date (§12 retrieval step 2); guessing one is worse than refusing.
- The same file must give the same registry row whether it arrives by upload or by `make ingest-demo`.
- A case that starts before a new policy version takes effect must still find the rule that applies to it.
- A search must see a complete collection or the previous one, never a half-built one.
- Prompt caching on OpenAI (automatic, prefix-based) and on the Anthropic fallback (explicit breakpoint), with document text treated only as data (rule 14).

## Considered options

1. Metadata on the upload request (title, version, date typed by the admin); one collection version per document; the document in the user message with a custom cache breakpoint.
2. Metadata read from a **document control block** in the policy itself; each collection version holds **every searchable version of the scope**, with `valid_until`; the document at the end of the **system message**, so the model layer's caching middleware puts the Anthropic breakpoint right after it.

## Decision

Option 2.

- **Document control block.** Every policy states `Version`, `Effective date`, and optionally `Document type`, `Country` and `Contract types` near its top; the title is the document's own title. A file without a version or a valid `YYYY-MM-DD` effective date is refused and marked `failed`; the other files of the upload still ingest. Real policies carry such a block, and it keeps `IngestRequested` unchanged.
- **Whole-scope versions.** A job builds `policies__<scope>__v<n+1>`: documents that stay are copied from the live collection with their vectors (no re-embedding), new ones are embedded and written, the point count is verified, then the registry update and the alias swap happen in one transaction (the swap is the last step before commit). Per title, versions are ordered by effective date; each is valid until the next one's date. A version whose `valid_until` has passed is dropped and marked inactive; a future-dated new version leaves the current one searchable until then. Two retired physical versions are kept for rollback. Builds of one alias are serialised by a Postgres advisory lock.
- **Caching.** The chunk-header system message is the fixed prompt followed by the whole document in `<document>` tags (tag lookalikes neutralised); the chunk is the last user message. The prefix is identical for every chunk of a document, so OpenAI caches it; `AnthropicPromptCachingMiddleware` tags the system message's last block, which is the document. The first chunk runs alone to write the cache, then the rest run in parallel. Cached input tokens are logged per document.

## Consequences

- **Good:** no contract or API change for policy metadata; uploads and the demo behave the same; effective-date filtering is exact across version changes; rollback is an alias move; isolation is enforced by binding each job to its own scope's alias and checking every payload's client before a write.
- **Bad:** a policy author must keep the control block; a malformed one fails the file rather than guessing. Rebuilding a scope copies all its points, which is cheap at policy scale (tens to hundreds of chunks) but would need incremental upserts at much larger scale. The document sits in the system role (as data, with the prompt saying so); a provider-neutral per-block breakpoint would avoid that but LangChain's OpenAI client does not accept one.

## Confirmation

- `services/ingestion/tests/test_ingestion_integration.py`: re-ingesting builds version 2 and moves the alias; every point validates as `PolicyChunkPayload`; a Lumio job cannot write to Northbank's collection; a future version keeps the current one searchable.
- `services/ingestion/tests/test_ingestion_context.py`: the OpenAI request prefix is identical across chunks; the Anthropic request has `cache_control` on the block that ends with `</document>`.
- `services/ingestion/tests/test_ingestion_plan.py`: the version plan.

## Links

- `docs/architecture.md` §12, §13
- `docs/specs/phase-2-intelligence/SPEC-12-knowledge-ingestion.md` (R12-1, R12-3, R12-5)
- ADR-010, ADR-012, ADR-032
