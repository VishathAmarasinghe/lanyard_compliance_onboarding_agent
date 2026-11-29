# Lanyard specs — index

Lanyard is built in 30 specs across seven phases (phase 6 follows the submission). An agent implements one commit point at a time; you review it and make the commit yourself; each phase ends at a gate you can demo.

Every spec says what to build, which paths it may touch, how to prove it works, and the exact commits that land it. The design behind each spec is in `docs/architecture.md`; specs cite its section numbers (§1 to §28) instead of repeating it.

| File | Contains |
| --- | --- |
| `RULES.md` | Agent rules, document precedence, definition of done, commit conventions |
| `GATES.md` | Gate checklists, tags and cut lines |
| `REVIEW.md` | Gaps and conflicts found against the PRD, scope and architecture, and where each was placed |
| `_template.md` | The spec template |
| `lanyard-specs.md` | The original, unsplit specs document |

## Build order and status

Work top to bottom: a phase starts only when the gate above it passes, and inside a phase each spec's "Depends on" line sets the order. Status values: `Not started`, `In progress`, `Done`.

| Spec | Name | Phase | Depends on | Stream | Status |
| --- | --- | --- | --- | --- | --- |
| [SPEC-00](phase-0-foundation/SPEC-00-repo-bootstrap.md) | Repository bootstrap | 0 | — | You | Done |
| [SPEC-01](phase-0-foundation/SPEC-01-contracts.md) | Contracts | 0 | 00 | You | Done |
| [SPEC-02](phase-0-foundation/SPEC-02-local-infrastructure.md) | Local infrastructure | 0 | 00 | Platform | Done |
| [SPEC-03](phase-0-foundation/SPEC-03-database-schema.md) | Database schema | 0 | 02 | Python | Done |
| [SPEC-04](phase-0-foundation/SPEC-04-python-platform.md) | Python platform | 0 | 01, 03 | Python | Done |
| **Gate A** | `make up` and `make check` pass; exactly-once messaging | | | | `v0.1.0` |
| [SPEC-05](phase-1-intake-and-scan/SPEC-05-api-skeleton.md) | API service skeleton | 1 | 01, 03 | TypeScript | Done |
| [SPEC-06](phase-1-intake-and-scan/SPEC-06-email-intake.md) | Email intake and upload | 1 | 05 | TypeScript | In progress |
| [SPEC-07](phase-1-intake-and-scan/SPEC-07-scan-worker.md) | Scan worker | 1 | 02, 04 | Python | Done |
| [SPEC-08](phase-1-intake-and-scan/SPEC-08-web-shell.md) | Web app shell | 1 | 05 | TypeScript | Done |
| [SPEC-09](phase-1-intake-and-scan/SPEC-09-workflow-skeleton.md) | Case workflow skeleton | 1 | 04, 07 | Python | Done |
| **Gate B** | EICAR rejected; a clean PDF becomes a case in the inbox | | | | `v0.2.0` |
| [SPEC-10](phase-2-intelligence/SPEC-10-model-layer.md) | Model layer | 2 | 04 | Python | Done |
| [SPEC-11](phase-2-intelligence/SPEC-11-extraction.md) | Extraction | 2 | 01, 10 | Python | Done |
| [SPEC-12](phase-2-intelligence/SPEC-12-knowledge-ingestion.md) | Knowledge ingestion | 2 | 07, 10 | Python | Done |
| [SPEC-13](phase-2-intelligence/SPEC-13-retrieval.md) | Retrieval | 2 | 12 | Python | Done |
| [SPEC-14](phase-2-intelligence/SPEC-14-agent-harness.md) | Agent harness and tools | 2 | 09, 11, 13 | Python | Done |
| [SPEC-15](phase-2-intelligence/SPEC-15-policy-gate-and-actions.md) | Policy gate and actions | 2 | 14 | Python | Done |
| **Gate C** | Act 1: Ready for Lumio, Needs review for Northbank, cited | | | | `v0.3.0` |
| [SPEC-16](phase-3-people-and-flows/SPEC-16-review-and-approvals.md) | Review and approvals | 3 | 15 | Python + TypeScript | Done |
| [SPEC-17](phase-3-people-and-flows/SPEC-17-review-screens.md) | Case, review and approval screens | 3 | 08, 16 | TypeScript | In progress |
| [SPEC-18](phase-3-people-and-flows/SPEC-18-timers-and-signoff.md) | Timers and client sign-off | 3 | 16 | Python + TypeScript | Done |
| [SPEC-19](phase-3-people-and-flows/SPEC-19-roster-and-mcp.md) | Bulk roster and MCP | 3 | 15 | Python | Done |
| [SPEC-20](phase-3-people-and-flows/SPEC-20-admin-screens.md) | Admin screens | 3 | 12, 17, 19 | TypeScript | In progress |
| **Gate D** | Acts 1 to 3 end to end on a laptop | | | | `v0.4.0` |
| [SPEC-21](phase-4-quality/SPEC-21-observability.md) | Observability | 4 | 14 | Platform | Done |
| [SPEC-22](phase-4-quality/SPEC-22-prompt-releases.md) | Prompt releases | 4 | 14, 21 | Python | Done |
| [SPEC-23](phase-4-quality/SPEC-23-evaluation.md) | Evaluation | 4 | 15, 21 | Python | Done (judge and bake-off not run: no Anthropic key) |
| [SPEC-24](phase-4-quality/SPEC-24-ci-pipeline.md) | CI pipeline | 4 | 23 | Platform | Built, awaiting its first GitHub run (nightly not built) |
| **Gate E** | CI fails on a planted wrong-Ready; one case, one trace | | | | `v0.5.0` |
| [SPEC-25](phase-5-ship/SPEC-25-deployment.md) | Deployment | 5 | 24 | Platform | Done: live at lanyard.vishathamarasinghe.com (tag-to-deploy path awaits its first tagged run) |
| [SPEC-26](phase-5-ship/SPEC-26-check-public-holiday.md) | Live extension: `check_public_holiday` | 5 | 18, 23 | Python | Not started |
| [SPEC-27](phase-5-ship/SPEC-27-demo-and-submission.md) | Demo and submission | 5 | All | You | Not started |
| **Gate F** | Deployed; smoke test passes; video recorded | | | | `v1.0.0` |
| [SPEC-28](phase-6-product/SPEC-28-mailbox-connection.md) | Connect the mailbox from the app | 6 | 06, 15, 20, 25 | TypeScript + Python | Built: the real-Google check awaits the operator's Google Cloud setup |
| [SPEC-29](phase-6-product/SPEC-29-live-activity.md) | Live activity board and newest-first inbox | 6 | 05, 06, 08, 09, 14, 15, 16, 28 | TypeScript + Python | Built (uncommitted): `make check` on the shared tree is open |
| [SPEC-30](phase-6-product/SPEC-30-fixes-and-trust.md) | Fixes and sender trust | 6 | 06, 09, 14, 15, 16, 19, 20, 29 | TypeScript + Python | Built (uncommitted): tests deferred by the owner; live checks open |
| [SPEC-31](phase-6-product/SPEC-31-run-any-client.md) | Run any client: setup, people, rules, knowledge agent, clean production | 6 | 12, 13, 14, 19, 20, 22, 25, 29, 30 | TypeScript + Python | Built (uncommitted): UI checked in Chrome; automated tests deferred by the owner |
| [SPEC-32](phase-6-product/SPEC-32-open-mcp.md) | Open MCP: connect any tool server | 6 | 14, 15, 19, 20, 28, 30, 31 | TypeScript + Python | Not started |
| [SPEC-33](phase-6-product/SPEC-33-agent-reasoning-and-run-panel.md) | The agent thinks out loud: ReAct habits, a saved run trail, shown on Live and the case page | 6 | 10, 14, 17, 21, 22, 23, 29, 31 | TypeScript + Python | Built (uncommitted): automated tests and the evaluation comparison deferred by the owner; UI to be checked in Chrome |

