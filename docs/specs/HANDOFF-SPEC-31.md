# Handoff: SPEC-31 (run any client)

Written 2026-11-29 by the session that started finishing SPEC-31. That session ran out of time. **Nothing is committed.** Read this file, then `docs/specs/phase-6-product/SPEC-31-run-any-client.md`, then carry on from "What is left".

The owner's instruction for this spec: build the working features fast and completely; tests come after the features (from an earlier session: "no need to write testings etc. speedly implement the working features first"; in this session: "complete the remainings in spec 31 fully"). Use the LangChain skill (`langchain-build-agent`) and the current LangChain docs for anything to do with agents.

## History

1. An earlier session (`7c4192ac…`) wrote the contracts, the fixtures, `config/shared/client-defaults.yaml` and migration 0018, and applied it. It was killed (exit 137) while regenerating DB types.
2. This session built the backend for builds 1 to 5: API, workflow and retrieval. It also verified against the installed versions (langchain 1.5.2, langgraph 1.2.24) and the docs. **No web UI, no seed or purge work, and no docs (ADRs, decisions log) have been done yet.**

## Local stack state

- The infra containers are up: postgres, valkey, qdrant, rabbitmq, seaweedfs, mailpit. The app containers are **not** running. Docker has about 13.5 GB; start only what you need.
- The local DB is at revision 0018. **The new 0018 statements were applied by hand** (`tenants.client_defaults`, `GRANT SELECT ON tenants TO lanyard_api`, `uploads.roster_client_id` with `ck_uploads_roster`). The revision row still says 0018.
  - A fresh DB built with `make migrate` gets the same result from the file.
  - Do not downgrade the local DB to 0017: it would fail, because the old 0018 had no such constraint. Leave it as it is.
- `tenants.client_defaults` is still **NULL** locally. `POST /admin/clients` answers 503 until the seed writes it (build 6 below).
- The RabbitMQ definitions were regenerated: `deploy/rabbitmq/definitions.json`, now 60 queues. The running broker has **not** loaded them. Run `make up` (it runs `rabbitmq-init`) or re-import the definitions before you test `rpc.people`, `rpc.actions.test` or `knowledge.chat.requested`.
- `make gen` was run after every contract change. `apps/api` `tsc --noEmit` passed after the stream change. The workflow's ruff and strict mypy pass on every new module.

## What is done (uncommitted)

### Contracts (`packages/contracts`)
- The earlier session added: `ClientCreate` without `copy_from` and with `tone`; `ClientDefaults` with `settings_for`; contacts, templates and hand-off test; People; `SharedRulesUpdate` and `RuleSetHistory`; the KnowledgeChat models; `KnowledgeChatRequested` with its envelope.
- This session added:
  - `PeopleImportStatus`, with `PeopleImportResponse.status`
  - `PeopleRpcOp`, `PeopleRpcRequest` and `PeopleRpcResult`, with fixtures
  - `KnowledgeChatRequested.kind: "answer" | "feedback"`
- `uv run pytest packages/contracts/tests` passed (the drift test passes after `make gen`).

### Migration 0018 (`v0018_run_any_client.py`)
Grants for contacts and templates; the `api_people`, `api_people_placements` and `api_people_cases` views; the `knowledge_chats`, `knowledge_chat_turns` and `knowledge_chat_steps` tables with row-level security (users see only their own); `dataset_candidates` gains the `knowledge_question` kind with a nullable `case_id`. This session added `tenants.client_defaults` (jsonb), the API's SELECT on `tenants`, and `uploads.roster_client_id`.

### API (`apps/api/src`)

**`admin/clients.ts`, build 1**
- `newClientSettings(defaults, body)` ports `ClientDefaults.settings_for`.
- `agencyDefaults(trx)` reads `tenants.client_defaults` and answers 503 when it is unset.
- The `copy_from` and `copyFrom` code is gone.
- `PUT /admin/clients/:id/rules` now calls `checkNotWeaker`: a client never weakens a country or agency requirement with the same ID.

