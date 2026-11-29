# Lanyard

**An onboarding compliance agent for staffing agencies.** Lanyard reads the documents a placed candidate emails in, checks them against each client's rules, and gets every placement ready for day one. Anything uncertain goes to a person.

![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![Node 22](https://img.shields.io/badge/node-22-339933?logo=node.js&logoColor=white)
![TypeScript](https://img.shields.io/badge/typescript-6.0-3178C6?logo=typescript&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=next.js)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-4169E1?logo=postgresql&logoColor=white)
![Licence: MIT](https://img.shields.io/badge/licence-MIT-green)

> Every person, client and document in this repository is fictional. Every sample document is synthetic and watermarked "SPECIMEN – SYNTHETIC".

---

## Contents

- [What it does](#what-it-does)
- [Design principles](#design-principles)
- [Architecture](#architecture)
  - [System context](#system-context)
  - [Components](#components)
  - [Case lifecycle](#case-lifecycle)
  - [The agent](#the-agent)
  - [Retrieval](#retrieval)
- [Data flows](#data-flows)
- [Tech stack](#tech-stack)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Running the demo](#running-the-demo)
- [Testing and evaluation](#testing-and-evaluation)
- [Observability](#observability)
- [Security](#security)
- [Deployment](#deployment)
- [Documentation](#documentation)
- [Project status](#project-status)
- [Licence](#licence)

---

## What it does

Each client sets its own onboarding rules, and they differ in strictness. A document that is fine for one client may not be enough for another, and Lanyard is built around that difference. Rules stack in three layers: **country law → agency standard → client additions**. A higher layer can add requirements but never remove them.

For every candidate, Lanyard:

1. **Takes in email.** It receives documents by email, through the Gmail API with Pub/Sub push or a signed webhook, or by upload in the web app.
2. **Scans first.** Every file goes into a quarantine bucket, and an isolated scanner with no network checks it: ClamAV, the true file type, archive limits, macros and PDF JavaScript. Only clean files reach the clean bucket. If the scanner fails, the file is rejected.
3. **Extracts.** It turns each document (passport, national ID card, degree, police clearance, payslip and so on) into typed JSON, where every field carries a quote and its page as evidence.
4. **Checks.** It checks the extracted data against the client's rules: hybrid retrieval over the client's policy documents, plus deterministic code checks (passport MRZ check digits, NIC format, name matching, document age).
5. **Routes.** It sends the case to **Ready**, **Waiting on candidate**, **Needs review** or **Client sign-off**. Every reason cites retrieved policy text or a code check.
6. **Acts, exactly once.** It drafts the follow-up email to the candidate, notifies Slack, appends a sheet row or opens a ticket through MCP. Anything irreversible or sent outside the agency waits for a person to approve it.

The web app gives coordinators a newest-first **Inbox**, a **Live** activity board, the case page with the agent's **saved run trail**, **Approvals**, **People** (placements and rosters), and admin screens for clients, rules, knowledge, tools, MCP connections and users. Client HR signs off through a signed, single-use link.

## Design principles

1. **The model proposes, code decides.** A plain-code policy gate checks every proposal. It can make a route safer, never riskier.
2. **Least agency that works.** The durable workflow owns time, people and actions. The agent is called only where judgement is needed.
3. **Scan before anything reads a file.** Fail closed.
4. **Rules live in data.** Client rules sit in policy documents and settings, never in prompts or code. A new client is configuration plus documents.
5. **Every outbound action is idempotent.** Actions go out through an outbox with idempotency keys.
6. **Everything is versioned.** The model snapshot, prompt, tool, index, policy and dataset are recorded on every case.
7. **Everything is traced,** with personal data masked at the source.
8. **Open standards at the seams:** OpenTelemetry, MCP, JSON Schema, the S3 API and AMQP.

---

## Architecture

Lanyard is a **durable case workflow with an AI agent inside it**, and both are built on LangGraph:

- **The case workflow (outer layer)** is a LangGraph graph with a Postgres checkpointer. It owns the case states, timers, waiting for people, the policy gate and every outbound action. A case can wait three days for a candidate with no process running.
- **The agent run (inner layer)** is a LangChain v1 `create_agent` with a fixed middleware stack and hard budgets. It plans, calls typed tools and ends by calling `propose_route`. It cannot change a case or reach the outside world by itself.

The full design is in [`docs/architecture.md`](docs/architecture.md), and the decisions are in [`docs/adr/`](docs/adr/).

### System context

```mermaid
flowchart LR
    subgraph People
        CAND["Candidate<br/>(email only)"]
        COORD["Coordinator"]
        LEAD["Compliance lead"]
        ADMIN["Admin"]
        HR["Client HR<br/>(signed link)"]
    end

    L(("Lanyard"))

    subgraph Outside["Outside systems"]
        GMAIL["Gmail API<br/>+ Pub/Sub"]
        LLM["LLM providers<br/>OpenAI · Anthropic"]
        EMB["OpenAI embeddings"]
        MCP["Client systems<br/>over MCP"]
        SLACK["Slack"]
        SHEETS["Google Sheets"]
    end

    CAND -- documents --> GMAIL
    GMAIL <--> L
    COORD & LEAD & ADMIN -- web app --> L
    HR -- sign-off page --> L
    L --> LLM & EMB
    L -- approved actions --> MCP & SLACK & SHEETS
```

### Components

Services are split by **trust level and resource profile**, not by feature. They talk through RabbitMQ commands and events. The only direct HTTP calls are browser to API and workers to the local model server.

```mermaid
flowchart TB
    subgraph Edge
        CADDY["Caddy<br/>TLS · reverse proxy"]
        WEB["Web app<br/>Next.js · shadcn/ui"]
        API["API<br/>Fastify · Zod · Kysely"]
    end

    subgraph Untrusted["Scan network (no internet, no database)"]
        SCAN["Scan worker<br/>ClamAV · PyMuPDF · oletools"]
        CLAM["ClamAV daemon"]
    end

    subgraph Core["Core network"]
        RELAY["Outbox relay"]
        MQ[["RabbitMQ<br/>urgent · normal · bulk lanes<br/>retries · dead letters"]]
        WF["Workflow + agent workers<br/>LangGraph · LangChain v1"]
        SCHED["Scheduler<br/>timers"]
        ACT["Action runner<br/>email · Slack · Sheets · MCP"]
        ING["Ingestion worker<br/>Docling · FastEmbed"]
        MS["Model server<br/>int8 bge-reranker-v2-m3"]
        MCPS["Lanyard MCP server<br/>read-only"]
    end

    subgraph Stores
        PG[("PostgreSQL<br/>cases · checkpoints · audit · RLS")]
        QD[("Qdrant<br/>dense + sparse vectors")]
        S3[("SeaweedFS (S3)<br/>quarantine · clean buckets")]
        VK[("Valkey<br/>cache · rate limits")]
    end

    CADDY --> WEB & API & MCPS
    WEB --> API
    API -- raw files --> S3
    API -- outbox --> PG
    RELAY -- publishes --> MQ
    MQ --> SCAN & WF & ING & ACT
    SCAN <--> CLAM
    SCAN -- clean copy --> S3
    WF <--> PG
    WF --> QD
    WF --> MS
    ING --> QD
    SCHED --> MQ
    API --> VK
```

| Process | Language | Role | Must never |
| --- | --- | --- | --- |
| **API** (`apps/api`) | TypeScript | Webhooks, uploads, login, reads for the UI, SSE stream; publishes commands | Hold case logic, call an LLM or open a file's contents |
| **Web app** (`apps/web`) | TypeScript | Inbox, Live, case review, approvals, people, admin | Hold secrets or reach a worker or a database |
| **Scan worker** (`services/scan`) | Python | Virus scan, true file type, archive and macro checks, image normalisation | Reach the internet or the database, or pass a file when a check errors |
| **Workflow + agent** (`services/workflow`) | Python | Case graph, agent, tools, MCP client, policy gate, timers, actions | Read quarantine, write to Qdrant or skip the gate |
| **Ingestion** (`services/ingestion`) | Python | Parse, chunk, contextualise, embed and index policy documents | Touch cases |
| **Model server** (`services/model-server`) | Python | Local CPU cross-encoder reranker | Be reachable from outside the core network |
| **MCP server** (`services/mcp-server`) | Python | Read-only MCP view of Lanyard for other agents | Write anything |

The workflow worker runs as separate processes per RabbitMQ lane: `workflow-intake`, `-urgent`, `-normal`, `-bulk`, `-decisions` and `-knowledge`. A roster of 25 contractors therefore never delays an urgent case.

### Case lifecycle

Only the workflow changes a case's state, and only after the policy gate has checked the agent's proposal.

```mermaid
stateDiagram-v2
    [*] --> Received: scan.passed
    Received --> Checking
    Checking --> Gate: propose_route
    state Gate <<choice>>
    Gate --> Ready: every condition met
    Gate --> ClientSignoff: client requires sign-off
    Gate --> WaitingOnCandidate: clear rule failure
    Gate --> NeedsReview: anything uncertain
    WaitingOnCandidate --> Checking: new files arrive
    WaitingOnCandidate --> NeedsReview: chase limit reached
    NeedsReview --> Ready: approve
    NeedsReview --> ClientSignoff: approve
    NeedsReview --> WaitingOnCandidate: ask for more
    NeedsReview --> Closed: reject
    ClientSignoff --> Ready: HR approves
    ClientSignoff --> NeedsReview: HR rejects
    Ready --> Closed: placement starts
    Closed --> Checking: admin reopens
    Closed --> [*]
```

The **policy gate** is plain code with 100% branch coverage enforced in CI. A case becomes **Ready** only when all of these hold:

- every required item has evidence;
- every reason cites retrieved text or a code check;
- the required tools were called;
- no field is under its confidence threshold;
- the client allows automatic approval;
- the run did not use the fallback model;
- the client's automation switch is on.

If any of these fails, the case goes down to Client sign-off or Needs review, with the failed conditions as reasons.

### The agent

```mermaid
flowchart LR
    CTX["Starting context<br/>case · client profile · required items · files"] --> M{{"Model<br/>OpenAI primary, Anthropic fallback"}}
    M -- tool calls --> T["Typed tools<br/>(client_id and case_id injected server-side)"]
    T -- results --> M
    M -- propose_route --> V["Schema and citation checks"]
    V --> G["Policy gate (code)"]
    G --> W["Workflow: state change + outbox actions<br/>in one transaction"]
    B["Middleware<br/>call and tool limits · retry · fallback<br/>context editing · run trail"] -.-> M
```

| Tool | Kind | What it does |
| --- | --- | --- |
| `list_attachments` | Read | The case's files, with type, pages and scan result |
| `read_document` | Read (model) | An extractor model behind a tool: one document in, typed JSON with evidence out |
| `search_policy` | Read (retrieval) | Hybrid search over the client's and the shared policies; cited chunks or "no rule found" |
| `get_client_rules` | Read | The client's structured rule set and required items |
| `find_past_placement` | Read | Exact-key lookup of earlier placements |
| `resolve_client`, `resolve_institution`, `check_university` | Read | Entity resolution against known lists |
| `validate_nic`, `check_passport_mrz`, `compare_names`, `check_dates` | Code check | Deterministic checks the model cannot override |
| `draft_email` | Draft | Writes a draft only; sending is an approved action |
| `request_human_review` | Signal | Adds a reason that forces review |
| `propose_route` | Terminal | Ends the run with the structured proposal |

Model roles live in [`config/models.yaml`](config/models.yaml): **agent**, **reader** (document extraction) and **utility**. Each role has a pinned primary model and a fallback from the other provider, plus retry settings, per-model rate limits and a circuit breaker. A run that used the fallback model is marked degraded, and a degraded run never auto-approves.

The agent works in short ReAct steps and leaves notes at decision points. Every model call, tool call, checklist change, proposal and gate verdict is saved as a **run trail** (`agent_run_events`). The trail is streamed live to the Live board and the case page's *Agent steps* tab, and linked to the run's Langfuse trace.

### Retrieval

```mermaid
flowchart LR
    Q["Query<br/>(scoped to the client + shared)"] --> D["Dense<br/>text-embedding-3-large"]
    Q --> S["Sparse<br/>FastEmbed BM25"]
    D & S --> F["Qdrant Query API<br/>RRF fusion + payload filters"]
    F --> R["Cross-encoder rerank<br/>bge-reranker-v2-m3 int8 (CPU)"]
    R --> TH{"Score ≥ threshold?"}
    TH -- yes --> C["Cited chunks"]
    TH -- no --> N["'No rule found'"]
```

Policy documents are parsed with Docling and chunked by section with contextual headers. They are indexed into versioned Qdrant collections behind aliases, so a re-index switches over atomically. Every query is filtered by tenant and client. Isolation tests in CI check that retrieval never crosses clients.

---

## Data flows

### Flow 1: email intake and scan

```mermaid
sequenceDiagram
    autonumber
    participant G as Gmail / webhook
    participant A as API
    participant S3 as SeaweedFS
    participant PG as Postgres
    participant R as Outbox relay
    participant MQ as RabbitMQ
    participant SC as Scan worker
    participant WF as Workflow worker

    G->>A: new message (Pub/Sub push or HMAC-signed webhook)
    A->>A: verify signature, drop duplicate Message-ID
    A->>S3: attachments → quarantine/{tenant}/{upload}/{sha256}
    A->>PG: upload record + scan.requested (outbox), one transaction
    A-->>G: 202 Accepted
    R->>MQ: publish scan.requested
    MQ->>SC: deliver
    SC->>SC: file type allow-list, size and archive limits,<br/>ClamAV, macros, PDF JavaScript, HEIC → re-encode
    alt clean
        SC->>S3: clean copy → clean bucket
        SC->>MQ: scan.passed
    else infected, encrypted, corrupt or unsupported
        SC->>MQ: scan.failed (file stays in quarantine)
    end
    MQ->>WF: case.files_ready
    WF->>PG: match to a case (thread, reference, sender) or open triage
```

### Flow 2: checking and routing

```mermaid
sequenceDiagram
    autonumber
    participant WF as Case workflow
    participant AG as Agent
    participant T as Tools
    participant GT as Policy gate
    participant PG as Postgres
    participant MQ as RabbitMQ
    participant AR as Action runner

    WF->>AG: start run (per-case lock, budgets)
    loop until propose_route or a budget is hit
        AG->>T: read_document · search_policy · code checks
        T-->>AG: typed results with evidence and citations
    end
    AG->>WF: propose_route(route, items, reasons, actions)
    WF->>GT: check the proposal
    GT-->>WF: final route (same or safer)
    WF->>PG: new state + case events + actions in the outbox, one transaction
    PG-->>MQ: action.requested (via the relay)
    MQ->>AR: low-risk actions run, high-risk actions wait for approval
    AR->>AR: send once, store the external ID (idempotency key)
```

### Flows 3 to 5

| Flow | Trigger | Path |
| --- | --- | --- |
| **Human review** | A case lands in Needs review | The reviewer decides each reason → `case.review_decided` → the workflow resumes its paused thread. The correction is saved as a Langfuse score and a dataset candidate. |
| **Client sign-off** | The gate routes to Client sign-off | A signed, single-use, expiring link goes to the client's HR contact. The page shows only what that client may see. The answer comes back as `case.signoff_decided`. |
| **Bulk roster** | A CSV or XLSX attachment | Each row is validated against the roster schema → a batch record + one child case per valid row on the **bulk** lane. Invalid rows are listed with their errors. |
| **Timers** | Reminder, chase limit, review time limit | The scheduler fires `case.timer_fired`, which resumes the case's thread. No process sleeps while a case waits. |
| **Policy ingestion** | A policy is uploaded in the web app | It is scanned → `ingest.requested` → parsed, chunked, embedded and indexed into a new collection version, then the alias is switched. |

**Messaging guarantees.** Every service writes to its own **outbox** inside its business transaction, and a relay publishes it. Every queue has three delayed retry queues and a dead-letter queue. Consumers are idempotent, so a message can be redelivered safely. No message is dropped silently: each one ends as done or dead-lettered.

---

## Tech stack

| Layer | Technology |
| --- | --- |
| **Web app** | Next.js 16 (App Router), React 19, TypeScript, shadcn/ui on Radix, Tailwind CSS, TanStack Query and Table, React Hook Form + Zod, pdf.js |
| **API** | Node.js 22, Fastify 5, Zod 4, Kysely, OpenAPI (Swagger UI), Argon2id sessions, Server-Sent Events |
| **Workers** | Python 3.12, uv, Pydantic v2, SQLAlchemy 2, Alembic, psycopg 3, aio-pika |
| **Agent and orchestration** | LangGraph 1.x (Postgres checkpointer), LangChain v1 `create_agent` + middleware, MCP Python SDK |
| **Models** | OpenAI (primary, Responses API with reasoning summaries) and Anthropic (fallback), pinned snapshots; OpenAI `text-embedding-3-large` |
| **Retrieval** | Qdrant (named dense + sparse vectors, RRF fusion), FastEmbed BM25, `bge-reranker-v2-m3` int8 on CPU |
| **Documents** | Docling, PyMuPDF, pillow-heif, python-magic, oletools, openpyxl, RapidFuzz |
| **File safety** | ClamAV + freshclam on an isolated network |
| **Data stores** | PostgreSQL 18 (row-level security, `security_barrier` views), Qdrant, SeaweedFS (S3 API), Valkey |
| **Messaging** | RabbitMQ 4 (lanes, priorities, retries, dead letters), transactional outbox |
| **Integrations** | Gmail API + Google Pub/Sub, Google Sheets, Slack, MCP (client systems in, a read-only Lanyard server out) |
| **Observability** | OpenTelemetry, Langfuse (self-hosted: traces, prompts, scores, datasets), Prometheus, Grafana, Tempo, Loki |
| **Evaluation** | pytest evaluators, ranx, DeepEval (judge), promptfoo (red team), Locust (load) |
| **Testing** | pytest, Vitest, Testcontainers, Schemathesis, Playwright |
| **Contracts** | Pydantic models → JSON Schema → generated TypeScript types and Zod schemas |
| **Tooling** | Turborepo, pnpm, uv workspaces, Ruff, mypy (strict), ESLint, Prettier, pre-commit |
| **CI/CD and infra** | GitHub Actions (every action pinned to a SHA), GHCR, gitleaks, Trivy, pip-audit, npm audit, Bandit, Docker Compose, Caddy, SOPS + age, systemd |

---

## Repository layout

```text
.
├── apps/
│   ├── api/                 # Fastify API: intake, auth, cases, review, people, admin, SSE stream
│   └── web/                 # Next.js app: inbox, live, cases, approvals, people, admin, sign-off
├── services/
│   ├── scan/                # Scan worker (ClamAV, file type, archives, macros, images)
│   ├── workflow/            # Case graph, agent harness, gate, actions, timers, roster, MCP client
│   ├── ingestion/           # Policy ingestion into Qdrant
│   ├── model-server/        # Local reranker
│   ├── mcp-server/          # Read-only Lanyard MCP server
│   └── fake-orbit-mcp/      # Stand-in for a client's ticketing system (demo)
├── tools/                   # Agent tools: registry, read_document, search_policy, checks, resolvers
├── packages/
│   ├── contracts/           # Pydantic contracts, the single source of truth, plus codegen
│   ├── db/                  # Alembic migrations, seeds, purge and retention jobs
│   ├── py-common/           # Messaging, storage, LLM factory, telemetry, masking
│   └── ts-common/           # Generated TS types and Zod, OpenTelemetry setup
├── prompts/                 # Versioned prompt sources (agent, reader, drafts, RAG, judge)
├── config/                  # models.yaml, per-client settings, shared rules
├── data/                    # Synthetic policies, sample documents, bad-day files, reference lists
├── eval/                    # Datasets, baselines, red team, load, mutation tests, reports
├── deploy/                  # Compose files, Caddy, RabbitMQ, OTel, Grafana, systemd, scripts, SOPS env
├── scripts/                 # Demo, dev and prompt scripts
└── docs/                    # Architecture, ADRs, product docs, build specs
```

---

## Getting started

### Prerequisites

| Tool | Version |
| --- | --- |
| Docker with Compose v2 | Recent; give it about 8 GB of RAM (ClamAV alone needs about 3 GB) |
| Python | 3.12, with [uv](https://docs.astral.sh/uv/) ≥ 0.10 |
| Node.js | 22, with pnpm (via Corepack) |
| GNU Make | any |
| An OpenAI API key | Needed for the agent, extraction and embeddings. An Anthropic key is optional (it enables the fallback). |

### Quick start

```sh
git clone <this-repo> lanyard && cd lanyard

make setup                  # uv sync, pnpm install, pre-commit hook
cp .env.example .env        # optional: `make up` creates it with local dummy values
#   then set OPENAI_API_KEY (and ANTHROPIC_API_KEY) in .env

make up                     # stores, ClamAV, API, workers, web; waits until healthy
make migrate && make seed   # schema, roles, checkpoint tables, demo agency, clients and users
make ingest-demo            # index data/policies and the entity lists into Qdrant
make ops-up                 # optional: Langfuse, Grafana, Prometheus, Tempo, Loki
```

The first ClamAV start downloads signatures and takes a few minutes. `make ps` shows every service's health, and `make logs SERVICE=workflow-normal` follows one service's logs.

### Local URLs

| Service | URL |
| --- | --- |
| Web app | <http://localhost:3000> |
| API + OpenAPI docs | <http://localhost:4000/v1/docs> |
| Mailpit (outgoing email) | <http://localhost:8025> |
| RabbitMQ console | <http://localhost:15672> |
| Qdrant dashboard | <http://localhost:6333/dashboard> |
| Langfuse (after `make ops-up`) | <http://localhost:3300> |
| Grafana (after `make ops-up`) | <http://localhost:3301> |
| Lanyard MCP server | <http://localhost:8095> |

The demo users and their roles are created by `make seed`. See `packages/db/src/lanyard_db/seed/`.

### Developing

```sh
make dev            # API and web app in watch mode against the local stack
make gen            # after changing a contract: JSON Schema, TS types and Zod
make check          # Ruff, ESLint, Prettier, mypy (strict), TypeScript, unit tests
make help           # every target
```

---

## Configuration

Settings come from environment variables. `.env.example` lists every setting with a safe dummy value. Locally, `.env` is layered on top of it, so a `.env` made before a new setting was added keeps working.

| Area | Key settings |
| --- | --- |
| Models | `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`; roles and fallbacks in `config/models.yaml` |
| Agent | `WORKFLOW_AGENT`, `AGENT_SHOW_THOUGHTS`, `AGENT_TRACE_THOUGHTS`, `AGENT_THOUGHT_MAX_CHARS`, `AGENT_RUN_EVENTS_MAX` |
| Prompts | `PROMPTS_SOURCE` (`local` reads `prompts/`, otherwise Langfuse's production label) |
| Email | `GMAIL_*` (mailbox, Pub/Sub topic and subscription, push audience); the mailbox can also be connected from the app with OAuth |
| Observability | `OTEL_*`, `LANGFUSE_*` |
| Clients | `config/clients/*`: automation switch, auto-approval, sign-off, reminder intervals, chase limits, urgent window |

In production the same files are layered with a SOPS-encrypted env file (`deploy/env/production.sops.env`), which is decrypted in memory, one command at a time. No secret is ever committed.

---

## Running the demo

The demo agency, **TalentBridge** (Colombo and London), places contractors at three clients:

| Client | Strictness | Auto-approval | Hand-off when Ready |
| --- | --- | --- | --- |
| **Lumio** (Colombo) | Light | Allowed | Sheet row + Slack message |
| **Orbit Telecom** (Colombo) | Medium | Allowed; some items may stay pending until day 14 | Ticket through MCP |
| **Northbank Financial** (London) | Strict | Never | Right-to-work check, HR sign-off, secure email |

```sh
make demo-reset       # clear cases, re-seed with dates relative to today
make demo-act1        # Kasun's PDF: Ready for Lumio
make demo-twist       # the same PDF for Northbank: Needs review, with cited reasons
make demo-act2        # Priya's phone photos for Northbank: BRP not accepted, consent missing, urgent
make demo-act2-reply  # Priya replies with her share code
make demo-act3        # Orbit's roster of 25 contractors on the bulk lane
make demo-bad-day     # EICAR, a corrupt PDF, an unsupported format, hidden prompt-injection text
```

To send any file yourself:

```sh
make send-email FILE=path/to/document.pdf FROM=priya.nair@example.test SUBJECT="My documents"
```

---

## Testing and evaluation

| Command | What it runs |
| --- | --- |
| `make check` | Lint, types and unit tests (pytest + Vitest via Turborepo) with the scripted fake LLM |
| `make test-integration` | Integration tests against real Postgres, RabbitMQ, Qdrant and others (Testcontainers) |
| `make test-stack` | API route tests against the running stack |
| `make test-e2e` | Playwright smoke test of the web app |
| `make gate-coverage` | The policy gate's branch coverage (must be 100%) |
| `make eval-smoke` / `make eval` | The evaluation on the synthetic dataset: every case 3 times, a retrieval-off pass, a judge and gates |
| `make eval-retrieval` | recall@5, MRR and nDCG for dense, hybrid and hybrid + rerank |
| `make eval-redteam` | promptfoo indirect prompt injection through intake; fails if any attack succeeds |
| `make eval-mutation` | Breaks one gate rule in a throwaway image; passes only if the evaluation then fails |
| `make eval-load` | Locust load test per lane with the agent switched off |

The **absolute gates** are 0 wrong-Ready decisions, 0 missed legal problems, 0 cross-client leaks, every security case blocked, and every cited chunk actually retrieved. The other measures are compared with the baseline in `eval/baselines/main.json`. Details are in [`eval/README.md`](eval/README.md).

Real model calls happen only in `make eval`. Every other test uses a scripted fake LLM.

---

## Observability

- **One trace per case** across the API, workers and the agent (OpenTelemetry → collector → Langfuse and Tempo).
- **Langfuse** holds the agent view: every model call with its prompt version, tokens, cost and masked reasoning summary; scores from reviewer corrections; datasets and experiments; and versioned prompts, released only through the evaluation gate (`make prompts-publish`, then promotion by CI).
- **Grafana** holds the system view: queue depth and age per lane, dead letters, scan outcomes, route mix, gate downgrades, model fallbacks and cost per case, with alerts.
- **Logs** go to Loki, with identity, passport and bank numbers, dates of birth, emails and phone numbers masked before any log line is written.

---

## Security

- **Scan-first, fail-closed** file handling, on an isolated network with no internet or database access.
- **Tenant isolation**: row-level security on every tenant table, set per transaction. The API reads through `security_barrier` views. `client_id` and `case_id` are injected into tool calls on the server side, so the model cannot ask for another client's data.
- **Prompt-injection defence**: document text, email bodies and MCP tool output are treated as data. The agent has no write tools. The gate is code. A promptfoo red team runs in CI.
- **Human approval** for every irreversible or external action. Every action is exactly once, through the outbox.
- **Least privilege**: each service connects with its own database role and bucket credentials. Admin hosts sit behind basic auth and an optional IP allow-list.
- **Audit**: append-only `case_events` and `audit_log`, enforced by triggers.
- **Supply chain**: pinned dependencies and action SHAs, Renovate, gitleaks, Trivy, pip-audit, npm audit and Bandit in CI.
- **Retention**: a per-client document retention job (`make retention-run`).

---

## Deployment

Production runs on **one VM with Docker Compose**. Caddy is the only process the internet reaches.

```mermaid
flowchart LR
    U["Users · Gmail push · HR links"] -->|HTTPS| CADDY["Caddy"]
    subgraph VM["VM (Docker Compose)"]
        CADDY --> WEB["web"] & API["api × 2"] & MCPS["mcp-server"]
        CADDY -.->|basic auth| OPS["Langfuse · Grafana · pgAdmin<br/>RabbitMQ · Qdrant · Mailpit"]
        API & WEB --- CORE["workers · scheduler · action-runner<br/>outbox-relay · model-server"]
        CORE --- STORES[("Postgres · Qdrant · RabbitMQ<br/>SeaweedFS · Valkey")]
        CORE -->|allow-listed| EGRESS["egress proxy"]
    end
    EGRESS --> EXT["OpenAI · Anthropic · Google · Slack"]
```

**The release flow:**

1. A pull request runs the `pr` workflow: lint, types, unit tests, contract drift, Testcontainers integration tests, security scans, Playwright and an evaluation smoke test.
2. A merge to `main` builds and pushes the images to GHCR.
3. Pushing a tag `vX.Y.Z` runs the release check. Running `release.yml` deploys behind the *Production* environment's approval.
4. `deploy.sh` runs the migrations, then a rolling restart, then health checks. Releases are kept under `/opt/lanyard/releases/<sha>`, so a rollback is a symlink switch.

Encrypted nightly backups run as a systemd timer. The full runbook covers a fresh VM, the mailbox connection, backups and restore, network rules and clearing case data: [`deploy/README.md`](deploy/README.md).

---

## Documentation

| Document | What it covers |
| --- | --- |
| [Architecture](docs/architecture.md) | The complete design, in 28 sections |
| [Decision records](docs/adr/) | Why each major choice was made (ADR-0031 onwards) |
| [Product](docs/product/) | The brief, PRD and build scope |
| [Build specs](docs/specs/README.md) | Every spec, phase, gate and its status |
| [Deployment runbook](deploy/README.md) | Operating the hosted instance |
| [Evaluation](eval/README.md) | The dataset, metrics and gates |

## Project status

Lanyard was built spec by spec in seven phases, from the foundation through intake, intelligence, people and flows, quality, shipping and product work. It is deployed and running. See the [spec index](docs/specs/README.md) for each spec's status and what is still open.

## Licence

[MIT](LICENSE)