## Phases and hours

About 50 working hours inside the 72-hour window. If a phase overruns, cut from the "Build simply" items in the scope, never from the gate checks.

| Phase | Specs | Hours (wall clock) | Gate |
| --- | --- | --- | --- |
| 0 · Foundation | 00–04 | 0 to 4 | A |
| 1 · Intake and scan | 05–09 | 4 to 14 | B |
| 2 · Intelligence | 10–15 | 14 to 24 | C |
| 3 · People and flows | 16–20 | 24 to 33 | D |
| 4 · Quality | 21–24 | 33 to 40 | E |
| 5 · Ship | 25–27 | 40 to 50 | F |

Phases 0 and 1 are mostly scaffolding an agent writes quickly; most of your review time goes to phases 2 and 3, where the agent, the gate and human review are built.

## The build loop

1. Create a branch `spec/NN-short-name` from `main`.
2. Give the agent the spec file and `docs/architecture.md`. Ask for a plan of the first commit point only, then approve or correct it.
3. The agent builds that commit point, runs `make check` and the spec's tests, then stops and prints a summary, the files it changed and a suggested commit message.
4. You read the diff, stage only the listed files (`git add -p` when a file holds unrelated changes) and commit with the message, edited if needed.
5. Repeat for each commit point in the spec's commit plan.
6. Open a pull request, wait for CI, merge with rebase so every commit stays visible on `main`, and tick the acceptance boxes.
7. After the last spec of a phase, run the gate check in `GATES.md` before starting the next phase.