**`admin/client-setup.ts` (new), build 2**
- Contacts: `GET` and `POST /admin/clients/:id/contacts`, and `DELETE …/contacts/:email`. The unique index is on `lower(email)`, so saving a contact updates first and inserts only if nothing was updated.
- Email wording: `GET` and `PUT /admin/clients/:id/templates`, with five editable purposes. Unknown `{placeholders}` are refused. A document request must contain `{missing_items}`. `content_sha256` is the sha256 of canonical `{subject, body}`.
- `POST /admin/clients/:id/handoff-test` goes to `rpc.actions.test` and is audited.
- `DEFAULT_TEMPLATES` is a TS **copy** of `tools/agent_tools/.../drafting.py`. A test should keep the two in step; none is written yet.

**`admin/rules.ts` (new), build 4**
- `GET /admin/rules/history?layer=&scope=&country=` lists every version of a layer.
- `PUT /admin/rules/shared` saves a new country or agency version (admins and compliance leads), audited.
- Exports `checkNotWeaker`, `sharedRequirements` and `layerHistory`.

**`admin/knowledge-chat.ts` (new), build 5**
- `GET /admin/knowledge/chat/sources?client_id=&as_of=`: the active, ready versions in effect, newest version per document.
- `POST /admin/knowledge/chat`: answers 202. It checks the scope (coordinators: own clients only; shared-only is for leads and admins) and that each document is in the context. It refuses with 409 if the context or the selection changed. It inserts the conversation and the turn, and writes the outbox event `knowledge.chat.requested` with `kind: answer`.
- `GET /admin/knowledge/chat/:id`: retrieval details are shown to admins only.
- `POST /admin/knowledge/chat/turns/:id/feedback`: stores the verdict. `save_as_eval` inserts a `dataset_candidates` row of kind `knowledge_question`. It writes an outbox event with `kind: feedback`, which the workflow turns into a Langfuse score.

**`admin/routes.ts`** registers `clientSetupRoutes` (db, rpc), `ruleAdminRoutes` and `knowledgeChatRoutes`.

**`stream/notifications.ts` and `stream/routes.ts`** listen on `lanyard_knowledge_chat` (`KNOWLEDGE_CHAT_CHANNEL`). They send `knowledge_chat.changed` frames only when the frame's `user_id` is the signed-in user.

**`people/routes.ts` (new), build 3**, registered in `app.ts`:
- `GET /people`, `POST /people`, `GET` and `PATCH /people/:id`, `POST /people/:id/placements`, `PATCH /placements/:id`.
- Reads come from the views. **Every write goes to `rpc.people`.** Null fields mean "no change", because the Zod-generated schemas default every optional field to null.
- `POST /people/import` (multipart: `client_id` and one `.csv` or `.xlsx` file) calls `intake.ingestUpload({purpose: "case", rosterClientId})`. It computes the batch ID as `uuid5(5f0c8a52-…, "batch:<upload>:<file>")`, the same as `roster/importer.py`, then polls `api_batches` for up to 15 s and answers 200 with the counts, or 202 with `status: scanning`.

**`intake/service.ts`**: `UploadRequest.rosterClientId` is written to `uploads.roster_client_id`.

**`scripts/db-codegen.mjs`**: adds `tenants`. `schema.generated.ts` has been regenerated.

### Workflow (`services/workflow/src/lanyard_workflow`)

**`people/records.py` (new)** is the one identity path: `cipher()`, `find_or_create_candidate`, `previous_placement` and `create_placement`. `roster/importer.py` now delegates `_candidate`, `_previous_placement` and `_placement` to it.

**`people/rpc.py` (new)** answers `rpc.people` with the ops `create`, `add_placement`, `update_person`, `update_placement` and `masked`. It checks NIC and passport numbers with `roster.rows.check_identity`, refuses a duplicate placement for the same client and start date, and allows the statuses active, withdrawn and completed.

**`__main__.py`**
- The intake role also serves `RpcServer(rpc.people)`.
- New `WORKFLOW_ROLE=knowledge` consumes `knowledge.chat.requested` through `knowledge_chat.consumer.open_knowledge_chat`. `settings.py` accepts the role.
- **Not wired yet:** there is no compose service for it (see "What is left", item 1).

**`intake.py`**: an upload with `roster_client_id` is imported by the roster importer for that client. The sender is the uploader's user email. The upload never becomes a case.

