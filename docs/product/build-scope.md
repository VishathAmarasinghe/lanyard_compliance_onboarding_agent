# Lanyard — Build Scope (72 hours)

Nov 26, 2026 · @Vishath

## Scope at a glance

The three demo acts run end to end before anything else is built, and every scope is sized to fit about 50 working hours inside the 72.

**The boundary rule.** A capability is built in full only if the video or the brief's "What we're looking at" list needs it. Everything else is built simply, left as a stub with its hook in place, or documented as out of scope.

**Where the time goes.** The hard parts get the hours, because they are what reviewers judge:

- extraction with evidence
- knowledge and rules (RAG)
- decisions and routing
- human review
- failure handling
- evaluation

The easy parts stay deliberately simple: login, admin screens, styling.

**Scope levels**

| Level | Meaning |
| --- | --- |
| Full | Built, tested and shown in the video |
| Simple | Built and working end to end, with the minimum interface |
| Stub | Interface or hook in place, behaviour documented, not implemented |
| Out | Not built; listed with a reason and a "later" note |

**Priorities**

| Priority | Meaning |
| --- | --- |
| Must | Needed for the video or for one of the brief's criteria. Never cut. |
| Should | Strengthens the submission; cut only if behind |
| Could | Only if time remains after the definition of done is met |

**Time budget.** 72 hours of wall-clock time, minus sleep and a submission buffer, leaves about 50 working hours. The plan in this document assumes 50.

## Scope map

The system splits into 26 scopes on three planes: admin configures, the runtime works each case, and the platform applies to both.

&#91;embedded content: scope map · 3 planes, 26 scopes\]

The agent core (reading, verification and decision) gets the most build hours. Each scope's boundaries are in the tables below.

## Runtime scopes (R1 to R11)

The runtime is the agent's own work on one case, from email to Ready, and it gets most of the hours.

| ID | Scope | In this build | Not in this build | Level · Priority |
| --- | --- | --- | --- | --- |
| R1 | Email intake | One real inbox through a webhook or trigger; one or more attachments; same email twice gives no duplicate; reply when there is no attachment | Other channels (portal, WhatsApp, chat) | Full · Must |
| R2 | File safety and preparation | Virus scan of every file, including files inside ZIPs, before anything opens it; infected files quarantined; real file type from content; size and count limits; ZIP one level deep; HEIC converted; password-protected files detected; macros refused; file-sharing links detected with a reply asking for attachments | Downloading from file-sharing links; running suspicious files in a sandbox | Full · Must |
| R3 | Case matching and case management | Match on sender, placement records and content; replies join the open case; one case per spreadsheet row; case states and full history; unsure match goes to review | Matching across several email addresses for one person | Full · Must |
| R4 | Document understanding | 9 document types recognised; one PDF split into several documents; fields extracted with source, confidence and status; photos that are rotated, glared or blurred | Handwriting-heavy documents and documents in Sinhala or Tamil (flagged to review, not read) | Full · Must |
| R5 | Verification | Code-only checks (NIC birth date, passport check digits, dates, formats); knowledge lookups for policy rules; reference lookups (universities, holidays); past-placement lookup | Checks against outside services such as university registries | Full · Must |
| R6 | Decision | Three routes; client risk appetite; priority by start date; reasons and rule citations on every flag | Learning thresholds automatically from reviewer decisions | Full · Must |
| R7 | Acting | Agency database record; Slack message; Lumio spreadsheet; Orbit ticket through an MCP connection; Northbank email to a test inbox | Real client systems or credentials | Full for database, Slack and spreadsheet; Simple for the others · Must |
| R8 | Candidate communication | Drafted emails from per-client templates and tone; sent only after approval; replies routed back through R3 | Emails in other languages; automatic sending without approval | Simple · Must |
| R9 | Follow-ups and timers | Reminder and escalation rules written in settings; one scheduled check that moves stale cases to review | Calendar-aware working days beyond the holiday tool | Simple · Should |
| R10 | Human in the loop | Review queue sorted by urgency; reasons, evidence and rule shown; correct a value; approve or edit a drafted email; batch approval; case continues after the decision | Rich document viewer with highlights on the page | Simple (plain screen, full behaviour) · Must |
| R11 | Client sign-off | Approve or reject link sent by email to the client's HR for strict clients | A client portal | Simple · Should |

## Admin and configuration scopes (A1 to A8)

Admins configure clients, knowledge, rules, data, connections and tools; in this build that is mostly files and simple screens, because what matters is what the agent does with them.

