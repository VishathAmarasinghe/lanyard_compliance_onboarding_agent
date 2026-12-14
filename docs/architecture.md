# Lanyard — Architecture

Nov 27, 2026 · @Vishath

## Summary

Lanyard is a durable case workflow with an AI agent inside it: the workflow owns time, people and actions, the agent owns judgement, and code has the final say on every route.

Lanyard is the onboarding compliance agent for staffing agencies. A candidate or coordinator emails documents; Lanyard scans every file, extracts the data to JSON with evidence, checks it against the client's rules through retrieval, and routes the case to Ready, Waiting on candidate, Needs review or Client sign-off. Uncertain results always go to a person.

This document is the build baseline. Where the PRD or the scope document disagrees with it, this document wins; both were written before the decisions on Qdrant, the TypeScript API and scan-first ordering. Changes after today go through a new decision record (section 27).

| Area | Decision |
| --- | --- |
| Shape | Durable case workflow outside, agent run inside, both in LangGraph |
| Processes | TypeScript API, Python scan worker, Python workflow + agent worker, Python ingestion worker, Next.js web app |
| File safety | Scan first: quarantine bucket, isolated scanner, clean bucket, fail closed |
| Messaging | RabbitMQ with urgent, normal and bulk lanes, dead letters and an outbox |
| Data | Postgres for cases, checkpoints and audit; Qdrant for knowledge; SeaweedFS for files; Valkey for cache |
| Retrieval | Hybrid dense + BM25, fused with RRF, reranked by a cross-encoder, with a "no rule found" threshold |
| Models | Two providers; retry, then fall back, then park the case; a fallback answer never auto-approves |
| Prompts | Versioned in Langfuse, released only through an evaluation gate |
| Humans | Case-level pauses for review and sign-off; action-level approval for outbound actions |
| Operations | OpenTelemetry to Langfuse and Grafana; GitHub Actions; two VMs on Docker Compose |

How to read it: sections 2 to 4 say what and why; 5 to 10 how it runs; 11 to 15 the AI design; 16 to 19 data, interfaces and extension; 20 to 25 how it is secured, operated and tested; 26 to 28 engineering practice, decisions and open questions.

