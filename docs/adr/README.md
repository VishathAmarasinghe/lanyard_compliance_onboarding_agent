# Architecture decision records

One file per decision, in the format of [`0000-template.md`](0000-template.md). A changed decision gets a new record that supersedes the old one; old records are never edited except to mark them superseded.

ADR-001 to ADR-030 are the decisions in `docs/architecture.md` §27. Their one-line summaries are below; the full records are written in SPEC-27. ADR-031 onwards are decisions made after the architecture was written.

| ADR | Decision | Rejected | Status | Record |
| --- | --- | --- | --- | --- |
| 001 | An agent inside a durable workflow | A pure workflow; a free-running agent | Accepted | SPEC-27 |
| 002 | Orchestration in code with LangGraph | A visual builder such as n8n | Accepted | SPEC-27 |
| 003 | Four process types split by trust and resource profile | A modular monolith; many microservices | Accepted | SPEC-27 |
| 004 | TypeScript for the API and web app, Python for workers | One language everywhere | Accepted | SPEC-27 |
| 005 | Scan first: quarantine, scan, clean, fail closed | Scanning as an agent tool | Accepted | SPEC-27 |
| 006 | RabbitMQ | Dramatiq, Redis streams, Kafka | Accepted | SPEC-27 |
| 007 | Separate lanes instead of message priority | Priority flags | Accepted | SPEC-27 |
| 008 | Transactional outbox and inbox | Publishing after commit | Accepted | SPEC-27 |
| 009 | Postgres as system of record with the LangGraph checkpointer | A separate workflow engine (Temporal) | Accepted | SPEC-27 |
| 010 | Qdrant with one collection per client | pgvector; JWT payload filters | Accepted | SPEC-27 |
| 011 | Hybrid retrieval, RRF, cross-encoder reranking, score threshold | Dense only | Accepted | SPEC-27 |
| 012 | Contextual chunk headers | Plain chunks | Accepted | SPEC-27 |
| 013 | OpenAI `text-embedding-3-large`; local `bge-reranker-v2-m3` | Local BGE-M3; a hosted reranker | Accepted; reranker part superseded by ADR-043 (int8 build) | SPEC-27 |
| 014 | Hosted LLMs from two providers, pinned snapshots | Self-hosted open-weight models | Accepted; providers named in ADR-032 | SPEC-27 |
| 015 | LangChain middleware for retry and fallback; no model gateway | A LiteLLM proxy | Accepted | SPEC-27 |
| 016 | Degraded mode: any fallback removes automatic Ready | Treating fallback output as equal | Accepted | SPEC-27 |
| 017 | A policy gate in code; the agent only proposes | The agent decides the route | Accepted | SPEC-27 |
| 018 | Actions run by the workflow through the outbox | Write tools in the agent | Accepted | SPEC-27 |
| 019 | Confidence computed from checks | The model's own confidence | Accepted | SPEC-27 |
| 020 | Prompts versioned in Langfuse, promoted only by CI, guarded by a watchdog | Prompts only in git; free label edits | Accepted | SPEC-27 |
| 021 | Self-hosted Langfuse | LangSmith; Phoenix | Accepted | SPEC-27 |
| 022 | OpenTelemetry GenAI conventions, version pinned | Vendor SDKs only | Accepted | SPEC-27 |
| 023 | SeaweedFS for object storage | MinIO | Accepted | SPEC-27 |
| 024 | Valkey for cache and rate limits | Redis | Accepted | SPEC-27 |
| 025 | Two VMs on Docker Compose, k3s and KEDA later | Kubernetes now | Accepted | SPEC-27 |
| 026 | Evaluation dataset in git, run as local data | Langfuse-hosted datasets only | Accepted | SPEC-27 |
| 027 | SHA-pinned actions and hash-locked dependencies | Tags and version ranges | Accepted | SPEC-27 |
| 028 | Simple login with Argon2id and sessions | An external identity provider | Accepted | SPEC-27 |
| 029 | Server-Sent Events for live updates | WebSockets | Accepted | SPEC-27 |
| 030 | Synthetic, watermarked data only | Real sample documents | Accepted | SPEC-27 |
| 031 | Gmail API with Pub/Sub notifications for intake; Gmail API for sending | A parse-webhook email provider | Accepted | [0031](0031-gmail-for-email-intake-and-sending.md) |
| 032 | OpenAI primary for every model role, Anthropic as the fallback | One provider; Anthropic primary | Accepted | [0032](0032-openai-primary-anthropic-fallback.md) |
| 033 | Google Sheets for Lumio's spreadsheet, XLSX for tests | A local file only | Accepted | [0033](0033-google-sheets-for-lumio.md) |
| 034 | PyMuPDF for candidate documents; a code classifier for text pages, the vision model for images | Docling and a model classifier for every page | Accepted | [0034](0034-pymupdf-reader-with-code-classifier.md) |
| 035 | Policy metadata from a control block in the document; each collection version holds every searchable version of a scope, with `valid_until` | Metadata typed on upload; one collection version per document | Accepted | [0035](0035-policy-ingestion-versions-and-metadata.md) |
| 036 | Retrieval fuses the client's and the shared collections in code with RRF; outages degrade (BM25 only, or no reranker), never guess | Qdrant's per-collection fusion merged by score | Accepted | [0036](0036-retrieval-fusion-across-collections.md) |
| 037 | The agent ends with a terminal `propose_route` tool (`tool_choice: auto`), checked by a citation guard and repaired once by the harness | Structured output through `response_format` | Accepted | [0037](0037-agent-ends-with-a-terminal-tool.md) |
| 038 | The gate decides, records, moves the case and writes its actions in one transaction; actions are claimed in `action_runs` before they run | State change and actions in later nodes; the inbox alone | Accepted | [0038](0038-exactly-once-actions-and-the-gate-transaction.md) |
| 039 | The API writes admin changes itself, with narrow grants, append-only versions and an audit entry in the same transaction | An admin command applied by a workflow consumer | Accepted | [0039](0039-api-admin-writes.md) |
| 040 | Request and reply over RabbitMQ (direct reply-to, short expiry, no retries) for the admin test search, policy activation and MCP discovery; only the API's broker-checked sender may activate | HTTP endpoints on workers; polling a request table | Accepted | [0040](0040-request-reply-over-rabbitmq.md) |
| 041 | A read-only Lanyard MCP server with its own role reading one client-scoped view, one client per token | Tools in the API as a user; the workflow role filtering in code | Accepted | [0041](0041-read-only-lanyard-mcp-server.md) |
| 042 | Deterministic custom evaluators are the only merge gates; DeepEval is the one library for judged metrics (report only); ranx, promptfoo and Langfuse keep their jobs | agentevals and Ragas beside DeepEval; no judge library | Accepted | [0042](0042-evaluation-tooling.md) |
| 043 | The int8 build of `bge-reranker-v2-m3` for reranking: the same ranking on the retrieval set, two to three times faster on CPU, less memory | The fp32 model with a longer timeout; an English-only small reranker | Accepted | [0043](0043-int8-reranker.md) |
| 044 | Virus signatures: a separate updater (the only ClamAV process with internet) records each successful check; up to 24 h signatures are trusted alone, up to 7 days only while the updater confirms nothing newer, never after; files wait out a scanner outage (24 h) instead of dead-lettering | One higher age limit; the scan worker asking the mirror itself | Accepted | [0044](0044-virus-signature-freshness.md) |
| 045 | The admin connects the mailbox from the app with Google OAuth (PKCE, single-use state); one refresh token, AES-256-GCM sealed in Postgres, used by the API to read and the action runner to send | Static credentials in the secret store; two consents for two tokens | Accepted | [0045](0045-mailbox-connection-from-the-app.md) |
| 046 | A live activity board from `activity` records written where the work happens, streamed over `/v1/stream`, visible by client; the Inbox gains "Newest first" and puts triage first | Cards from `case_events`; reading traces from Tempo or Langfuse | Accepted | [0046](0046-live-activity-board.md) |
| 047 | Matching by sender, roster import and forwards need an authenticated sender (DKIM or SPF aligned to `From`, public-suffix list); each person's documents in one email move to their own case after reading | Trusting `From`; the provider's DMARC result only; flagging several people for a person to split | Accepted | [0047](0047-sender-trust-and-one-case-per-person.md) |
| 048 | A read-only knowledge test agent: base `create_agent` on the case agent's model layer and middleware, three read-only tools, budgets, the case citation check; its own `WORKFLOW_ROLE=knowledge` process; steps in Postgres streamed to the asking user only; feedback as Langfuse scores and evaluation candidates | Deep Agents (adds write and planning tools); one model call over search results; an agent in the API | Accepted | [0048](0048-knowledge-test-agent.md) |
| 049 | Production starts from `seed --profile bootstrap` (tenant, client defaults, shared layers, two users); the demo profile refuses production; `purge_demo` removes the demo in one transaction, then Qdrant points by filter and stored files | Restoring an empty database; one seed with a switch | Accepted | [0049](0049-bootstrap-and-demo-profiles.md) |
| 052 | The case agent's reasoning: Responses API summaries for the agent role with `store=false` and encrypted reasoning; short notes at decision points and a self-check in a goal-and-habits prompt; every run's trail saved masked in `agent_run_events` (checklist worked out by code), a masked copy on the Langfuse generation span; shown to whoever may see the case in the case page's Agent steps tab and live on Live cards, an exception to ADR-0046's "no model output" for the trail only | Thoughts in the Live board's activity steps; relying on Langfuse or Tempo; a `think` tool; showing the hidden reasoning but keeping the scripted prompt | Accepted | [0052](0052-agent-reasoning-and-run-panel.md) |