| ID | Scope | In this build | Not in this build | Level · Priority |
| --- | --- | --- | --- | --- |
| A1 | Client set-up | A client is a folder of files: settings, policy documents, templates, connections. A simple admin page lists clients and shows their settings. Adding a fourth client is shown live. | Self-service client sign-up; editing settings in a form | Simple · Must (live fourth client: Could) |
| A2 | Client knowledge ingestion | Upload or drop a client's policy documents (PDF, DOCX, Markdown). They are split into sections, indexed and tagged with the client and a version. Re-ingesting creates a new version. | Pulling policies automatically from a client's Confluence, Drive or SharePoint | Full · Must |
| A3 | General knowledge ingestion | Same pipeline for shared knowledge: UK right-to-work summary, Sri Lankan document requirements, the TalentBridge standard. Tagged as shared and versioned. | Automatic monitoring of law changes | Full · Must |
| A4 | Rules and settings | One validated settings file per client: required documents by country and contract type, auto-approval threshold, sign-off requirement, retention, tone, destinations, enabled tools, allowed MCP tools. Invalid settings are rejected with a clear message. | A rule-editing screen; testing a rule change against past cases | Full · Must |
| A5 | Reference data | Recognised universities with alternative names; Sri Lankan public holidays; bank branch codes. Loaded from files. | Live feeds for these lists | Simple · Must |
| A6 | Agency records | Seeded candidates, placements and past placements; new placements created from joiner spreadsheets | Integration with a real applicant tracking system | Simple · Must |
| A7 | Connectors and MCP connections | Per-client destinations in settings. An MCP connection registry: server address, authentication, allowed tools and approval rule for each client. One real MCP connection in the demo: a small mock of Orbit's ticket system, built as an MCP server. | OAuth sign-in flows for third-party MCP servers; a connector marketplace | Simple · Must |
| A8 | Agent tools | A tool registry: each tool declares its inputs, outputs, risk level and whether it needs approval, and is switched on per client. The public-holiday tool is added live. Lanyard's read-only tools (case status, policy lookup) are also offered as an MCP server. | Tools uploaded by admins at runtime without a code change | Full · Must (MCP server: Should) |

## Platform scopes (P1 to P7)

Platform scopes apply to everything; login stays simple, while security, client separation, traceability and evaluation are built properly because reviewers will test them.

| ID | Scope | In this build | Not in this build | Level · Priority |
| --- | --- | --- | --- | --- |
| P1 | Login and access | Email and password login; two roles (coordinator, admin); each coordinator sees only their assigned clients; seeded demo users | Single sign-on, multi-factor login, password reset by email | Simple · Must |
| P2 | Client separation | Every case, document, knowledge lookup and tool call is limited to one client; an automated test tries to reach another client's data and must get nothing | Separate databases per client | Full · Must |
| P3 | Privacy and retention | Identity numbers, bank details and dates of birth masked in logs and Slack; retention deletion per client, run on demand; all demo data synthetic and watermarked | Requests from candidates to see or delete their data | Simple · Must |
| P4 | Observability and audit | Full case history (who or what did what, when, with which rule version); trace of every model and tool call; time and cost per case and per client | Alerting and monitoring dashboards | Full · Must |
| P5 | Evaluation | About 30 synthetic placements with correct answers, including security cases; field accuracy, routes, wrong Ready decisions, with vs. without knowledge; run with one command; results in the README | Load test with 200 placements (Could); comparing several models | Full · Must |
| P6 | Delivery | Public repository; one-command local start; README with scope, decisions and results; workflow exports if a workflow tool is used; the video | Hosted deployment (Could); infrastructure as code | Simple · Must |
| P7 | Security | Virus scanning of every file before it is opened, failing closed if the scanner is down; archive and file-type protections; defences against instructions hidden in documents; outgoing email only to addresses already on the case; webhook signature check; secrets kept out of code, logs and traces; security cases in the evaluation set | Penetration testing; running files in a sandbox; data-loss prevention tools | Full · Must |

## Four kinds of configuration

Everything an admin adds is one of four kinds, and each kind lives where it can be used reliably. This boundary keeps the RAG meaningful and the rules predictable.