**`agent/facts.py`, `case_opened_at` and `load_requirements(opened_at=…)`**: the shared layers are pinned to the rule-set rows created before the case opened, so editing the agency or country layer reaches new cases only. `gate/inputs.py` passes `opened_at` too.

**`knowledge_chat/` (new)**
- `__init__.py`: `QUEUE`, `CHANNEL` and `RETENTION_DAYS = 30`.
- `store.py`:
  - `load_turn` loads the turn with up to four earlier question-and-answer pairs.
  - `TurnWriter.start`, `.step` and `.finish` each write in their own transaction with a `pg_notify`.
  - `purge_old` deletes old conversations.
- `citations.py` keeps a sentence only if it cites a tag from this turn (`[P1]` for a passage, `[R1]` for a rule) and every quoted phrase is in the cited text. It uses the case agent's `quoted_phrases` and the same normalisation. Kept tags are renumbered `[1]`, `[2]`. If nothing survives, the answer is `NOT_FOUND` ("I could not find a rule for that in the selected documents.").
- `agent.py` builds a base `langchain.agents.create_agent` on `ModelLayer.chat_model("agent")` with `with_prompt_variant(layer.middleware("agent"), fallback)`. Middleware: `ModelCallLimitMiddleware(run_limit=8, exit_behavior="end")`, `ToolCallLimitMiddleware(run_limit=6)`, and `ToolErrorMiddleware`.
  - The tool limit uses the default `continue`. Per the docs, `end` only supports a single tool.
  - There is an `asyncio.wait_for` timeout of 60 s.
  - The tools are `get_rules_for_context`, `search_policy` (filtered by the selected `document_ids`) and `read_passage` (neighbours via a Qdrant scroll on the chunk's own alias and tenant).
  - Settings are `KNOWLEDGE_CHAT_MAX_TOOL_CALLS`, `KNOWLEDGE_CHAT_MAX_MODEL_CALLS`, `KNOWLEDGE_CHAT_TIMEOUT_S` and `KNOWLEDGE_CHAT_MAX_PASSAGE_CHARS`. **They are not yet in `.env.example`.**
  - Deep Agents was **deliberately not used**: the spec requires the case agent's model layer and middleware, and Deep Agents adds filesystem write and planning tools. Record this in ADR-0048.
- `consumer.py`: `KnowledgeChat.handle` runs `answer` turns, skipping any already answered, and sends `feedback` to Langfuse with `send_score("knowledge.feedback")`. `Prompts` falls back to the git source when Langfuse has no copy of `lanyard/knowledge/test` yet.

**`actions/test_send.py` (new)**: `rpc.actions.test`, served in `actions/__main__.py`, sends one synthetic message through the real adapter for email, Slack or the sheet. MCP answers `ok: false`, because that test belongs to SPEC-32.

**`scheduler/loop.py`**: `sweep_knowledge_chats` runs with the activity sweep and deletes conversations after 30 days.

### Retrieval (`tools/search_policy`, outside the spec's paths; record this)
- `SearchScope.document_ids` adds a Qdrant `MatchAny` on `document_id`. The case agent never sets it.
- `SearchHit.document_id` and `SearchHit.chunk_index` are filled in by `search.py`.
- That package's 36 tests pass.

### Prompt
`prompts/knowledge/test.yaml` (`lanyard/knowledge/test`) has primary and fallback variants. It is not in `prompts/bundle.json` (see "What is left", item 7).

## What is left, in a sensible order

1. **Compose and deploy for `workflow-knowledge`** (rule 11).
   - Add a `workflow-knowledge` service to `deploy/compose/app.yml`, modelled on `workflow-decisions` (lines 344–349, `<<: *workflow`, `WORKFLOW_ROLE: knowledge`).
   - Add it to `prod.yml` (image `workflow`, `environment: *egress-proxy-env`) and to `APP_SERVICES` in `deploy/scripts/deploy.sh`.
2. **`.env.example`**: add the `KNOWLEDGE_CHAT_*` settings, plus `PROD_ADMIN_EMAIL`, `_NAME`, `_PASSWORD` and `PROD_LEAD_EMAIL`, `_NAME`, `_PASSWORD`, all with dummy values.
3. **Build 6: seed profiles** (`packages/db/src/lanyard_db/seed/__main__.py`, `config.py`, `demo.py`, `writer.py`).
   - `--profile bootstrap|demo`.
   - **bootstrap** writes exactly: the tenant, `tenants.client_defaults` from `config/shared/client-defaults.yaml` (validate it with `load_client_defaults`), the shared country and agency layers from `config/shared/rules.yaml`, and two users from the `PROD_*` variables.
   - **demo** is today's seed. It must also write `client_defaults`, and it must exit non-zero when `LANYARD_ENVIRONMENT=production`.
   - Change the Makefile `seed` target only if needed.
   - Open question from the spec: the agency name "TalentBridge". Ask the owner, or keep it and log the decision.
   - Then run the seed locally, so that `POST /admin/clients` works.
4. **Build 6: `lanyard_db.purge_demo`.**
   - Dry run by default; `--apply` deletes in foreign-key order inside one transaction.
   - It removes clients `lumio`, `northbank`, `orbit` and `test_client` with every dependent row, every user other than the two kept ones, the demo's audit rows, and the `orbit-tickets` MCP connection.
   - After the commit it deletes Qdrant points by payload filter (client and document IDs, never by dropping a shared collection) and the SeaweedFS objects under the removed prefixes. `--shared-demo` also removes the shared policies.
   - Add it as a `jobs`-profile job in `prod.yml`.
   - Remove `fake-orbit-mcp` from `prod.yml` (and from the `NO_PROXY` list and `APP_SERVICES`). Remove `ingest-demo` from the pull list in `deploy.sh`.
   - In `deploy/README.md`, step 7 becomes `run --rm seed --profile bootstrap`, and add a **Start clean** runbook. **Never run the purge against production yourself;** give the owner the exact commands. Also update the gitignored `credentials/production-logins.md`.
5. **Web, the largest part left.** Pages live in `apps/web/src/app/(app)/`; the API client is `apps/web/src/lib/api/client.ts`.
   - **Clients** (`admin/clients/clients-view.tsx`):
     - Rewrite `AddClientDialog` with five fields (name, ID, country, HR email and optional name, tone) and the text "Automation starts off. Add policies, rules and placements, then switch automation on." Remove the `copy_from` select, and remove `disabled={items.length === 0}` on *Add client* so it works on an empty system.
     - Add new `SettingsSheet` sections:
       - **Hand-off:** destinations checkboxes, email, Slack channel, sheet backend, spreadsheet and worksheet, with a *Send test* button per destination calling `handoff-test`.
       - **Contacts:** table with add, edit and remove.
       - **Email wording:** per purpose, *Use the default* or *Custom*, with a subject and body editor, the list of placeholders, and a preview filled with a synthetic candidate.
   - **People** (new `people/page.tsx` and `people-view.tsx`, plus a nav entry in the Work section; see `components/shell/app-sidebar.tsx`, `nav-icons.tsx` and `lib/access.ts`):
     - a table (name, client, role, start, case state) with search and filters
     - an *Add person* dialog
     - a person view with masked identity numbers, placements (status edit) and cases
     - *Import CSV*, which goes to `/batches/:id`
   - **Rules** (`admin/rules/rules-view.tsx`):
     - the explanation box
     - the full checklist for a client and contract type, each line tagged Country, Agency or Client
     - a requirement form editor (title, document type, contract types, maximum age, accepted types, "may arrive after start by day N", required checks from `/admin/tools`, coordinator must verify), with JSON under *Advanced*
     - history with diff summaries; a shared-layer editor through `PUT /admin/rules/shared`
   - **Knowledge** (`admin/knowledge/knowledge-view.tsx`):
     - Let admins upload shared policies. The API already allows it (`POLICY_ROLES` in `intake/routes.ts`), so check the view's role gate.
     - Replace the Test search card with a *Test knowledge* drawer:
       - a context bar
       - a source rail from `/admin/knowledge/chat/sources`: filter, *Select all* and *Clear*, "3/5"; changing the context or the selection starts a new conversation
       - the chat, which listens for `knowledge_chat.changed` on the existing EventSource and re-fetches `GET /admin/knowledge/chat/:id`
       - citations as `[n]`, which open the passage in the existing `components/knowledge/policy-viewer.tsx`
       - a "What I did" collapsible, retrieval details for admins, feedback with *Save as an evaluation question*, and the quick prompts
     - Keep `POST /admin/knowledge/search` (the spec says so).
6. **Docs**
   - `docs/adr/0048-knowledge-test-agent.md`: the agent, its tools, the transport and the storage; why base `create_agent` and not Deep Agents; why the tool limit uses `continue`.
   - `docs/adr/0049-bootstrap-and-demo-profiles.md`.
   - Update `docs/adr/README.md`.
   - The SPEC-31 decisions log; record the decisions below.
   - Set the SPEC-31 status in `docs/specs/README.md`.
7. **Prompt publishing**: run `make prompts-publish` once the stack is up, or note in the runbook that the git-source fallback covers a fresh deploy. Optionally rebuild `prompts/bundle.json`.
8. **Tests**, for each acceptance box:
   - API: `apps/api/src/people.int.test.ts` already exists for Phase 3; add a new `run-any-client.int.test.ts` that uses `FakeRpcClient`.
   - Workflow: `services/workflow/tests` — the knowledge agent with the scripted fake LLM (`py_common.llm.fake`: `tool_call(...)`, `answer(...)`, `ModelLayer(config, overrides={model_id: fake})`), the citation check, `rpc.people`, People CSV through the roster importer, and the shared-layer pinning.
   - DB: the seed profiles and the purge.
   - Web: the views.
   - `test_send`.
   - A check that the TS `DEFAULT_TEMPLATES` match `drafting.py`.
   - Then run `make check` and `make gen-check`.

## Decisions taken in this session (put them in the SPEC-31 decisions log)

- **People writes**: `rpc.people` over ADR-0040, served by the workflow intake role, which holds the identity keys. `people/records.py` is shared with the roster importer, so there is no TS identity path.
- **People CSV import**: a normal scanned upload with `uploads.roster_client_id`. The workflow imports it with the roster importer, so it gets the same duplicate, formula and flag handling. Like a roster, it creates the cases and drafted requests on the bulk lane. *Add person* creates no case.
- **Masked identity**: `GET /people/:id` asks `rpc.people op=masked` for the last three characters. If the RPC is down, it shows "on file".
- **Agency defaults** live in the DB (`tenants.client_defaults`), written by the seed from `config/shared/client-defaults.yaml`, because the API image holds no config files. Without them, `POST /admin/clients` answers 503.
- **Shared-layer pinning**: running cases keep the country and agency versions created before the case opened. This is new behaviour in `load_requirements`.
- **`checkNotWeaker`**: a client, or the agency layer, cannot drop a lower layer's required checks or coordinator verification for the same requirement ID, nor raise its `max_age_days`.
- ***Send test***: `rpc.actions.test` in the action runner, outside the outbox, because it is not a case action. It is synthetic and audited.
- **Knowledge transport**: one queue, `knowledge.chat.requested`, with `kind: answer | feedback`; feedback becomes a Langfuse score from the workflow. The agent streams steps, not tokens; there is no `knowledge_chat.delta`.
- **Knowledge agent**: base `create_agent`, not Deep Agents, for the reasons above. Answers are plain text with `[P#]` and `[R#]` tags, checked sentence by sentence; uncited sentences are removed.
- **New process**: the `WORKFLOW_ROLE=knowledge` container isolates chat load from case work.
- **Out-of-path changes**: `tools/search_policy` (filters, results and search), `services/workflow/src/lanyard_workflow/actions/*`, `deploy/rabbitmq/generate_definitions.py` and `definitions.json`, `apps/api/scripts/db-codegen.mjs`, `apps/api/src/people/` (new, in paths), `apps/api/src/audit` (unchanged).

## Gotchas

- Zod's generated optional fields default to `null`, so an update payload cannot tell "unset" from "clear". Both people updates treat null as no change, which means clearing an end date is not possible.
- `client_contacts` is unique on `lower(email)` (an expression index), so `ON CONFLICT (columns)` cannot target it.
- `ToolCallLimitMiddleware(exit_behavior="end")` raises with several tools; that is why `continue` is used.
- `SPECIMEN – SYNTHETIC` with a literal en dash trips ruff RUF001 in Python; write `–`.
- Never `git add`, `git commit` or `git add -N` (memory: never-touch-git-index). The owner commits.