Related: [Lanyard — Product Requirements](https://claude.ai/artifact/38BeRK9mBacXJ5Do44ozho) · [Lanyard — Build Scope](https://claude.ai/artifact/13LAshBUHp2Yn2q2R8ZJu6)

## Context and scope

Lanyard serves one fictional agency, TalentBridge (Colombo and London), which places contractors at three clients whose rules differ in strictness. The same document can be fine for one client and not enough for another, and that difference is what the architecture is built around.

Rules stack in three layers: country law, then the agency standard, then client additions. A higher layer can add requirements, never remove them. In the UK the stakes are concrete: an employer can face a civil penalty of up to £60,000 for each illegal worker.

| Client | Location | Strictness | Automatic approval | Rules added on top | Hand-off when Ready |
| --- | --- | --- | --- | --- | --- |
| Lumio | Colombo | Light | Allowed | Agency standard only | Spreadsheet row + Slack message |
| Orbit Telecom | Colombo | Medium | Allowed; items may stay pending until day 14 | Police clearance under 6 months old, client NDA | Ticket through an MCP server |
| Northbank Financial | London | Strict | Never | Right-to-work check, background-check consent, degree verification, client HR sign-off | Secure email |

The demo walks through three acts and one bad day:

1. **Act 1.** Kasun's PDF reaches Ready for Lumio; the same PDF for Northbank goes to Needs review.
2. **Act 2.** Priya sends phone photos for Northbank. Her BRP is not accepted (a share code is needed; BRPs have not been acceptable since April 2022), the consent form is missing, and she starts Monday, so the case is urgent.
3. **Act 3.** Orbit sends a CSV of 25 contractors, which runs through the bulk lane.
4. **Bad day.** The EICAR test file, a corrupt PDF, an unsupported format and a document with hidden instructions, each handled safely.
5. **Live extension.** A new tool, `check_public_holiday` (Poya days), is added and used in one run.

**In scope:** email intake, virus scanning, extraction, retrieval over client policies, routing, human review, client sign-off, admin configuration (clients, rules, knowledge, tools, MCP connections), evaluation, observability and deployment.

**Out of scope:** candidate screening or ranking, legal decisions, document forensics, payroll, and any real person's documents. All demo data is synthetic and watermarked "SPECIMEN – SYNTHETIC".

## Architecture principles and quality goals

Eight principles settle every trade-off in this document, and each quality goal has a target that a test or a dashboard checks.

1. **The model proposes, code decides.** The policy gate can make a route safer, never riskier.
2. **Least agency that works.** The workflow handles time, people and actions; the agent is used only where judgement is needed.
3. **Scan before anything reads a file.** Any scanner failure means the file is rejected, not passed.
4. **Rules live in data.** Client rules sit in policy documents and settings, never in prompts or code, so a new client is configuration plus documents.
5. **Every outbound action is idempotent,** and anything irreversible or sent outside TalentBridge is approved by a person.
6. **Everything is versioned:** model snapshot, prompt, tool, index, policy and dataset, recorded on every case.
7. **Everything is traced,** with identity numbers and other personal data masked before it leaves the service.
8. **Open standards at the seams:** OpenTelemetry, MCP, JSON Schema, the S3 API and AMQP, so any part can be replaced.

| Quality | Target | Checked by |
| --- | --- | --- |
| Correctness | 0 wrong-Ready decisions on the evaluation set | CI evaluation gate |
| Explainability | Every route carries reasons, and every reason cites retrieved text or a code check | Citation verifier on every run |
| File safety | No infected file ever reaches the clean bucket | EICAR test in CI and in the demo |
| Reliability | No case is lost: every message ends as done or dead-lettered, never silently dropped | Dead-letter alerts, queue-age alerts |
| Tenant isolation | No retrieval or read ever crosses clients | Isolation tests in CI |
| Extensibility | A new client needs no code change; a new tool is one module plus a registry entry and tests | The live extension in the demo |
| Scalability | Throughput grows with worker count; urgent cases skip the queue | Load test with a scripted fake LLM |
| Cost | Every run has step, token and time budgets; cost per case is on a dashboard | Budget middleware, Langfuse cost tracking |

## System context

Five kinds of people and seven outside systems touch Lanyard. People come in through the web app or email; everything outside is reached through a typed tool, never directly by the model.

&#91;embedded content: system context · 5 kinds of people, 7 outside systems\]

People use the web app or email; Lanyard reaches every outside system through a typed tool or a workflow action, never directly from the model.

| Actor | What they do | How they reach Lanyard |
| --- | --- | --- |
| Candidate | Sends documents, answers follow-up requests | Email only, no account |
| Coordinator (Dilini) | Works the review inbox, approves outbound emails, chases candidates | Web app |
| Compliance lead | Owns rules and policy documents, handles escalations | Web app |
| Client HR | Signs off cases for clients that require it (Northbank) | Signed, expiring sign-off link |
| Admin | Configures clients, tools, MCP connections and users | Web app |

| Outside system | Direction | Used for |
| --- | --- | --- |
| Email provider | In and out | Inbound-parse webhook with attachments; sending approved emails |
| LLM providers (primary and fallback) | Out | Agent reasoning, document reading, drafting |
| OpenAI embeddings API | Out | Dense vectors for policy chunks and queries |
| Client systems over MCP | Out | Orbit's ticketing system; any client that exposes an MCP server |
| Slack | Out | Notifications to coordinators and Lumio |
| Spreadsheet (Lumio) | Out | One row per Ready placement |
| Public-holiday calendar | Out | Data behind `check_public_holiday` (Sri Lankan Poya and public holidays) |

## High-level architecture

Every file is scanned before anything reads it. Clean files start or update a case in the durable workflow, and the workflow calls the agent only inside its Checking step.

&#91;embedded content: main architecture · scan-first path, four processes, data stores\]

Files move from quarantine through the isolated scanner to the clean bucket; only then does a message start the workflow, which runs the agent inside its Checking step.

**Two layers.**

- **Case workflow (outer).** A LangGraph graph with a Postgres checkpointer. It owns the seven case states, timers, waiting for people, the policy gate and every outbound action, each exactly once.
- **Agent run (inner).** A LangGraph agent built with LangChain v1 `create_agent` and middleware. It plans, calls tools, reads the results and ends by calling `propose_route(route, reasons, actions)`. It cannot change state or act on the outside world by itself.

The workflow owns time and people; the agent owns judgement. A case can wait three days for a candidate without an agent running, and an agent run never lasts longer than its budget.

**Process types.** Services are split by trust level and resource profile, not by feature:

| Process | Language | Role | Why it is separate | Scales by |
| --- | --- | --- | --- | --- |
| API service | TypeScript (Fastify, Zod) | The edge: webhooks, uploads, login, reads for the UI; publishes commands | Faces the internet; holds no case logic | Replicas behind Caddy (2 to start) |
| Scan worker | Python | Virus scan, true file type, archive limits, macro checks, image normalisation | Touches untrusted bytes; runs with no internet and no database | Queue depth |
| Workflow + agent worker | Python | Case graph, agent, tools, MCP client, policy gate | Workflow and agent share state and transactions | Queue depth per lane |
| Ingestion worker | Python | Parse, chunk, contextualise, embed and index policy documents | Heavy and bursty; must not slow live cases | Queue depth (bulk lane) |
| Web app | TypeScript (Next.js, shadcn/ui) | Inbox, case review, admin screens | Different release rhythm; no secrets beyond the session | Replicas |

**Path of a file.** The email webhook lands at the API, which stores the raw files in the quarantine bucket and writes `scan.requested` to its outbox in one transaction. The scan worker reads from quarantine and writes clean files to the clean bucket, or leaves them in quarantine and raises an alert. On `scan.passed`, the workflow worker starts or resumes the case.

## Technology stack

The stack is TypeScript at the edge and in the browser, Python wherever AI or file handling happens, and open-source infrastructure throughout; only the LLM and embedding models are hosted services.

| Layer | Choice | Licence | Why |
| --- | --- | --- | --- |
| Web app | Next.js (App Router), TypeScript, shadcn/ui on Radix and Tailwind, TanStack Query, React Hook Form + Zod | MIT | Accessible components we own as source; one language with the API; typed forms from shared schemas |
| API | Node.js, Fastify, Zod, Kysely | MIT | Fast, schema-first routes; query builder over Postgres views |
| Login | Email and password (Argon2id), httpOnly session cookie, sessions in Postgres, four roles | — | Simple by scope decision; no external identity provider for the demo |
| Workers | Python 3.12, uv, Pydantic v2 | PSF, MIT | The AI and document libraries live in Python |
| Orchestration | LangGraph + LangChain v1 (`create_agent`, middleware), Postgres checkpointer | MIT | Durable graphs, interrupts for people, built-in retry, fallback, limits and approval middleware |
| LLMs | Two hosted providers through LangChain provider packages, pinned dated snapshots | Commercial | Best quality; no GPU to run; fallback across providers |
| Embeddings | OpenAI `text-embedding-3-large` | Commercial | Strong multilingual retrieval; tiny corpus, so cost is trivial |
| Reranker | `bge-reranker-v2-m3` (int8 build), run locally on CPU | Apache 2.0 | No third vendor; the int8 build ranks our set exactly as the full model, two to three times faster (ADR-0043) |
| Sparse vectors | FastEmbed `Qdrant/bm25` | Apache 2.0 | Exact-term matching for clause numbers, document names and codes |
| Document parsing | Docling, PyMuPDF, pillow-heif, python-magic, oletools | MIT, AGPL-3.0, BSD | Layout-aware PDF parsing; HEIC photos; true file type; macro detection |
| Virus scanning | ClamAV daemon + freshclam | GPL-2.0 | Standard, scriptable, updatable signatures |
| Relational database | PostgreSQL | PostgreSQL | Cases, checkpoints, audit, settings; row-level security |
| Vector database | Qdrant | Apache 2.0 | Named dense + sparse vectors, Query API with fusion, payload filters, aliases |
| Queue | RabbitMQ | MPL 2.0 | Language-neutral AMQP, lanes, dead letters, priorities |
| Object storage | SeaweedFS (S3 API) | Apache 2.0 | MinIO's community edition is archived; S3 API keeps the swap a config change |
| Cache and rate limits | Valkey | BSD-3 | Drop-in Redis protocol, permissive licence |
| Name matching | RapidFuzz | MIT | Fast fuzzy matching for names across documents |
| Tool protocol | MCP Python SDK | MIT | Client systems plug in as MCP servers; our tools can be exposed the same way |
| Observability | OpenTelemetry, Langfuse (self-hosted), Prometheus, Grafana, Tempo, Loki | Apache 2.0, MIT, AGPL-3.0 | One trace per case; agent view and system view, all self-hosted |
| Evaluation | pytest and custom evaluators, ranx, DeepEval, promptfoo, Locust | MIT, Apache 2.0 | Deterministic gates for fields, routes and paths; retrieval metrics; judged faithfulness (report only); attacks and load (ADR-0042) |
| Testing | Testcontainers, Schemathesis, Playwright, Vitest | MIT, Apache 2.0 | Real dependencies in tests; API fuzzing; browser tests |
| Edge and TLS | Caddy | Apache 2.0 | Automatic HTTPS, simple reverse proxy |
| CI/CD | GitHub Actions, GHCR, gitleaks, Trivy, pip-audit, npm audit, Bandit | — | Every action pinned to a commit SHA |
| Contracts | Pydantic models → JSON Schema → generated TypeScript types and Zod | — | One source of truth for every message and API shape |

## Services and boundaries

Each service owns one kind of data and one kind of risk. Services talk through RabbitMQ commands and events; the only direct HTTP calls are browser to API and workers to the local model server.

| Service | Owns | Reads | Writes | Must never |
| --- | --- | --- | --- | --- |
| API service | Users, sessions, upload records, its outbox | Read-model views in Postgres; signed URLs to clean files | Quarantine bucket, its own tables, commands to RabbitMQ | Hold case logic, call an LLM, open a file's contents |
| Scan worker | Scan results | Quarantine bucket | Clean bucket; `scan.passed` and `scan.failed` events | Reach the internet or the database; pass a file when any check errors |
| Workflow + agent worker | Cases, case events, checkpoints, audit log, its outbox | Clean bucket, Qdrant, Postgres | Case tables; actions through the outbox | Read the quarantine bucket, write to Qdrant, skip the policy gate |
| Ingestion worker | Knowledge documents, chunks, index versions | Clean bucket (policy files after their scan), document registry | Qdrant collections, document registry | Touch cases; write to a collection other than its job's client |
| Model server | Loaded reranker model | Requests from workers | Scores | Be reachable from outside the core network |
| Web app | Nothing; stateless | The API only | Nothing directly | Hold secrets or reach a worker or database |

Database rules:

- Python owns every migration (Alembic). The TypeScript API reads through Postgres views and writes only users, sessions and upload records.
- Every table with tenant data has a `tenant_id` column with row-level security, set per transaction from the authenticated context.
- A service reaches a store only with its own credentials, scoped to what this table allows.

## Case workflow

A case moves through seven states. Only the workflow changes state, and only after the policy gate has checked the agent's proposal; the gate can downgrade a route but never upgrade it.

&#91;embedded content: case states · 7 states, 1 gate\]

Every proposal passes the gate, which sends it to one of four outcomes; Ready moves to Closed when the placement starts, and any case can be closed if the candidate withdraws.

| State | Meaning | Who acts | Leaves when |
| --- | --- | --- | --- |
| Received | Files passed the scan; the case is created or matched | Workflow | At once, to Checking |
| Checking | An agent run is in progress | Agent, within its budget | The gate accepts or downgrades the proposal |
| Waiting on candidate | Something is missing or not accepted; a request was sent | Candidate; reminder timers | New files arrive (to Checking) or the chase limit is reached (to Needs review) |
| Needs review | A person must decide | Coordinator or compliance lead | Approve (to Ready or Client sign-off), ask for more (to Waiting), reject (to Closed) |
| Client sign-off | The client must approve | Client HR, through a signed link | Approve (to Ready); reject (to Needs review) |
| Ready | Every required item is verified; hand-off actions run | Workflow | Placement starts (to Closed) |
| Closed | Finished, withdrawn or rejected; read-only | Nobody | An admin reopens it, which returns it to Checking |

**Policy gate.** Plain code, run on every proposal:

1. The route must be allowed from the current state.
2. Ready requires all of these: every required item for the client's rule set is satisfied with evidence; every reason cites retrieved text or a code check; the required tools were called; no required field is under its confidence threshold; the client allows automatic approval; the run was not in degraded mode; the client's automation switch is on.
3. If any condition fails, Ready becomes Client sign-off (when the client requires it and everything else passed) or Needs review, with the failed conditions as reasons.
4. A clear rule failure (expired document, a document type the client does not accept) becomes Waiting on candidate with a drafted request.
5. Proposed actions are filtered by each tool's risk level: low-risk actions run, high-risk actions wait for approval.

**Timers.** Each client has settings for the reminder interval, the chase limit and the review time limit; urgent cases use shorter limits. A case is urgent when the start date is within the client's urgent window, counted in working days with `check_public_holiday`. Timers are scheduled jobs that resume the case's thread, so no process sleeps while a case waits.

**Exactly-once actions.** The workflow never calls the outside world from a node that might re-run. It writes each action to its outbox with an idempotency key (`case_id`, action type, case version); the action runner sends it and stores the external ID, so a retry can never send twice.

**One run per case.** A per-case lock allows a single agent run at a time. Files that arrive during a run are recorded and trigger one more Checking pass when the run ends.

## Agent design

The agent is one LangGraph agent with a typed tool registry, a fixed middleware stack and hard budgets. It reads, checks and proposes; it never changes a case or acts on the outside world by itself.

&#91;embedded content: agent loop · model, tools, proposal, checks, gate\]

The model plans and calls typed tools inside the middleware's budgets; its proposal is checked for schema and citations, then the gate decides and the workflow changes state. Reaching a budget ends the run in Needs review.

**What the harness does around the model.**

- Builds the starting context: case summary, the client's profile, the required items for that client, files received.
- Injects `client_id` and `case_id` into every tool call on the server side. No tool takes the client as an argument, so the model cannot ask for another client's data.
- Enforces budgets, records the trace, checks every citation and validates the final proposal against its schema.
- Virus scanning is not a tool; files reach the agent only after the scan.

**Other agents on the same model layer.** The knowledge test agent (SPEC-31, ADR-0048) and the case copilot (SPEC-35, ADR-0054) are base LangChain agents in the `WORKFLOW_ROLE=knowledge` process, with the same middleware budgets and fallback. Neither has a tool that changes anything: the copilot's `propose_*` tools store cards that only a person's Confirm can run, through the API's own handlers (human-in-the-loop section). The case scope reaches the copilot's tools through LangChain's runtime context, never as a model argument.

**Tool registry.** Every tool is declared once with: name, description (a prompt, versioned), input and output schemas (Pydantic), risk level, approval rule, timeout, retry policy, the clients it is enabled for, and a version.

| Tool | Kind | What it does |
| --- | --- | --- |
| `list_attachments` | Read | Files on the case, with type, page count and scan result |
| `read_document` | Read (model) | An extractor model behind a tool: one document in, typed JSON with evidence out; runs in parallel; has no tools of its own |
| `search_policy` | Read (retrieval) | Hybrid search over the client's and shared policies; returns cited chunks or "no rule found" |
| `get_client_rules` | Read | The structured rule set and required items for the client |
| `find_past_placement` | Read | Exact-key lookup of earlier placements in Postgres |
| `resolve_client`, `resolve_institution` | Read (retrieval) | Matches names to known clients and universities |
| `check_university` | Read | Checks an institution against the recognised list |
| `validate_nic` | Code check | Sri Lankan NIC format and date-of-birth consistency |
| `check_passport_mrz` | Code check | MRZ check digits and field consistency |
| `compare_names` | Code check | Fuzzy name match across documents (RapidFuzz) |
| `check_dates` | Code check | Expiry, issue age (for example police clearance under 6 months) |
| `check_public_holiday` | Read | Working days around a start date (the live extension) |
| `draft_email` | Draft | Writes a draft only; sending is an action that needs approval |
| `request_human_review` | Signal | Adds a reason that forces review |
| `propose_route` | Terminal | Ends the run with the structured proposal |

Actions such as `save_record`, `send_email`, `notify_slack`, `append_sheet_row` and `update_client_system` (MCP) are not agent tools. The agent names them in its proposal and the workflow runs them after the gate.

**Middleware stack** (LangChain v1, in order):

| Middleware | Setting |
| --- | --- |
| `ModelCallLimitMiddleware` | `run_limit` per run, `exit_behavior='end'`; hitting it escalates with reason "budget" |
| `ToolCallLimitMiddleware` | A global `run_limit`, plus a tighter one on `read_document` |
| `ModelRetryMiddleware` | Transient errors only, exponential backoff with jitter |
| `ModelFallbackMiddleware` | Primary model, then the fallback model; marks the run as degraded |
| `ToolErrorMiddleware` | Tool exceptions become messages the model can act on |
| `ToolRetryMiddleware` | Scoped to read-only tools |
| `ContextEditingMiddleware` | Clears older tool outputs on long runs |
| `HumanInTheLoopMiddleware` | Every tool set to `False`: no write tool reaches the agent. MCP write tools run only as mapped actions through the outbox (ADR-0051) |
| Our own: tenant context, degraded-mode flag, citation guard | Inject IDs; record fallback use; reject reasons that cite nothing retrieved |

Starting budgets live in config and are tuned from evaluation runs: a cap on model calls, tool calls, wall-clock time and cost per run.

**The proposal contract.**

```python
class Reason(BaseModel):
    code: str                     # e.g. "DOC_NOT_ACCEPTED"
    text: str                     # plain words for the reviewer
    citations: list[str]          # chunk IDs or check IDs; at least one

class ItemStatus(BaseModel):
    requirement_id: str
    status: Literal["satisfied", "missing", "not_accepted", "uncertain"]
    evidence: list[Evidence]

class ProposedRoute(BaseModel):
    route: Literal["ready", "waiting_on_candidate", "needs_review", "client_signoff"]
    items: list[ItemStatus]
    reasons: list[Reason]
    actions: list[ProposedAction] # types only; the harness adds idempotency keys
```

## End-to-end data flows

Five flows cover everything a file or a decision goes through. Each step names the message that carries it, so any step can be retried or replayed on its own.

&#91;embedded content: intake sequence · webhook to Checking, with the failure path\]

The scanner is the only reader of quarantine; a failed file never reaches the clean bucket, and the workflow sees a file only after `scan.passed`.

**Flow 1: email intake and scan.**

1. The email provider posts the parsed email to `POST /webhooks/email`. The API checks the signature (HMAC with a replay window) and drops duplicates by `Message-ID`.
2. In one transaction, the API stores every attachment and pasted image in the quarantine bucket under `quarantine/{tenant}/{upload_id}/{sha256}`, records the upload, and writes `scan.requested` to its outbox. It answers 202.
3. The outbox relay publishes `scan.requested`. Links to file-sharing sites are never fetched (that would let an email make our servers call any address); the case asks the candidate to attach the file instead.
4. The scan worker checks the true file type against an allow-list, size limits and archive limits (depth, file count, expansion ratio). It unpacks archives in its sandbox, scans each file with ClamAV, and checks Office files for macros and PDFs for JavaScript and embedded files. Photos are converted from HEIC, re-encoded and stripped of metadata.
5. A clean copy goes to the clean bucket with `scan.passed`; a failure stays in quarantine with `scan.failed` and its reason (infected, encrypted, unsupported, too large, corrupt). If the scanner itself errors, the job retries and then dead-letters. It never passes.
6. When every file in the upload is settled, the workflow worker matches the email to a case: the thread headers first, then a case reference in the subject, then sender, candidate and client. No confident match means a new case marked for triage in Needs review.

**Flow 2: case processing.** Received moves to Checking. The agent reads each file in parallel with `read_document`, runs the code checks, calls `search_policy` for each required item and ends with `propose_route`. The gate decides the route, the state changes, and actions go to the outbox in the same transaction.

**Flow 3: human review.** The case appears in the review inbox, sorted by urgency and time left. The reviewer decides each reason in the review packet. The decision goes through the API as `case.review_decided`, and the workflow resumes its paused thread with that decision. Every correction is stored as a Langfuse score and a dataset candidate.

**Flow 4: client sign-off.** The workflow creates a signed, single-use, expiring link and sends an approved email to the client's HR contact. The sign-off page shows only the summary and the documents that client may see. Approve or reject comes back as `case.signoff_decided` and resumes the case.

**Flow 5: bulk roster (Act 3).** A CSV attachment passes the scan like any file. The workflow validates each row against the roster schema, creates a batch record and one child case per valid row on the bulk lane, and lists invalid rows with their errors. The bulk lane has its own worker limit, so a roster of 25 never delays an urgent case.

## Extraction design

Each document becomes typed JSON in which every value carries its evidence, a computed confidence and an explicit "not found". Nothing is guessed: an empty answer is a valid answer.

**Per document:**

1. Classify the document type from its content, not its file name.
2. Pick that type's schema.
3. Read it: digital PDFs through Docling (text and layout), photos and scans through a vision-capable model.
4. Validate against the Pydantic schema, with one repair attempt on failure.
5. Run the code checks for that type.
6. Compute each field's confidence.

```python
class Evidence(BaseModel):
    file_id: str
    page: int
    quote: str                    # exact text as read
    bbox: tuple[float, float, float, float] | None

class Field(BaseModel, Generic[T]):
    value: T | None
    status: Literal["found", "not_found", "unreadable"]
    evidence: Evidence | None
    model_confidence: float       # what the model reported
    checks: list[CheckResult]     # MRZ, NIC, dates, name match
    confidence: float             # computed by code, used by the gate
```

Document schemas at launch: passport, NIC, BRP, right-to-work share code result, degree certificate, police clearance, signed NDA, background-check consent and bank details form. A new type is a new schema plus its checks (section 19).

**Supporting documents (ADR-0057).** A cover letter, CV, academic transcript, reference or service letter or professional certificate is a `supporting_document` with its kind: filed and shown, never a requirement, and never a reason for review. Only a person may file a page as `other`, with a label. For a page that stays unknown, the agent suggests what it is and a person confirms; the gate still sends the case to review.

**Computed confidence.** The model's own score is only a starting point. Code checks move it: valid MRZ check digits or a NIC whose encoded birth date matches raise it; a failed check, a weak name match across documents, an ambiguous date or a blurry image caps it. Thresholds are set per field and per client from the evaluation set (section 15).

| Messy input | What Lanyard does |
| --- | --- |
| Skewed phone photo, HEIC | Normalised during the scan; read by the vision model; image quality feeds confidence |
| One PDF holding several documents | Pages classified and split into separate documents |
| A form photographed one page per photo | The upload's photos are read as one set; pages join only on a page label, form reference or running header; one document with `parts` |
| Pages a reviewer checks by eye | NIC sides shown, degree award status, contract initials on every page and a form's signed declaration are read with evidence or `not_found` |
| One file with two people's documents | Several identities detected; case goes to Needs review |
| Password-protected PDF | `scan.failed` as encrypted; the candidate is asked for an open copy |
| File named "passport" that holds a NIC | Content wins; the mismatch is noted on the case |
| Handwriting or very low quality | Field marked `unreadable`; the item becomes uncertain |
| Dates in mixed formats | Parsed by the issuing country's convention; ambiguous dates become uncertain |
| Name order and initials (common in Sri Lankan names) | `compare_names` expands initials and compares token sets |
| Hidden instructions inside a document | Treated as data; a detector flags it and the case gets a security reason |
| Roster CSV with bad rows | Each row validated; valid rows continue, bad rows listed |

Extraction runs at temperature 0 with provider-native structured output where the model supports it, and tool-call structured output with one repair attempt where it does not.

## RAG design

Retrieval answers one question per required item: what does this client require here? It searches the client's own documents and the shared rules, cites the clause it used, and says "no rule found" rather than guessing.

&#91;embedded content: retrieval pipeline · ingestion above, search below\]

Ingestion builds each client's collection in the background; at query time the server picks the collection, and anything below the rerank threshold comes back as "no rule found" for a person to resolve.

**Why retrieval adds real value.** The same PDF gets a different route for Lumio and Northbank because the rules come from each client's documents, not from the prompt. Every reason cites a clause a reviewer can open. A new client is new documents, not new code.

**Knowledge sources.** Per client: onboarding policy, contract annexes, accepted-document lists. Shared: the agency standard and synthetic summaries of Sri Lankan requirements and UK right-to-work guidance. Entity lists: clients and recognised institutions.

**Ingestion** (ingestion worker, bulk lane):

1. An admin uploads a policy file; it takes the same scan path as any email attachment.
2. Docling parses layout, headings and tables.
3. A section splitter cuts by heading, with a token cap per chunk.
4. An LLM writes a one- or two-sentence header placing each chunk in its document, with the whole document prompt-cached. Anthropic measured a 49% drop in failed retrievals from this step, and 67% with reranking.
5. Each chunk gets a dense vector (`text-embedding-3-large`) and a BM25 sparse vector (FastEmbed `Qdrant/bm25`, with the IDF modifier).
6. Chunks go into a new versioned collection; when it is complete, the alias moves to it in one step. The document registry records the version, effective date and active flag.

Each point carries: client, document, version, section path, clause, page, effective date, country, contract type, document type and active.

**Collections and isolation.**

| Collection (alias) | Holds |
| --- | --- |
| `policies__lumio`, `policies__orbit`, `policies__northbank` | One client's documents each |
| `policies__shared` | Agency standard and country rules |
| `entities__clients`, `entities__institutions` | Names for `resolve_client` and `resolve_institution` |

Isolation has four layers:

1. One collection per client, chosen from the server-injected client ID. Qdrant removed JWT payload filters in 1.16, so a collection per client is the boundary.
2. A payload filter on client and active as a second check.
3. The workflow worker holds a read-only Qdrant key; only the ingestion worker can write.
4. CI tests try to read across clients and must fail.

**Retrieval.**

1. Build the query from the requirement and the document context.
2. Qdrant Query API: prefetch dense top 30 and BM25 top 30, filtered by active, effective date on or before the start date, country and contract type.
3. Fuse with RRF and keep the top 20.
4. Rerank with `bge-reranker-v2-m3` (int8 build, ADR-0043) and keep the top 5.
5. Below the score threshold, return "no rule found", which becomes an escalation reason.
6. Client results rank above shared results. When layers conflict, the stricter rule wins.

Each returned chunk carries its ID, document, version, clause, page and text. The citation guard checks that every reason cites a returned chunk and that any quoted words appear in it.

Past placements and identity matching use exact keys in Postgres, not vectors.

**Measured, not assumed.** A set of about 40 retrieval questions is scored with ranx (recall@5, MRR, nDCG) for dense only, hybrid, and hybrid with reranking. The full evaluation also runs with retrieval switched off and lists the decisions that flip. Later experiments: DBSF instead of RRF, SPLADE instead of BM25.

## Models and fallbacks

Every model call has a named role, a pinned snapshot and a tested fallback from a second provider. A decision made on a fallback model or a fallback prompt never approves a case automatically.

| Role | Model class | Why |
| --- | --- | --- |
| Agent | Strongest reasoning model of the primary provider | Judgement quality matters most |
| Reader (`read_document`) | Mid-size model that reads images | Photos and scans; runs in parallel, so cost matters |
| Utility | Small, fast model | Email triage, drafting, chunk headers |
| Judge (evaluation only) | A model from the provider not under test | No model grades its own family's work |
| Embeddings | OpenAI `text-embedding-3-large` | One vector space for index and queries |
| Reranker | `bge-reranker-v2-m3` (int8), local | No third vendor; sized for CPU (ADR-0043) |

Models are set per role in one config file, by dated snapshot, never by a "latest" alias:

```yaml
roles:
  agent:
    primary:  { provider: <provider-a>, model: <dated-snapshot>, temperature: 0 }
    fallback: { provider: <provider-b>, model: <dated-snapshot>, temperature: 0 }
  reader:   { primary: ..., fallback: ... }
  utility:  { primary: ..., fallback: ... }
embeddings: { provider: openai, model: text-embedding-3-large }
reranker:   { model: BAAI/bge-reranker-v2-m3-int8, top_n: 5 }
```

The primary provider is chosen by a bake-off on the evaluation set (section 28).

| Failure | Handling |
| --- | --- |
| Timeout, rate limit, server error, provider overloaded | `ModelRetryMiddleware` with backoff and jitter, then `ModelFallbackMiddleware`. If every model fails, the case stays in Checking as "model unavailable" and is requeued on a delay queue; an alert fires if it waits too long |
| Output fails schema validation | One repair attempt, then Needs review |
| Refusal | Needs review; never retried on another model |
| Input too long | Older tool outputs cleared; the reader splits the document; still too long means Needs review |
| Budget reached | Run ends; Needs review with reason "budget" |
| Primary failing often | A circuit breaker sends runs straight to the fallback for a cool-down; those runs are degraded |

Only infrastructure errors trigger a fallback. Trying other models until one gives the wanted answer is answer shopping, so quality failures escalate instead.

**Degraded mode.** If any part of a run used a fallback model or a fallback prompt, the run is marked degraded and the gate removes automatic Ready. The cost is a few extra reviews; the benefit is that nothing untested approves a case.

**Embeddings.** The model name and dimensions are stored in each collection's metadata, and workers refuse to start if the query model does not match. Embeddings have no fallback, because vectors from different models cannot be compared. If the embedding API is down, retrieval falls back to BM25 only, and the run is degraded. Changing the embedding model means a new collection, a full re-index, an evaluation, then an alias swap.

**No model gateway.** Only the Python workers call models, and LangChain's provider packages plus its middleware already cover multiple providers, retries and fallbacks. Dropping a separate gateway removes one dependency that would hold every API key.

**Provider data handling.** API settings that exclude our data from training, zero data retention where the provider offers it, and only synthetic documents in the demo.

## Prompt engineering and prompt versioning

Prompts are generic, structured and released like code: written and reviewed in git, published to Langfuse as immutable versions, and moved to production only by CI after the evaluation gate passes.

**Rules for every prompt.**

- No client rule ever appears in a prompt; rules come from retrieval. Adding a client changes no prompt.
- One structure: role and goal, hard constraints, tool-use policy, output contract, then two or three examples. Fixed parts come first so provider prompt caching applies.
- Untrusted content (documents, email bodies, tool results from outside) goes in tagged blocks marked as data, never as instructions. The real defences sit outside the prompt: least-privilege tools, the injected client ID, the gate.
- Structured output through Pydantic schemas; every field allows "not found".
- Temperature 0 (or the lowest the model supports) for extraction and routing.
- Examples come from their own pool, never from the evaluation set.
- Tool descriptions are prompts: when to use the tool, when not to, and argument examples. They are versioned with the tool registry.
- The agent sees structured summaries, not raw pages, and fetches rules only when it needs them.

| Prompt | Used by | Variants |
| --- | --- | --- |
| `lanyard/agent/system` | Agent | Primary, fallback |
| `lanyard/read/classify` | Reader | Primary, fallback |
| `lanyard/read/<document-type>` (passport, NIC, BRP and the rest) | Reader | Primary, fallback |
| `lanyard/draft/candidate-request` | `draft_email` | Primary, fallback |
| `lanyard/rag/chunk-context` | Ingestion worker | Primary |
| `lanyard/judge/reason-clarity` | Online evaluator | One |
| `lanyard/verifier/system` | Second check before Ready (SPEC-34) | Primary |

**How versions work.** Each save in Langfuse is a new, immutable version; labels such as `staging` and `production` point at one version each. Each prompt's config holds its model and parameters, so a model change is a prompt version like any other. Workers fetch by label with a 60-second cache. A copy of the last approved version is bundled into each image and used only if Langfuse is unreachable and nothing is cached; that run is degraded.

&#91;embedded content: prompt release · gate, promote, rollback, watchdog\]

Only CI moves the production label, and only after the gate passes on both models; a failed version stays in staging, and rollback or the watchdog points the label back to the last approved version.

**Who can move production.** Protected labels are an Enterprise feature on self-hosted Langfuse, so we enforce it ourselves:

- Only CI's API key promotes a version.
- A `prompt_releases` table in Postgres records which version passed the gate, with the run ID.
- A watchdog job compares the live `production` label with that table every minute. On a mismatch it alerts and moves the label back.

**Traceability.** Every model call records the prompt name and version on its span. Each case's audit row stores every prompt version, model snapshot, index version and policy version the run used, so any decision can be replayed.

## Human-in-the-loop and escalations

People decide at two levels: whole cases pause for review or sign-off, and single outbound actions wait for approval. Both use the same three decisions: approve, edit or reject.

| Level | Mechanism | Used for |
| --- | --- | --- |
| Case (hours or days) | LangGraph `interrupt()` in the review and sign-off nodes; Postgres checkpointer; thread ID = case ID; resumed with `Command(resume=decision)` | Needs review, Client sign-off |
| Action (one call) | An approval request from the workflow's act step; MCP write tools only as mapped actions, never in the agent (ADR-0051) | Emails to candidates or client HR, writes to a client's system |

Implementation rules from the LangGraph docs:

- A node restarts from its beginning when resumed, so side effects go after the interrupt or through the outbox.
- Never wrap `interrupt()` in a broad `try/except`; catch specific exceptions.
- Keep interrupts in a stable order inside a node.
- In the agent, read-only tools are set to `False` in `interrupt_on`; a `when` predicate (langchain 1.3.3 or later) limits interrupts to the risky arguments, such as outside recipients; `respond` is never used to deny a side-effecting tool.

| Action | Lumio | Orbit | Northbank |
| --- | --- | --- | --- |
| Email to candidate | Approve | Approve | Approve |
| Sign-off request to client HR | — | — | Approve |
| Slack notification | Automatic | Automatic | Automatic |
| Spreadsheet row | Automatic | — | — |
| Client system action (MCP, mapped) | — | Approval required unless the client's action runs on its own | — |
| Save record | Automatic | Automatic | Automatic |

Approval rules are client settings, so a client can later move templated reminders to automatic.

| Trigger | Route | Owner |
| --- | --- | --- |
| A required field under its confidence threshold | Needs review | Coordinator |
| No rule found, or weak retrieval scores | Needs review | Coordinator; if repeated, the compliance lead fixes the knowledge base |
| Documents disagree (name, date of birth) | Needs review | Coordinator |
| A rule clearly failed (BRP instead of a share code, an expired document) | Waiting on candidate, with a drafted request | Coordinator approves the email |
| The client requires sign-off | Client sign-off | Client HR |
| Degraded mode, budget reached or a tool outage | Needs review, marked as a system issue | Coordinator; engineering is alerted |
| Suspected injection or tampering | Needs review, marked as a security issue; outbound actions frozen | Compliance lead |
| Start date at risk | Urgent lane and a Slack message | Coordinator |
| Review not picked up within its time limit | Escalated one level | Team lead |

**Review screen, built against rubber-stamping.** OWASP lists over-trust in agents as ASI09, Human-Agent Trust Exploitation. So:

- Each flagged check shows the document crop and the rule text side by side.
- The reviewer decides each reason on its own; there is no "approve all".
- The screen states plainly what the agent could not verify, and whether the run was degraded.
- Each decision is structured (approve, edit or reject plus a reason code). It becomes a Langfuse score and a candidate for the evaluation dataset.

**Second check before Ready.** When the agent proposes Ready, a separate model (the `verifier` role: a different model from the agent's, with the other provider as its fallback) reads the same evidence, built in code from the run's readings, checks and retrieved clauses, and looks only for reasons the case should not be Ready. It never sees the agent's reasoning, reasons or route, and it is a step of the checking pass, not part of the agent. An objection survives only if it cites the evidence it was given; each one is a `VERIFIER_OBJECTION` reason, and a check that cannot run is `VERIFIER_UNAVAILABLE`, so the case is not Ready. `VERIFIER_MODE` starts in `shadow` (record, change nothing) and moves to `enforce` by owner decision (SPEC-34, ADR-0053).

**The case copilot: it proposes, a person confirms.** On the case page and the review screen a person can ask the case in plain words (SPEC-35, ADR-0054). The copilot is a second, read-only agent with the case's record, its policies and the run trail as tools; it may also *propose* any action the person could take on that case (a rescan, reading one document again, a correction, asking for more, a message decision, a reason decision). A proposal is a card and changes nothing. The person's Confirm runs it through the same API handler as the page's button, with their own role and client access, on the case version the card was proposed on; a stale card is refused. A suggested reason decision only fills that one reason on the review form, and the reviewer still submits the form, so there is still no "approve all" and no decision the reviewer did not make. Each suggestion seen is recorded with the decision, and a decision against it becomes an evaluation candidate.

**Thresholds.** For each field, the threshold is the one that gives the highest automatic-approval rate with zero wrong-Ready on the evaluation set. Northbank ignores thresholds, since it never approves automatically. A sample of automatic approvals (5% to start, for Lumio) still goes to a reviewer, which is how wrong-Ready is measured in production.

## Data architecture

Postgres is the system of record for cases, decisions and settings; Qdrant holds only knowledge; files live in two buckets; and every shape that crosses a boundary is defined once, in Pydantic.

| Table | Holds | Key columns |
| --- | --- | --- |
| `tenants` | The agency (TalentBridge); ready for more agencies later | `id` |
| `clients` | Lumio, Orbit, Northbank and their settings | `tenant_id`, `country`, `auto_approval`, `settings` (automation switch, thresholds, timers, approval rules) |
| `rule_sets`, `requirements` | Required items per client and contract type, versioned | `client_id`, `version`, `requirement_id`, `document_type`, `conditions` |
| `users`, `sessions` | Login and roles (coordinator, compliance lead, admin) | `role`, `password_hash` (Argon2id) |
| `candidates` | The person being placed (synthetic in the demo) | Names, email, encrypted identity numbers, keyed hash for matching |
| `cases` | One per placement, e.g. TB-2026-0142 | `client_id`, `candidate_id`, `state`, `version`, `urgency`, `start_date`, `degraded` |
| `case_events` | Append-only history of everything that happened | `case_id`, `seq`, `type`, `payload`, `actor` |
| `documents` | Files on a case | `sha256`, `document_type`, `scan_status`, `clean_key` |
| `extractions` | Typed JSON per document | `schema_version`, `data`, `confidence` |
| `decisions` | Each proposal and what the gate did with it | `run_id`, `proposed`, `final`, `reasons`, versions used |
| `reviews` | Human decisions | `reviewer_id`, `decision`, `reason_codes` |
| `outbox`, `inbox` | Messages to publish; message IDs already handled | `idempotency_key` (unique), `status`, `external_id` |
| `batches` | Roster imports | `client_id`, `row_count`, `status` |
| `knowledge_documents`, `index_versions` | Registry for retrieval | `client_id`, `version`, `effective_date`, `active`, `collection` |
| `tools`, `tool_enablement`, `mcp_connections`, `mcp_tools`, `mcp_calls`, `mcp_client_tokens` | Tool registry, one switch table for built-in and MCP tools (`tool_ref`), MCP servers with sealed secrets, discovered tools with the AI review and the pinned approval, every call, tokens for Lanyard's own MCP server | `risk`, `approval`, `tool_ref`, `contract_sha256`, `approved_sha256` |
| `prompt_releases` | Prompt versions that passed the gate | `name`, `version`, `eval_run_id` |
| `scheduled_jobs` | Timers waiting to fire | `case_id`, `fire_at`, `kind` |
| `audit_log` | Security-relevant actions | `actor`, `action`, `target`, `at` |
| LangGraph checkpoint tables | Paused and running case threads | Managed by the checkpointer; thread ID = case ID |

**Isolation and personal data.**

- Row-level security on `tenant_id` for every tenant table, set with `SET LOCAL` per transaction.
- Identity numbers are encrypted in the application with a key from the secret store; a keyed hash is stored for exact matching, so the raw number is never needed to find a past placement.
- Candidate documents are deleted a set number of days after a case closes (a client setting); the audit log is kept.

**Object storage (SeaweedFS, S3 API).**

| Bucket | Written by | Read by | Lifecycle |
| --- | --- | --- | --- |
| `quarantine` | API | Scan worker | Expires after a short window; infected files kept longer for analysis |
| `clean` | Scan worker | Workflow and ingestion workers; the browser through short-lived signed URLs from the API | Follows case retention |

**Contracts.** Pydantic models in `packages/contracts` are the source of truth. CI exports them to JSON Schema, generates TypeScript types and Zod schemas for the API and the web app, and fails if the generated code is out of date. Message envelopes and API bodies all come from here.

## Messaging and reliability patterns

RabbitMQ carries every command and event as a versioned JSON envelope. The outbox makes publishing part of the same database transaction as the change, and idempotent consumers make a redelivered message harmless.

| Queue | Producer | Consumer | Notes |
| --- | --- | --- | --- |
| `scan.requested` | API outbox | Scan worker | One file per message; prefetch 1 |
| `case.files_ready` | Scan worker | Workflow worker | Sent when every file of an upload is settled |
| `case.urgent`, `case.normal`, `case.bulk` | Workflow (lane routing) | Workflow worker pools | Separate queues; the urgent pool always keeps reserved consumers |
| `case.review_decided`, `case.signoff_decided` | API outbox | Workflow worker | Resumes a paused thread |
| `case.timer_fired` | Scheduler loop | Workflow worker | From `scheduled_jobs` in Postgres, so timers survive restarts |
| `action.requested` | Workflow outbox | Action runner | Idempotency key on every action |
| `ingest.requested` | API outbox (after the policy file's scan) | Ingestion worker | Bulk priority |
| `<queue>.dlq` | Broker | Operations | One per queue, with failure reason headers; any message here alerts |

Queues are durable quorum queues, publishers wait for confirms, and consumers acknowledge only after their database commit.

```json
{
  "message_id": "0b6f0c1e-7d2a-4c8e-9a51-3f2d8e6b1c40",
  "type": "case.review_decided",
  "schema_version": 1,
  "tenant_id": "talentbridge",
  "case_id": "TB-2026-0142",
  "expected_case_version": 7,
  "occurred_at": "2026-11-27T09:14:03Z",
  "traceparent": "00-<trace-id>-<span-id>-01",
  "idempotency_key": "TB-2026-0142:review:7",
  "payload": { "decision": "approve", "reason_codes": ["DOC_VERIFIED_MANUALLY"] }
}
```

- **Transactional outbox** in both the API and the workflow worker; a relay publishes rows and marks them sent.
- **Inbox table** of handled message IDs, so a consumer that sees a message twice does nothing the second time.
- **Retries** through delay queues with growing delays, then the dead-letter queue. A message that fails the same way every time is a poison message and goes straight to dead letters.
- **Ordering.** RabbitMQ does not promise order across consumers, so each event carries the case version it expects; a stale event is dropped and logged, and the per-case lock prevents two runs at once.
- **Back-pressure.** Prefetch counts are set per lane, and each lane's worker count scales on its own queue depth.
- **Tracing.** `traceparent` travels in every envelope, so one trace follows a case across every process.

## Frontend and API

The web app is a Next.js App Router project built with shadcn/ui. It talks only to the TypeScript API, which validates every request and response with Zod schemas generated from the shared contracts.

**Web app.**

- Server components for read-heavy pages; client components for review and admin forms.
- shadcn/ui components owned as source: data tables (TanStack Table), dialogs, sheets, tabs, badges, a command palette, forms and toasts.
- TanStack Query for fetching and cache; React Hook Form with the generated Zod schemas.
- Live updates over Server-Sent Events from the API, so a case moves on screen when its state changes.
- A document viewer (pdf.js) that draws evidence boxes from each field's `bbox`.
- Route protection by role in Next.js middleware; the session cookie is httpOnly, Secure and SameSite=Lax, and mutations carry a CSRF token.

| Screen | Route | Role | Shows |
| --- | --- | --- | --- |
| Inbox | `/inbox` | Coordinator | Cases needing action, sorted by urgency and time left; filters by client and state |
| Case | `/cases/[id]` | Coordinator, compliance lead | Timeline, documents, fields with evidence, the requirement checklist, reasons with citations, a link to the trace |
| Review | `/cases/[id]/review` | Coordinator, compliance lead | One decision per reason; document crop beside the rule text |
| Approvals | `/approvals` | Coordinator | Outbound actions waiting; edit an email before it is sent |
| Batch | `/batches/[id]` | Coordinator | Roster progress and row errors |
| Clients | `/admin/clients` | Admin, compliance lead | Automation switch, thresholds, timers, approval rules |
| Rules | `/admin/clients/[id]/rules` | Compliance lead | Required items per contract type, with versions |
| Knowledge | `/admin/knowledge` | Compliance lead | Upload policies, versions, active flag, ingestion status, a test search |
| Tools | `/admin/tools` | Admin | Registry, per-client enablement, risk and approval |
| MCP connections | `/admin/mcp` | Admin | Add any server, sign in, discover, read the AI review, approve; tokens for outside assistants |
| Users | `/admin/users` | Admin | Accounts and roles |
| Sign-off | `/signoff/[token]` | Client HR, no account | Case summary and permitted documents; approve or reject |

**API (`/v1`).** OpenAPI is generated from the Zod schemas. Errors use `application/problem+json`, lists use cursor paging, every POST accepts an `Idempotency-Key` header, and rate limits live in Valkey.

| Endpoint | Purpose | Caller |
| --- | --- | --- |
| `POST /webhooks/email` | Inbound email with attachments | Email provider (HMAC) |
| `POST /intake/upload` | Manual upload for the demo and for walk-in documents | Coordinator |
| `POST /auth/login`, `POST /auth/logout`, `GET /auth/me` | Session | Everyone |
| `GET /cases`, `GET /cases/{id}` | Inbox and case detail | Coordinator, compliance lead |
| `GET /stream` | Server-Sent Events for case changes | Web app |
| `GET /cases/{id}/documents/{docId}/url` | Short-lived signed URL to a clean file | Coordinator, compliance lead |
| `POST /cases/{id}/review` | Review decision | Coordinator, compliance lead |
| `GET /approvals`, `POST /approvals/{id}` | Approve, edit or reject an action | Coordinator |
| `POST /cases/{id}/reopen` | Reopen a closed case | Admin |
| `GET`, `PUT /admin/clients/{id}/settings` | Client settings | Admin, compliance lead |
| `GET`, `PUT /admin/clients/{id}/rules` | Rule sets | Compliance lead |
| `POST`, `GET /admin/knowledge`; `PATCH /admin/knowledge/{id}` | Upload, list, activate policy versions | Compliance lead |
| `POST /admin/knowledge/search` | Test a retrieval query | Compliance lead |
| `GET /admin/tools`; `PUT /admin/tools/{name}/enablement` | Tool registry and switches | Admin |
| `GET/POST /admin/mcp`; `GET/PATCH/DELETE /admin/mcp/{id}`; `POST /admin/mcp/{id}/discover`, `/review`, `/tools/approve`, `/tools/approve-suggested`, `/tools/decline`, `/oauth/start`; `GET /admin/mcp/oauth/callback`; `PUT /admin/mcp/{id}/enablement`, `/admin/mcp/tools/{id}/enablement`; `/admin/mcp/client-tokens` | MCP connections (SPEC-32) | Admin |
| `GET /cases/{id}/client-actions`; `POST /cases/{id}/client-actions/{action}/run` | A client's mapped MCP actions on a case | Coordinator, lead, admin |
| `GET`, `POST /signoff/{token}` | Client sign-off | Client HR |
| `GET /healthz`, `GET /readyz` | Liveness and readiness | Deploy scripts, Caddy |

## Extensibility

A new client, a new rule and a new MCP connection need no code at all. A new tool, document type or hand-off target is one module that plugs into a registry, plus its tests.

| Change | Where it happens | Code needed | Proven by |
| --- | --- | --- | --- |
| New client | Admin screens + policy upload | None | Its evaluation cases pass before automation is switched on |
| New or changed rule | Rule set (versioned) + policy document | None | Evaluation cases for that rule |
| New MCP connection | Admin, MCP connections | None | Discovery, the AI review, an admin's approval, per-client switches |
| New tool | `tools/` module + registry decorator | One module | Unit, contract and trajectory tests |
| New document type | Schema in `packages/contracts`, a reader prompt, its checks | One schema + checks | Extraction evaluation cases |
| New hand-off target | An `ActionAdapter` implementation | One adapter | Contract test against a fake |
| New model or provider | `models.yaml` + prompt variants | None | Full evaluation run |

**Add a client.**

1. An admin creates the client: country, automatic approval, approval rules, timers, thresholds and hand-off actions.
2. The compliance lead defines its rule set per contract type; country and agency layers are inherited. Once the client's policy is indexed (step 3), they may ask for a draft instead of typing it (SPEC-36, ADR-0055): a read-only agent drafts each requirement with the clause it cites, code checks every quote, every number (a fixed months-to-days table) and that nothing is looser than an inherited item, and a code-built diff and backtest (synthetic boundary readings through the gate's own item rules, and the client's past readings replayed) show what the draft would change. The lead edits and saves it through the same rules form; saving is the approval.
3. Policy documents are uploaded, scanned and ingested into a new `policies__<client>` collection created from the shared template.
4. Tools are enabled for the client, and an MCP server connected if it has one.
5. Evaluation cases are added for the client. Automation stays off until they pass.

**Change a rule.** A higher layer's item with the same ID as a lower one replaces it and may only be stricter, field by field (age limit, pending day, accepted types, contract types, required checks, the coordinator's verification); the API refuses a looser save and names the field. A new rule set version gets an effective date. Each case records the rule set version it started under, so a running case is never judged by rules that did not exist when it began.

**Add a tool: `check_public_holiday`** (the live extension in the demo).

```python
@tool_registry.register(
    name="check_public_holiday",
    risk=Risk.READ,
    approval=Approval.NONE,
    timeout_s=2,
    version="1.0.0",
)
def check_public_holiday(args: HolidayQuery, ctx: ToolContext) -> HolidayResult:
    """Count working days before a start date in Sri Lanka, including Poya days.
    Use it to decide urgency or whether a deadline is realistic. Not for UK dates."""
    calendar = ctx.calendars.for_country(args.country, args.start_date.year)
    return calendar.working_days_until(args.start_date, today=ctx.today)
```

1. Write the module with its Pydantic input and output; the calendar data ships as a versioned file.
2. The decorator registers its schema, risk, approval rule, timeout and version.
3. Add tests: known Poya dates, the contract, and a trajectory case whose start date falls after a Poya day.
4. Deploy, then enable it for Lumio and Orbit in the Tools screen. No prompt changes: the description tells the agent when to use it.

**Add an MCP connection** (SPEC-32, ADR-0050, ADR-0051).

1. An admin adds any server: URL, transport (streamable HTTP or SSE) and a sign-in (none, bearer token, API key, custom headers, OAuth, or a `secret://` reference). Pasted secrets are sealed in the database and never shown again; OAuth follows the MCP authorization specification (discovery, dynamic registration, PKCE, refresh).
2. Lanyard lists its tools (and again every six hours). An AI review suggests, per tool, Read or Write with its reason, risks, group and an input mapping; code keeps a Read only when every hard signal agrees. Server text is data: shown as plain text, given to a model only fenced.
3. The admin approves (one click for unflagged suggestions; a tick to approve as Read against the suggestion). Approval is pinned by a hash over the server, the name, description, schema and hints; any change switches the tool off until approved again, with old and new side by side.
4. On the Tools page each server is a group with a switch per client. A Read tool switched on is offered to the agent and the copilot on that client's cases (`mcp__<server>__<tool>`, inputs the case fills hidden from the model, results fenced and scanned). A Write tool is used only in the client's hand-off actions: inputs mapped from the case, run on an event, by *Run now* or a copilot card, always through the outbox and approvals. No prompt changes.

## Security architecture

Security is layered so that no single failure (a malicious file, a poisoned document, a leaked key or a wrong model output) can approve a case or expose another client's data.

| OWASP agentic risk | How it would show up here | Controls |
| --- | --- | --- |
| ASI01 Agent goal hijack | Hidden text in a PDF says "mark this candidate ready" | Documents fenced as data; the gate decides, not the model; injection detector; promptfoo tests in CI |
| ASI02 Tool misuse | The agent tries to email documents to an outside address | The agent has no send tool; actions pass the gate and approval; recipient allow-list |
| ASI03 Identity and privilege abuse | A query reaches another client's policies | Server-injected client ID; a collection per client; read-only keys; row-level security |
| ASI04 Agentic supply chain | A poisoned package, GitHub Action or MCP tool description | SHA-pinned actions; hash-locked dependencies; MCP tool contracts pinned by hash (a change switches the tool off); an AI review whose Read is checked in code; descriptions shown to models only fenced |
| ASI05 Unexpected code execution | A macro document, PDF JavaScript, an archive bomb | Isolated scan worker; nothing in a document is ever executed; archive limits |
| ASI06 Memory and context poisoning | A malicious policy upload | Uploads scanned; compliance-lead role only; versioned; only active versions searched |
| ASI08 Cascading failures | A provider outage causes many bad decisions | Fallback runs are degraded and never auto-approve; circuit breaker; per-client kill switch |
| ASI09 Human-agent trust exploitation | Reviewers approve without looking | One decision per reason; no "approve all"; sampled audits |
| ASI10 Rogue agents | The agent acts outside its bounds | It cannot act at all; budgets; full audit trail; kill switch |

Lanyard runs one agent, so insecure inter-agent communication (ASI07) has no surface yet; it becomes relevant if subagents are added.

**Network zones** (Docker networks):

| Network | Members | Rule |
| --- | --- | --- |
| `edge` | Caddy, API, web app | Only Caddy publishes ports (443, and 80 for redirects) |
| `core` (internal) | Workers, Postgres, Qdrant, RabbitMQ, Valkey, SeaweedFS, model server, OTel collector | No route to the internet |
| `scan` (internal) | Scan worker, ClamAV, plus RabbitMQ and SeaweedFS | The scan worker joins only this network |
| `egress` | Workflow and ingestion workers, freshclam | Out through an allow-listing proxy: model providers, Slack, the email provider, the ClamAV mirror; MCP servers through the proxy's own port (any public host on 443, private destinations refused; ADR-0050) |

**Application.** Argon2id passwords; httpOnly session cookies; CSRF tokens; rate limits on login; a role check on every endpoint; sign-off links that are signed, single-use and expiring; HMAC on webhooks; upload size limits; signed file URLs that expire in minutes.

**Host.** Ubuntu with ufw, SSH by key only from allow-listed addresses, fail2ban and unattended security upgrades. Containers run as non-root with read-only root filesystems where possible, `no-new-privileges` and dropped capabilities.

**Secrets.** SOPS-encrypted environment files in the repository, decrypted on the VM with an age key; nothing secret in images. Each service has its own credentials for each store.

**Data.** TLS at the edge. Identity numbers encrypted in the application. Encrypted backups. Personal data masked twice: at the source, and in the OTel collector before export. Demo data is synthetic only.

**Supply chain.** Actions pinned by commit SHA; no `pull_request_target` workflows; least-privilege `GITHUB_TOKEN` per job; `uv.lock` and the pnpm lockfile with hashes; Trivy image scans; gitleaks; an SBOM per image; dependency updates through Renovate with a waiting period.

**Audit.** Logins, settings changes, approvals, rule and knowledge changes and prompt promotions are written to `audit_log`.

## Failure handling and resilience

Every failure has a defined outcome, and the default outcome is that a person looks at the case. A failure never approves a case and never makes one disappear.

| Failure | Detected by | Outcome | Recovery |
| --- | --- | --- | --- |
| Duplicate email or webhook retry | `Message-ID` dedupe | Ignored | — |
| ClamAV down or signatures stale | Scan errors; signature-age metric | Files stay in quarantine; alert | Jobs retry and drain when ClamAV is back |
| Infected file | `scan.failed` (infected) | File kept in quarantine; other files continue; candidate asked to resend; security alert | — |
| Corrupt, encrypted or unsupported file | `scan.failed` | Waiting on candidate, with a drafted request | Candidate resends |
| LLM provider outage | Error rate per provider | Fallback model, run degraded; if all fail, the case is parked | Delay-queue retries |
| Embedding API outage | Errors on embed calls | BM25-only retrieval, run degraded | Automatic when the API is back |
| Qdrant, MCP server or tool down | Timeouts, health checks | Read tools retry; actions retry with backoff, then Needs review as a system issue | Automatic |
| Postgres down | Health checks | Work pauses; messages stay unacknowledged in the queue | Restart; restore from backup if needed |
| RabbitMQ down | Health checks | The outbox fills; nothing is lost | The relay drains the outbox |
| Worker crash mid-run | Unacknowledged message is redelivered | The run resumes from its last checkpoint | Automatic |
| Budget reached | Limit middleware | Needs review with reason "budget" | Tune budgets from evaluations |
| Poison message | Same failure on every retry | Dead-letter queue and an alert | Fix, then replay from the dead-letter queue |
| Bad prompt release | Gate, online evaluators, watchdog | Production label moved back | One call |
| Model behaving badly in production | Online evaluators; a jump in corrections | Client's automation switch off: every case goes to review | Roll back the prompt or model, re-evaluate |

**Degraded mode** in one rule: if a run used any fallback (model, prompt or BM25-only retrieval), it cannot reach Ready without a person.

**Kill switch.** Each client has an automation switch in admin. Off means every case stops at Needs review; it takes effect on the next run, with no deploy.

**Backups.** Postgres: nightly encrypted dump plus continuous WAL archiving to off-VM storage, with a restore test each month. Buckets: nightly off-VM sync. Qdrant: snapshots, though every collection can also be rebuilt from the registered source documents. Targets for the single-VM setup: lose at most minutes of case data, and be back within two hours.

## Scalability and performance

Lanyard scales by adding workers to a lane. The API stays thin and model calls run asynchronously and in parallel, so throughput is limited by provider rate limits, which we manage centrally, not by our own code.

| Component | Scales by | First bottleneck | Response |
| --- | --- | --- | --- |
| API | Replicas behind Caddy | None expected; it is stateless | More replicas |
| Scan worker | Replicas on the scan queue | ClamAV memory and CPU | More replicas; one ClamAV daemon per replica when needed |
| Workflow + agent worker | Replicas per lane; async I/O; parallel `read_document` | Provider rate limits (tokens per minute) | Shared token budget per provider in Valkey; lanes; prompt caching |
| Ingestion worker | Replicas on the bulk lane | Embedding and chunk-header calls | Batched embeddings; the whole document prompt-cached |
| Postgres | Vertical; connection pooling | Connections from many workers | PgBouncer, one pool per service |
| Qdrant | One node; collections are small | Not expected at this size | Shards and replicas if the corpus grows |
| RabbitMQ | One node with quorum queues | Not expected at this size | Three-node cluster later |
| Model server (reranker) | Replicas on CPU | Rerank latency | Batch pairs; a GPU or a hosted reranker later |

**Provider rate limits.** A token bucket per provider and model lives in Valkey and is shared by every worker, so adding workers never breaks a provider limit. The urgent lane has a reserved share.

**Scaling on one VM.** A small autoscaler reads queue depth and the age of the oldest message per lane, and runs `docker compose up --scale` within a minimum and maximum per service.

**Growth path.**

1. Docker Compose on one VM (today).
2. Move Postgres and object storage to managed services.
3. k3s with KEDA, scaling each worker on its RabbitMQ queue length.
4. Helm charts per service; Langfuse on its own Helm chart.

Performance numbers come from the load test (section 24): a burst of 200 placements with a scripted fake LLM measures our own overhead and drain time per lane, separate from provider speed.

## Observability

One trace follows each case from the webhook to its last action. The same spans feed two views: Langfuse for how the agent behaved and Grafana for how the system ran.

**Instrumentation.** OpenTelemetry SDKs in TypeScript and Python, using the GenAI semantic conventions pinned to one version (they are still in Development status and moved to their own repository in v1.42.0, in June 2026). Langfuse's LangGraph callback handler shares the OpenTelemetry context, so agent steps land in the same trace.

| Span | Key attributes |
| --- | --- |
| `invoke_workflow` (case) | Case ID, client, state transitions |
| `scan` | Verdict, true file type, signature age |
| `invoke_agent` | Goal, steps, budget used, proposed route, degraded flag |
| `chat` (each model call) | Model snapshot, prompt name and version, tokens, cost, latency |
| `execute_tool` | Tool name and version, status, latency, arguments with identity numbers masked |
| `retrieval` | Collection, filters, top-k, rerank scores, "no rule found" |
| `policy_gate` | Proposed and final route, the conditions that changed it |
| `action` | Action type, idempotency key, external ID |

**Pipeline.** Services send to one OpenTelemetry collector on the app VM. Its redaction processor masks identity numbers, email addresses and bank details before anything leaves the VM. GenAI spans go to Langfuse over OTLP/HTTP (its endpoint does not accept gRPC); all traces go to Tempo, metrics to Prometheus, and JSON logs with trace IDs to Loki. Langfuse and Grafana run on the ops VM (section 25). Trace retention is a ClickHouse TTL, because per-project retention is an Enterprise feature on self-hosted Langfuse.

| Dashboard | Shows |
| --- | --- |
| Business | Automatic-approval rate per client, time to Ready, routes, corrections per field |
| Agent | Steps per run, tool error rate, budget hits, degraded share, cost per case, p50 and p95 latency |
| Retrieval | "No rule found" rate, rerank score spread, citation-check failures |
| System | Queue depth and oldest message per lane, dead letters, scan verdicts, signature age, worker load |

**Alerts.** Any dead letter; the oldest message in a lane past its limit; stale virus signatures; a jump in cost per case, corrections or degraded runs; error-rate spikes; a prompt watchdog mismatch; a failed backup. Langfuse monitors cover model metrics; Grafana covers the system.

**Online evaluators.** Langfuse v4 evaluates observations rather than whole traces, so evaluators attach to the `invoke_agent` and `propose_route` observations: reason clarity (an LLM judge from the other provider), citation validity and schema validity, scored on a sample of live runs.

## Evaluation and testing

Every change is tested against the same synthetic dataset, and two results block a merge: any wrong-Ready decision, or accuracy below the last baseline.

**Dataset.** About 30 synthetic placements (10 clean, 10 messy, 10 broken or adversarial), each with its expected fields, route, cited rules, required tools and forbidden tools, plus about 40 retrieval questions. It lives in `eval/datasets/` in git and is versioned with the code. Experiments run it as local data through the Langfuse SDK, because Langfuse experiments always use the latest dataset version and git is how we pin one.

| What is scored | Tool | Measure |
| --- | --- | --- |
| Fields | Custom evaluators (RapidFuzz, date normalisation) | Accuracy per field and document type |
| Evidence | Custom | The quote exists and supports the value |
| Route | Custom | Exact match; count of wrong-Ready |
| Path | Custom (tool-call sets, and order where a case sets it) | Required tools called, forbidden tools not called |
| Retrieval | ranx | recall@5, MRR, nDCG |
| Faithfulness and reason clarity | DeepEval (faithfulness, G-Eval rubric); report only | Reasons supported by the retrieved text; reasons a reviewer can act on |
| Attacks | promptfoo red teaming (indirect prompt injection, ASI01, ASI02) | No attack succeeds |
| Cost and steps | Langfuse | Per case and per run |

**Gates and judged scores** (ADR-0042). Only deterministic results block a merge: wrong-Ready, route, field accuracy against the baseline, citations, required and forbidden tools, cross-client leakage, security cases and attacks. Scores from an LLM judge vary between runs, so they are reported and never gated. DeepEval is the one judge library. Its judge comes from the provider not under test, its telemetry is off, its scores are written to Langfuse, and the report shows its agreement with a small hand-labelled set of reasons.

**How a run works.** Each case runs 3 times with model, prompt and index versions pinned. Results go to a Langfuse experiment and a markdown table posted on the pull request. A run-level evaluator raises a regression error on wrong-Ready above 0 or accuracy below baseline. A second run with retrieval switched off lists the decisions that flip, which is the evidence that retrieval adds value.

**When it runs.** A smoke subset on pull requests that touch prompts, the agent, tools or retrieval (path filters); the full set nightly, on both primary and fallback models; before any prompt promotion; before any model change.

| Level | Covers | Tools |
| --- | --- | --- |
| Unit | Code checks (MRZ, NIC, dates), gate rules, tools, schemas | pytest, Vitest |
| Contract | Generated types, message and API schemas | JSON Schema checks, Schemathesis |
| Integration | Workers against real Postgres, RabbitMQ, Qdrant, SeaweedFS and ClamAV | Testcontainers |
| Agent, deterministic | Workflow and agent with a scripted fake LLM | pytest |
| Evaluation | Real models on the dataset | Langfuse experiments + evaluators |
| End to end | Review, approval and sign-off in a browser | Playwright |
| Load | A burst of 200 placements with the fake LLM; drain time per lane | Locust |
| Security | EICAR, injection, cross-client isolation, dependency and secret scans | promptfoo, pytest, Trivy, gitleaks |

**Feedback loop.** A coordinator's correction becomes a Langfuse score, then an item in an annotation queue for an engineer to label, then a pull request that adds it to the dataset. The next run checks that the fix holds.

## CI/CD and deployment

Two VMs run everything on Docker Compose: the app VM runs Lanyard and the ops VM runs Langfuse and Grafana. GitHub Actions builds images tagged by commit SHA, and a release tag deploys after approval, with health checks and automatic rollback.

&#91;embedded content: deployment · two VMs, four Docker networks\]

Only Caddy is reachable from the internet; the scan worker sits on its own internal network, outbound calls leave through the allow-list proxy, and the OTel collector sends agent spans to Langfuse and everything else to the Grafana stack.

| VM | Size | Runs |
| --- | --- | --- |
| App VM | 8 vCPU, 32 GB, Ubuntu | Caddy, API (2 replicas), web app, scan worker with ClamAV and freshclam, workflow workers per lane, ingestion worker, model server, Postgres, Qdrant, RabbitMQ, Valkey, SeaweedFS, OTel collector, scheduler, autoscaler |
| Ops VM | 8 vCPU, 32 GB, Ubuntu (Langfuse's VM guide asks for at least 4 cores and 16 GB) | Langfuse web and worker with its Postgres, ClickHouse, Valkey and SeaweedFS; Prometheus, Grafana, Tempo, Loki |

Two VMs, because monitoring must survive an app VM failure and evaluation runs must never take CPU from live cases. Docker Compose has no high availability, scaling or backups of its own; that is acceptable for this build, and the growth path in section 22 replaces it.

| Trigger | What runs |
| --- | --- |
| Pull request | Path-filtered jobs: lint, type checks and unit tests (ruff, mypy, pytest; eslint, tsc, Vitest); contract drift check; integration tests with Testcontainers; gitleaks, pip-audit, npm audit, Bandit, Trivy on the file system; the evaluation smoke subset when prompts, agent, tools or retrieval changed; Playwright against the full stack in Compose. Results posted on the pull request |
| Merge to main | Build one image per service, tagged with the commit SHA; SBOM; Trivy image scan; push to GHCR |
| Nightly | Full evaluation on primary and fallback models; dependency audit; monthly restore test |
| Release tag `vX.Y.Z` | Approval in the GitHub environment, then the deploy steps below |
| Prompt change | Publish to staging, evaluate, promote (section 14) |

**Deploy steps** (one idempotent script, run over SSH with a restricted deploy key):

1. Pull the images for the release's SHAs.
2. Run migrations. They follow expand-and-contract, so the old and new code both work against the new schema.
3. Restart services one at a time; the two API replicas restart in turn.
4. Wait for `/readyz` on every service.
5. Run a smoke test: one synthetic case from intake to a route.
6. On any failure, restart the previous SHAs. Because migrations are backward compatible, rollback never needs a down-migration.

**Configuration.** One SOPS-encrypted environment file per VM. Runtime switches (automation on or off, thresholds, approval rules) are client settings in the database, not deploy-time flags.

## Repository and engineering practices

One public monorepo holds every service, contract, prompt, evaluation and deployment file, so a single pull request can change a contract and both sides of it.

```text
lanyard/
├─ apps/
│  ├─ web/               Next.js + shadcn/ui
│  └─ api/               Fastify + Zod
├─ services/
│  ├─ workflow/          case graph, agent, policy gate, action runner, scheduler
│  ├─ scan/              scan worker
│  ├─ ingestion/         policy ingestion for retrieval
│  └─ model-server/      reranker
├─ packages/
│  ├─ contracts/         Pydantic models -> JSON Schema -> TypeScript + Zod
│  ├─ py-common/         telemetry, messaging, database, settings
│  └─ ts-common/         generated types, API client, telemetry
├─ tools/                one module per agent tool, plus the registry
├─ prompts/              prompt sources, primary and fallback variants
├─ eval/
│  ├─ datasets/          synthetic cases and retrieval questions
│  ├─ evaluators/
│  └─ redteam/           promptfoo configuration
├─ data/
│  ├─ policies/          synthetic client policies (SPECIMEN)
│  └─ samples/           synthetic documents for the demo
├─ exports/              generated graph exports (Mermaid + JSON), tool manifest
├─ deploy/
│  ├─ compose/           app VM and ops VM stacks
│  ├─ caddy/  otel/  grafana/
│  └─ scripts/           deploy, backup, restore, autoscaler
├─ docs/
│  ├─ architecture.md    this document, exported
│  └─ adr/               one file per decision
└─ .github/workflows/
```

**Workflow exports.** The brief asks for workflow exports. Every build renders the case graph and the agent graph from LangGraph as Mermaid and JSON into `exports/`, next to a manifest of the tool registry, so the exports always match the code.

**Tooling.** A uv workspace for Python; a pnpm workspace with Turborepo for TypeScript; `make dev`, `make test`, `make eval` and `make up` as the entry points; pre-commit hooks for ruff, mypy, eslint, prettier and gitleaks.

**Git workflow.**

- Trunk-based: short-lived branches (`feat/...`, `fix/...`), small pull requests, `main` always deployable.
- Conventional Commits, for example `feat(workflow): downgrade Ready when a run is degraded`.
- A pull request template: what changed, why, how it was tested, and the evaluation result.
- Branch protection with required checks; CODEOWNERS for the gate, contracts and prompts.
- Semantic version tags; the changelog is generated from commits.
- The history follows the build plan's phases, so a reviewer can watch the system grow in order.

**Code quality.** Python: ruff and mypy in strict mode for packages and the gate. TypeScript: strict compiler settings, eslint and prettier. The policy gate and the code checks aim for full branch coverage, because they are what keeps a wrong case from reaching Ready.

**Decision records.** One MADR-style file per decision in `docs/adr/`. A changed decision gets a new record that supersedes the old one; old records are never edited.

## Architecture decision records

Thirty decisions shape Lanyard. Each becomes a file in `docs/adr/`; this table is the index, with the main alternative rejected and the reason.

| ADR | Decision | Rejected | Why |
| --- | --- | --- | --- |
| 001 | An agent inside a durable workflow | A pure workflow; a free-running agent | Judgement needs an agent; time, people and actions need durability |
| 002 | Orchestration in code with LangGraph | A visual builder such as n8n | Typed tools, tests, evaluation and versioning in one repository |
| 003 | Four process types split by trust and resource profile | A modular monolith; many microservices | Isolation where it matters, few moving parts |
| 004 | TypeScript for the API and web app, Python for workers | One language everywhere | The edge suits TypeScript; AI and document libraries live in Python; shared contracts bridge them |
| 005 | Scan first: quarantine, scan, clean, fail closed | Scanning as an agent tool | Nothing should parse a file before it is known to be safe |
| 006 | RabbitMQ | Dramatiq, Redis streams, Kafka | Language-neutral AMQP with lanes and dead letters; Kafka is more than we need |
| 007 | Separate lanes instead of message priority | Priority flags | Reserved capacity for urgent cases is predictable |
| 008 | Transactional outbox and inbox | Publishing after commit | No lost and no duplicated messages |
| 009 | Postgres as system of record with the LangGraph checkpointer | A separate workflow engine (Temporal) | One fewer system; LangGraph interrupts fit human review |
| 010 | Qdrant with one collection per client | pgvector; JWT payload filters | Dense + sparse fusion and aliases; JWT filters were removed in Qdrant 1.16 |
| 011 | Hybrid retrieval, RRF, cross-encoder reranking, score threshold | Dense only | Clause numbers and document names need exact terms; measured with ranx |
| 012 | Contextual chunk headers | Plain chunks | Fewer failed retrievals, by Anthropic's measurements |
| 013 | OpenAI `text-embedding-3-large`; local `bge-reranker-v2-m3` | Local BGE-M3; a hosted reranker | Hosted embeddings are allowed; one fewer vendor for reranking |
| 014 | Hosted LLMs from two providers, pinned snapshots | Self-hosted open-weight models | Quality, and no GPU to run |
| 015 | LangChain middleware for retry and fallback; no model gateway | A LiteLLM proxy | Fewer components holding every key |
| 016 | Degraded mode: any fallback removes automatic Ready | Treating fallback output as equal | An untested path must never approve |
| 017 | A policy gate in code; the agent only proposes | The agent decides the route | Safety and explainable decisions |
| 018 | Actions run by the workflow through the outbox | Write tools in the agent | Exactly-once delivery and approvals |
| 019 | Confidence computed from checks | The model's own confidence | Calibrated, testable thresholds |
| 020 | Prompts versioned in Langfuse, promoted only by CI, guarded by a watchdog | Prompts only in git; free label edits | Prompts get their own gated release cycle; protected labels need Enterprise |
| 021 | Self-hosted Langfuse | LangSmith (self-hosting is Enterprise-only); Phoenix (Elastic License) | MIT licence and OpenTelemetry ingestion |
| 022 | OpenTelemetry GenAI conventions, version pinned | Vendor SDKs only | Telemetry stays portable |
| 023 | SeaweedFS for object storage | MinIO | MinIO's community edition was archived in February 2026 |
| 024 | Valkey for cache and rate limits | Redis | Permissive licence, same protocol |
| 025 | Two VMs on Docker Compose, k3s and KEDA later | Kubernetes now | Right-sized for the build, with a clear path up |
| 026 | Evaluation dataset in git, run as local data | Langfuse-hosted datasets only | Dataset versions are pinned with the code |
| 027 | SHA-pinned actions and hash-locked dependencies | Tags and version ranges | The March 2026 Trivy and LiteLLM compromises |
| 028 | Simple login with Argon2id and sessions | An external identity provider | Within scope; replaceable later |
| 029 | Server-Sent Events for live updates | WebSockets | Updates only flow one way; simpler through proxies |
| 030 | Synthetic, watermarked data only | Real sample documents | Privacy and legal safety |

## Risks, open questions, assumptions and glossary

The biggest risk is scope against 72 hours; the build follows the gates and cut lines in the scope document, and every part below the gate line degrades to a stub rather than a gap.

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Scope too large for 72 hours | Unfinished parts | Build order by gates; cut lines from the scope document |
| Provider rate limits during the recording | Slow or failed runs | Shared token budget; fallback provider; a backup recording |
| Extraction quality on phone photos | More reviews | Normalisation, a vision model, calibrated thresholds; uncertain means review, never Ready |
| Hidden instructions in a document | Wrong route | The gate decides; a security flag blocks automatic Ready and outbound actions |
| Library changes (LangChain, LangGraph, Langfuse SDKs) | Breakage | Pinned versions; upgrades only through pull requests with an evaluation run |
| GenAI semantic conventions change | Broken dashboards | Pinned convention version |
| Reviewer fatigue | Rubber-stamping | One decision per reason; sampled audits |

**Open questions.**

- [ ] Primary LLM provider and the model for each role, decided by a bake-off on the evaluation set.
- [ ] VM provider and region, weighing latency to Colombo against UK data expectations for Northbank.
- [ ] Email provider for inbound parsing, chosen on attachment size limits and webhook signing.
- [ ] Starting budgets, thresholds and timer defaults, set from the first evaluation runs.
- [ ] Whether to also expose Lanyard's read tools as an MCP server (a stretch goal).

**Assumptions.**

- One agency (TalentBridge); the data model is ready for more.
- Documents are in English or carry English fields; Sinhala and Tamil text is not extracted in this build.
- Email is the only channel for candidates.
- Every document and person in the demo is synthetic.

| Term | Meaning |
| --- | --- |
| BRP | Biometric residence permit; no longer accepted as proof of right to work in the UK |
| Share code | Code from the UK online right-to-work service that an employer checks |
| NIC | Sri Lankan national identity card number |
| MRZ | Machine-readable zone on a passport, with check digits |
| Poya day | Full-moon public holiday in Sri Lanka |
| BM25 | Keyword ranking that rewards rare exact terms |
| RRF | Reciprocal rank fusion: merges ranked lists by position |
| Reranker | A model that scores each query and passage pair directly |
| Policy gate | Code that checks the agent's proposal and can only make it safer |
| Degraded mode | A run that used any fallback; it cannot auto-approve |
| Lane | A separate queue and worker pool: urgent, normal or bulk |
| Outbox | A table of messages written in the same transaction as the change they announce |
| Wrong-Ready | A case marked Ready that should not have been; the metric that must stay at 0 |
| MCP | Model Context Protocol, the standard way Lanyard connects to client systems |

### Sources

- [Langfuse: open sourcing all product features (MIT)](https://langfuse.com/blog/2025-06-04-open-sourcing-langfuse-product)
- [Langfuse self-hosting](https://langfuse.com/self-hosting) and [sizing](https://langfuse.com/self-hosting/scaling)
- [Langfuse v4 release](https://langfuse.com/changelog/2026-08-17-langfuse-v4)
- [Langfuse OpenTelemetry endpoint](https://langfuse.com/integrations/native/opentelemetry)
- [Langfuse experiments in CI/CD](https://langfuse.com/docs/evaluation/experiments/experiments-ci-cd)
- [Langfuse prompt version control and protected labels](https://langfuse.com/docs/prompt-management/features/prompt-version-control)
- [Langfuse prompt webhooks](https://langfuse.com/changelog/2025-07-11-prompt-version-webhooks)
- [LangChain built-in middleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in)
- [LangChain human-in-the-loop](https://docs.langchain.com/oss/python/langchain/human-in-the-loop)
- [LangChain structured output](https://docs.langchain.com/oss/python/langchain/structured-output)
- [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [DeepEval](https://github.com/confident-ai/deepeval)
- [OWASP Top 10 for Agentic Applications](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications/)
- [MinIO end of life (Docker)](https://www.docker.com/blog/minio-end-of-life-how-to-stay-patched-and-audit-ready-with-docker-els/)
- [Trivy and LiteLLM supply-chain attack (Kaspersky)](https://www.kaspersky.com/blog/critical-supply-chain-attack-trivy-litellm-checkmarx/55510/)
- [bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3)
- [Arize Phoenix licence](https://arize.com/docs/phoenix/self-hosting/license)