## Working in parallel

After Gate A, up to three agent sessions can run in separate git worktrees: Python (workflow, agent, workers), TypeScript (API and web) and Platform (infrastructure, CI, deployment). `packages/contracts` stays yours: any change to it is its own commit, made first, then the sessions pull it.

Create a worktree per stream, for example `git worktree add ../lanyard-ts spec/05-api-skeleton`, and run one Claude Code session in each. Merge each spec's branch before starting a spec that depends on it.

## Prompts

**Start a spec** (a fresh session per spec keeps the context small).

```text
We are implementing SPEC-07: docs/specs/phase-1-intake-and-scan/SPEC-07-scan-worker.md.
Read it, docs/specs/RULES.md and the architecture sections it lists.
Plan commit point 1 only, then wait for my approval.
After I approve: implement it, run make check and the spec's tests, then
stop and print the summary, files to stage, test results and the suggested
commit message. Do not run git commit.
```

**Next commit point.**

```text
Commit 1 is in. Plan commit point 2 from the same spec and wait for approval.
```

**Close a spec.**

```text
All commit points of SPEC-07 are in. Check every acceptance item, including
the review additions, and report any that fail. Update SPEC-07's status in
docs/specs/README.md and fill its decisions log. Print the files to stage;
I will add them to the last commit or make a separate docs(specs) commit.
```

## Traceability to the brief

| Brief asks for | Delivered by | Proven at |
| --- | --- | --- |
| Email intake by webhook or trigger | SPEC-06, SPEC-07, SPEC-09 | Gate B |
| Extraction to JSON with your own schema, handling messy input | SPEC-01, SPEC-11, SPEC-23 | Gates C and E |
| RAG over documents in a vector store that adds real value | SPEC-12, SPEC-13, SPEC-23 (retrieval on/off report) | Gates C and E |
| Clean results stored; uncertain ones flagged for review | SPEC-15, SPEC-16, SPEC-17, SPEC-18 | Gate D |
| The agent harness, its tools, and extending it with a tool | SPEC-14, SPEC-26 | Gates C and F |
| Works end to end | SPEC-27 and every gate | Gate D, then Gate F |
| Extraction quality | SPEC-11, SPEC-23 | Gate E |
| Failure handling | SPEC-04, SPEC-07, SPEC-10, SPEC-15, SPEC-21 | Gates A, B and E |
| Architecture and code | SPEC-00 to SPEC-04, SPEC-24 | Gates A and E |
| Scalability | SPEC-02, SPEC-09 (lanes), SPEC-10 (rate limiter), SPEC-25 | Gates D and F |
| Extensibility | SPEC-14, SPEC-19, SPEC-20, SPEC-26 | Gates D and F |
| A public GitHub repository | Commit plans in every spec | Every gate |
| Workflow exports | SPEC-09, SPEC-14 (graph exports and tool manifest), SPEC-27 | Gate F |
| A screen recording of three different attachments | SPEC-27 | Gate F |

The commit plans add up to about 150 commits, landed spec by spec, so the history shows the system growing in the order it was designed.