| Kind | Example | Where it lives | How the agent uses it | Scopes |
| --- | --- | --- | --- | --- |
| Knowledge | "A provisional degree plus a university letter is accepted for 30 days" | Vector store, tagged by client (or shared) and version | Retrieved to interpret edge cases, find acceptable alternatives and quote the exact rule behind a flag | A2, A3 |
| Rules and settings | "Northbank requires background-check consent"; "Lumio allows automatic approval above 0.9" | Validated settings file per client | Enforced the same way every time; easy to test | A4 |
| Reference data | Recognised universities, public holidays, bank branch codes, past placements | Lookup tables | Matched exactly or by alternative names | A5, A6 |
| Tools and connections | Public-holiday check; Orbit's ticket system over MCP; Slack | Tool registry and MCP connection registry, switched on per client | Called by the agent within each client's allowed list | A7, A8 |

**Why not put everything in one place?**

- If the rules lived only in the vector store, the same case could get different answers on different days.
- If everything lived in settings, the knowledge base would be decoration.

The split gives consistent hard rules, plus RAG where reading and interpretation add real value.

**Versioning.** Knowledge and settings are versioned. Every case records the version of each policy and setting it used, so a decision can be explained later even after the rules change.

## MCP and tools

MCP is in scope in both directions: Lanyard connects to outside systems as an MCP client, and offers its own read-only tools as an MCP server. Every tool call, built-in or MCP, passes the same permission and approval rules.

**Lanyard as an MCP client (Must)**

- An admin registers an MCP connection per client: server address, authentication, the tools allowed for that client, and which of them need approval.
- The agent sees only the allowed tools for the case's client.
- Calls have a timeout and limited retries, and failures go to review.
- Every call is recorded in the case history and trace.
- Results are treated as data, never as instructions.
- **Demo:** a small mock of Orbit's ticket system, built as an MCP server, receives a ticket when an Orbit case is Ready.

**Lanyard as an MCP server (Should)**

- Read-only tools: case status, cases needing review, policy lookup.
- An assistant such as Claude Desktop can ask "What is blocking Priya's start?" and get an answer drawn from the case record.
- No write tools are offered over MCP in this build.

**The tool registry (Must)**

Each tool declares its inputs, outputs, kind, risk and approval need, and is switched on per client.

| Tool | What it does | Kind | Needs approval |
| --- | --- | --- | --- |
| Match placement | Find the candidate, client and placement for an email | Read | No |
| Look up policy | Search client and shared knowledge for a rule | Read | No |
| Look up reference data | Universities, holidays, bank branch codes | Read | No |
| Find past placement | Find a returning candidate's earlier record | Read | No |
| Validate NIC / passport | Code-only format and check-digit checks | Check | No |
| Create placement record | Write the case result to the agency database | Write, internal | No |
| Send Slack message | Notify the hiring manager (masked) | Write, internal | No |
| Update client spreadsheet | Lumio's destination | Write, external | Per client settings |
| Create ticket (MCP) | Orbit's destination | Write, external | Per client settings |
| Draft candidate email | Prepare a request or welcome email | Draft | No |
| Send email | Send an approved email | Write, external | Yes, always |
| Request client sign-off | Send Northbank's approval link | Write, external | Coordinator triggers |
| Check public holiday | Added live in the video | Check | No |

**Adding a tool, live.** Write the tool with its declared inputs, outputs and risk. Register it, switch it on in a client's settings, and re-run a case. The new tool appears in the trace and in the MCP server's tool list. The target is under about 30 lines with no change to the agent's core.

**Rehearsed backup tools for the interview:** bank branch-code lookup (a check) and booking a day-one induction slot (an action).

## Security (P7)

Every file is treated as hostile until it has been scanned, and every piece of outside text is treated as data, never as instructions.

**Files**

- Every attachment, every file inside a ZIP and any file fetched later is virus-scanned before it is parsed, converted or shown to the model.
- An infected file is quarantined unopened. It never reaches the model or the case's documents. The coordinator is alerted, the sender gets a neutral request to resend, and the event goes into the case history.
- If the scanner is unavailable or its signatures are out of date, Lanyard fails closed: the case waits and nothing unscanned is processed.
- Archive limits guard against ZIP bombs: one level of nesting, a maximum unpacked size, a maximum file count and a compression-ratio limit.
- File type is judged by content, not by name. Programs and macro-enabled documents are refused. Scripts and embedded files inside PDFs never run.
- **Demo:** the standard EICAR antivirus test file (harmless, recognised by every scanner) is attached in the bad-day clip and is quarantined.

**Outside text and the agent**

- Email and document text is data only. Nothing inside a document can change Lanyard's rules, settings or tools.
- Suspected hidden instructions are flagged and the case goes to review.
- Tools are limited per client, and high-risk actions need approval (A8).
- Outgoing email goes only to addresses already on the case, never to an address found inside a document.
- Model output is checked against the expected structure before anything uses it.

**Intake and access**

- Webhook calls must carry the email provider's valid signature; others are rejected.
- Sender authentication results (SPF and DKIM) are recorded, and unknown senders go through case matching and review. *(Should)*
- Each sender is rate-limited. *(Should)*
- Login, roles and client separation are covered by P1 and P2.

**Secrets and data**

- API keys and connection credentials, including MCP credentials, live in environment settings or a secret store, never in code, logs or traces.
- Sensitive values are masked (P3), and every action is in the audit history (P4).

**Proof**

The evaluation set includes security cases, and each must be blocked or flagged:

- the EICAR test file
- a ZIP bomb sample
- a PDF with hidden instructions
- a spreadsheet formula
- a file whose name does not match its content

## Explicitly out of scope

These are left out on purpose, each for a stated reason, so the hours go to what the brief judges.

| Out of scope | Why | Later? |
| --- | --- | --- |
| Screening, ranking or rejecting candidates | Lanyard starts after the offer; screening raises fairness concerns and is not the problem being solved | No |
| Performing statutory checks (for example the UK online right-to-work check) | The law expects the employer to do it; Lanyard prepares, flags and blocks Ready until a person records it | No |
| Detecting professional forgeries | Needs specialist forensics; Lanyard checks consistency, validity and completeness | Possibly, via a specialist service as a tool |
| Real client systems and credentials | Demo uses the agency database, a real spreadsheet, Slack, and mock destinations behind the same interfaces | Yes, as connectors |
| Single sign-on, multi-factor login, password reset | Not what the brief judges; simple login is enough | Yes |
| Candidate self-service portal | Email is the channel in the brief | Yes |
| Documents in Sinhala or Tamil, handwriting-heavy documents | Accuracy cannot be proven in 72 hours; flagged to review instead | Yes |
| Applicant tracking system integration | Placements are seeded or created from spreadsheets | Yes, as a connector |
| Automatic policy sync from Confluence, Drive or SharePoint | Upload covers the brief; sync adds connector work without new value for the demo | Yes, through MCP |
| Agent-to-agent (A2A) delegation | MCP covers tool connections in this build | Yes |
| Fine-tuning models | Not needed for the accuracy targets; evaluation comes first | Only if evaluation shows a need |
| Production deployment with Kubernetes or infrastructure as code | One-command local start is enough to judge; a simple hosted instance is a Could | Yes |
| Billing clients for processing | Cost per client is recorded (P4), not invoiced; the brief also excludes invoices | Possibly |

## Alignment with the brief and the role

Every item the brief judges, and every main responsibility in the job description, maps to at least one Must scope with something visible in the video or the README.

**The brief**

| Brief item | Scopes | Where a reviewer sees it |
| --- | --- | --- |
| Email intake by webhook or trigger | R1, R2 | A real email starts every act |
| Structured JSON, accurate, handles messiness | R4, R5 | Output JSON with source and confidence per value; Act 2 photos; Act 3 spreadsheet; accuracy in the README |
| RAG that adds real value | A2, A3, R5 | Same documents, different client, different result; the BRP rule; with vs. without knowledge results |
| Routing and action | R6, R7 | Act 1 goes to Ready and updates the database, spreadsheet and Slack |
| Human review when unsure | R10, R11 | Act 2 review, approval and continuation |
| Things going wrong | R2, R3, R4 | The bad-day clip, including a quarantined infected test file; edge and security cases in the evaluation set |
| Agent harness, tools, adding a tool | A7, A8 | Tool registry, the MCP connection, the public-holiday tool added live |
| Does it work end to end | All Must scopes | Three acts run from real emails |
| Architecture and code | P6 | README decisions and structure (detailed in the architecture document) |
| Scalability | R3, R6, P4 | Act 3 parallel cases, urgency ordering, cost per case; load test if time |
| Extensibility | A1, A4, A7, A8 | New client by files, new tool, new MCP connection |
| Repo, workflow exports, video | P6 | Submission |

**The job description**

| Responsibility | Scopes |
| --- | --- |
| Tool-using agents and workflow state machines that retrieve knowledge and act across systems | R3 to R7, case states |
| End-to-end automation: document processing, webhooks, scheduling, branching, error handling | R1, R2, R6, R9 |
| Integration with email, Slack, databases and ticketing through tool calling and MCP | R7, R8, A7, A8 |
| Reliability: tool schemas, input validation, retries, fallbacks | A4, A8, R2 |
| RAG pipelines grounded in company knowledge | A2, A3, R5 |
| Guardrails: policy constraints, tool access control, human approval for high-risk actions | A8, P2, P7, R8, R10 |
| Evaluation and observability: accuracy, failure modes, traces, cost | P4, P5 |
| Deployment and delivery | P6 |
| Documenting capabilities and limits; explaining to non-technical people | PRD, this document, README, video |
| Security: authentication, authorisation, least privilege, audit logging (preferred) | P1, P2, P4, P7 |
| Regulated-industry awareness (preferred) | UK right-to-work handling, P3 |

## 72-hour build plan

The build runs in six phases with a gate at the end of each. The gate that matters most is Act 1 running end to end by hour 24.

&#91;embedded content: build plan · 6 phases, 5 gates\]

Hours are wall-clock from the start of the task. The phases leave room for sleep within the 50 working hours. A missed gate triggers the cut lines below.

## Definition of done

The submission is done when every item below is ticked; anything else is extra.

**Demo**

- [ ] Act 1 runs from a real email: Kasun at Lumio reaches Ready; database, spreadsheet and Slack updated
- [ ] The same PDF for Northbank reaches Needs review, quoting Northbank's rules
- [ ] Act 2 runs: photos read, names matched, BRP rule quoted, marked urgent, drafted email approved, case continues after the reply, client sign-off requested
- [ ] Act 3 runs: 25 cases from one spreadsheet; duplicates merged; returning candidate linked; formula neutralised; batch approval works
- [ ] An Orbit case creates a ticket through the MCP connection
- [ ] Bad-day clip: no attachment, corrupted file, password-protected file, unsupported format, ZIP, hidden instructions, infected test file quarantined
- [ ] The public-holiday tool is added live and changes a decision

**Quality**

- [ ] Every extracted value in the output JSON has a source, confidence and status
- [ ] Evaluation runs with one command; README shows accuracy, wrong Ready decisions, with vs. without knowledge, cross-client leakage, and every security case blocked or flagged
- [ ] Every case shows its history, trace, rule versions and cost
- [ ] Coordinator and admin logins work; a coordinator sees only their clients

**Submission**

- [ ] README covers scenario, scope, key decisions, how to run, results and known limits
- [ ] Public repository with a clean commit history, plus workflow exports if a workflow tool is used
- [ ] Video of 6 to 8 minutes recorded and linked
- [ ] Submitted with at least 2 hours to spare

## Cut lines

If a gate is missed, cut from the top of this list until the plan fits again; never cut from the protected list.

**Cut in this order**

1. Load test with 200 placements (P5)
2. Adding a fourth client live (A1)
3. Hosted deployment (P6)
4. Lanyard as an MCP server (A8); the MCP client connection stays
5. Scheduled follow-ups (R9); keep them as documented rules
6. Client sign-off by email link (R11); the coordinator records the client's approval instead
7. Northbank's email destination; the result is recorded on the case only

**Never cut**

- The three acts running end to end from real emails
- Source, confidence and status on every extracted value
- Knowledge lookups and the same-documents, different-client run
- Review with corrections and approvals, and the case continuing afterwards
- Bad-file handling
- Virus scanning and the other file-security checks (P7)
- The live tool extension and the MCP client connection
- Evaluation with vs. without knowledge
- The client separation test

**Time rule.** If Act 1 does not run end to end by hour 24, stop adding scope and cut from the top of the list.

## Assumptions and open questions

**Assumptions**

- One person builds it, with AI-assisted development tools.
- The plan uses hours from the start of the 72-hour clock (hour 0), because the exact start time is set by the task email.
- An LLM provider that can read images and return structured output is available, with a small budget for testing and evaluation.
- A real inbox and a Slack workspace are available for the demo.
- All people, clients, policies and documents are fictional and synthetic. Legal rules referenced are real.
- The scenario, requirements and acceptance details are in the PRD. This document sets the boundaries only.

**Open questions (answered in the architecture document)**

- Which email provider delivers the webhook or trigger?
- Which LLM provider and models, and which vector store and database?
- Is a workflow tool used for intake and actions? If so, its export is part of the submission.
- Is the video recorded locally or against a hosted instance?
