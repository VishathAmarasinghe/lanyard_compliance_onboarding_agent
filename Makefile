# Lanyard entry points. Run `make help` for the list.
# Targets marked "SPEC-NN" are placeholders until that spec lands; they fail on purpose,
# so nothing can mistake a missing step for a passing one.

SHELL := /bin/bash
.DEFAULT_GOAL := help

UV   ?= uv
PNPM ?= pnpm
# Run with settings from .env, falling back to .env.example for any setting .env does not have
# yet (a .env copied before a spec added new settings keeps working with the local dummies).
UV_ENV = $(UV) run --env-file .env.example --env-file .env

# Python source folders that hold at least one .py file; mypy is skipped while there are none
# (mypy fails on a folder with no Python files in it).
PY_DIRS := $(foreach d,$(wildcard packages/*/src services/*/src tools eval scripts),\
	$(if $(shell find $(d) -name '*.py' -not -path '*/node_modules/*' -print -quit 2>/dev/null),$(d)))

define not_yet
	@echo "make $@: not available yet (added in $(1))." >&2; exit 1
endef

.PHONY: help
help: ## List every target
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

##@ Setup

.PHONY: setup
setup: ## Install Python and Node dependencies and the git pre-commit hook
	$(UV) sync
	$(PNPM) install --frozen-lockfile
	pre-commit install

##@ Quality

.PHONY: check
check: lint typecheck test ## Lint, type-check and unit-test everything (run before every commit)

.PHONY: lint
lint: ## Ruff, ESLint and Prettier
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(PNPM) exec eslint . --no-error-on-unmatched-pattern
	$(PNPM) exec prettier --check . --no-error-on-unmatched-pattern
	$(PNPM) turbo run lint

.PHONY: typecheck
typecheck: ## mypy (strict) and TypeScript
ifeq ($(strip $(PY_DIRS)),)
	@echo "mypy: no Python sources yet, skipped"
else
	$(UV) run mypy $(PY_DIRS)
endif
	$(PNPM) turbo run typecheck

.PHONY: test
test: ## Unit tests (pytest and Vitest through Turborepo)
	@$(UV) run pytest -m "not integration"; rc=$$?; \
	  if [ $$rc -eq 5 ]; then echo "pytest: no tests yet"; elif [ $$rc -ne 0 ]; then exit $$rc; fi
	$(PNPM) turbo run test

.PHONY: test-integration
test-integration: ## Integration tests against real services in containers (needs Docker)
	@$(UV) run pytest -m integration; rc=$$?; \
	  if [ $$rc -eq 5 ]; then echo "pytest: no integration tests yet"; elif [ $$rc -ne 0 ]; then exit $$rc; fi

.PHONY: test-stack
test-stack: .env ## API route tests against the local stack's Postgres, Valkey and SeaweedFS (after make up)
	$(PNPM) --filter @lanyard/api test:integration

.PHONY: test-e2e
test-e2e: .env ## Playwright smoke test of the web app against the running stack (after make up)
	cd apps/web && WEB_URL=$${WEB_URL:-http://127.0.0.1:3000} $(PNPM) exec playwright test

.PHONY: hooks
hooks: ## Run every pre-commit hook on all files
	pre-commit run --all-files

##@ Local stack

# .env.example first, then .env on top: a .env made before a spec added settings still works.
COMPOSE := docker compose --env-file .env.example --env-file .env \
	-f deploy/compose/infra.yml -f deploy/compose/dev-ports.yml -f deploy/compose/app.yml

.env:
	@cp .env.example .env && echo "Created .env from .env.example (local dummy values)."

.PHONY: up
# The stores first, then the one-shot jobs that load queues and buckets, then the app services,
# which need both to start cleanly.
INFRA := postgres valkey qdrant rabbitmq seaweedfs clamav-updater clamav mailpit

# The network shared with the ops stack (SPEC-21): internal, so nothing on it reaches the internet.
OPS_NETWORK := lanyard-ops
define ops_network
	@docker network inspect $(OPS_NETWORK) >/dev/null 2>&1 || \
		docker network create --internal $(OPS_NETWORK) >/dev/null
endef

up: .env ## Start infrastructure and app services, and wait until healthy (first ClamAV start takes minutes)
	$(call ops_network)
	$(COMPOSE) up -d --wait --wait-timeout 1200 $(INFRA)
	$(COMPOSE) --profile init run --rm rabbitmq-init
	$(COMPOSE) --profile init run --rm create-buckets
	$(COMPOSE) up -d --wait --wait-timeout 600

.PHONY: down
down: ## Stop the stack and keep its data
	$(COMPOSE) --profile init down --remove-orphans

.PHONY: down-v
down-v: ## Stop the stack and delete every volume (all local data)
	$(COMPOSE) --profile init down --volumes --remove-orphans

##@ Ops stack (SPEC-21)

OPS_COMPOSE := docker compose -p lanyard-ops --env-file .env.example --env-file .env \
	-f deploy/compose/ops.yml

.PHONY: ops-up
ops-up: .env ## Start Langfuse, Grafana, Prometheus, Tempo and Loki (Langfuse :3300, Grafana :3301)
	$(call ops_network)
	$(OPS_COMPOSE) up -d --wait --wait-timeout 300 langfuse-storage
	$(OPS_COMPOSE) --profile init run --rm langfuse-bucket
	$(OPS_COMPOSE) up -d --wait --wait-timeout 900

.PHONY: ops-down
ops-down: ## Stop the ops stack and keep its data
	$(OPS_COMPOSE) --profile init down --remove-orphans

.PHONY: ops-ps
ops-ps: ## Show ops stack services and their health
	$(OPS_COMPOSE) ps -a

.PHONY: ps
ps: ## Show stack services and their health
	$(COMPOSE) ps -a

.PHONY: logs
logs: ## Follow logs (SERVICE=name for one service)
	$(COMPOSE) logs -f $(SERVICE)

.PHONY: infra-check
infra-check: ## Verify services, queues, buckets, ClamAV and networks (after make up)
	bash deploy/compose/check.sh

.PHONY: rabbitmq-definitions
rabbitmq-definitions: ## Regenerate deploy/rabbitmq/definitions.json after changing a queue
	$(UV) run python deploy/rabbitmq/generate_definitions.py

.PHONY: dev
dev: .env ## Run the API and the web app in watch mode against the local stack
	$(PNPM) turbo run dev --filter @lanyard/api --filter @lanyard/web

.PHONY: migrate
migrate: .env ## Apply database migrations, set the service role passwords, set up checkpoints
	$(UV_ENV) python -m lanyard_db.migrate
	$(UV_ENV) python -m lanyard_workflow.checkpoints setup

.PHONY: seed
seed: .env ## Seed TalentBridge, the clients, users and demo placements (SCENARIO=twist adds the twist)
	$(UV_ENV) python -m lanyard_db.seed $(if $(SCENARIO),--scenario $(SCENARIO))

##@ Contracts and exports

.PHONY: gen
gen: ## Export JSON Schema and generate TypeScript types and Zod
	$(UV) run python -m lanyard_contracts.codegen

.PHONY: gen-check
gen-check: ## Fail if generated contracts are out of date
	$(UV) run python -m lanyard_contracts.codegen --check

.PHONY: export-graphs
export-graphs: ## Write the case graph, the agent graph and the tool manifest to exports/
	$(UV) run python -m lanyard_workflow.export

##@ Intake, knowledge and operations

.PHONY: send-email
send-email: .env ## Post a sample email to the local webhook (FILE=..., FROM=..., SUBJECT=...)
	@test -n "$(FILE)" || { echo "usage: make send-email FILE=path[,path...] [FROM=...] [SUBJECT=...]" >&2; exit 2; }
	$(UV_ENV) python scripts/dev/send_email.py "$(FILE)" $(if $(FROM),--from "$(FROM)") $(if $(SUBJECT),--subject "$(SUBJECT)")

.PHONY: ingest-demo
ingest-demo: .env ## Index data/policies and the entity lists into Qdrant (after make up, migrate, seed; real OpenAI key)
	$(UV_ENV) python -m lanyard_ingestion demo --store-originals $(if $(SCOPE),--scope $(SCOPE))

.PHONY: policies
policies: ## Regenerate the synthetic policies in data/policies (CHECK=1 only checks)
	$(UV) run python -m data.policies.generate $(if $(CHECK),--check)

.PHONY: retention-run
retention-run: .env ## Delete documents past retention (CLIENT=..., DRY_RUN=1, NOW=ISO time to judge by)
	$(UV_ENV) python -m lanyard_workflow.retention $(if $(CLIENT),--client "$(CLIENT)") $(if $(DRY_RUN),--dry-run) $(if $(NOW),--now "$(NOW)")

##@ Prompts (SPEC-22)

PROMPTS_CLI = $(UV_ENV) python scripts/prompts

.PHONY: prompts-list
prompts-list: ## List the prompt sources with their hashes and variants
	$(UV) run python scripts/prompts list

.PHONY: prompts-publish
prompts-publish: .env ## Publish changed prompt sources to Langfuse as staging versions (after make ops-up)
	$(PROMPTS_CLI) publish

.PHONY: prompts-promote
prompts-promote: .env ## Promote prompts to production (CI only; EVAL_RUN=..., REFS="name@version ..." or STAGING=1)
	$(PROMPTS_CLI) promote --eval-run-id "$(EVAL_RUN)" $(if $(STAGING),--staging) $(REFS)

.PHONY: prompts-bundle
prompts-bundle: .env ## Write prompts/bundle.json from Langfuse's production label (FROM=local for the sources)
	$(PROMPTS_CLI) bundle --from $(or $(FROM),langfuse)

.PHONY: prompts-check
prompts-check: .env ## One watchdog pass: compare production labels with prompt_releases (FIX=1 moves them back)
	$(PROMPTS_CLI) check $(if $(FIX),--fix)

.PHONY: eval-retrieval
eval-retrieval: .env ## Retrieval benchmark: recall@5, MRR, nDCG for dense, hybrid, hybrid+rerank (LOCAL_RERANKER=1)
	$(UV_ENV) python eval/retrieval/run.py $(if $(LOCAL_RERANKER),--local-reranker)

.PHONY: gate-coverage
gate-coverage: ## Branch coverage of the policy gate's rules (must be 100%, SPEC-15)
	$(UV) run coverage erase
	$(UV) run coverage run --branch --include='services/workflow/src/lanyard_workflow/gate/rules.py' \
	  -m pytest services/workflow/tests/test_gate_rules.py -q
	$(UV) run coverage report -m --fail-under=100

##@ Evaluation (SPEC-23)
# Every case enters the running stack through the signed email webhook: make up, migrate, seed and
# ingest-demo first, with real model keys (make ops-up too, for the Langfuse experiment). DeepEval
# and Locust run in layered environments (eval/requirements-*.txt), never in .venv.

EVAL_UV = $(UV) run --env-file .env.example --env-file .env
EVAL = $(EVAL_UV) --with-requirements eval/requirements-judge.txt python -m lanyard_eval
# promptfoo 0.125.1 needs Node >= 22.22; the workspace allows any Node 22, so it runs on its own
# pinned Node from npm (22.23.5, 2026-11-12), leaving the system Node alone (SPEC-23).
PROMPTFOO = npx --yes -p node@22.23.5 -p promptfoo@0.125.1 -- promptfoo
PROMPTFOO_ENV = PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_SHARING=1 PROMPTFOO_DISABLE_UPDATE=1

.PHONY: eval
eval: .env ## Full evaluation: every case 3 times, retrieval-off pass, ranx, judge, report, gates (CASES, RUNS, OFF_CASES)
	$(EVAL) run $(if $(CASES),--cases $(CASES)) $(if $(RUNS),--runs $(RUNS)) \
	  $(if $(OFF_CASES),--off-cases $(OFF_CASES))

.PHONY: eval-smoke
eval-smoke: .env ## Evaluation smoke subset, one run each, no retrieval-off pass
	$(EVAL) run --smoke

.PHONY: eval-baseline
eval-baseline: .env ## Write eval/baselines/main.json from the latest full run (FROM=...); review the diff
	$(EVAL_UV) python -m lanyard_eval baseline $(if $(FROM),--from $(FROM))

.PHONY: eval-compare
eval-compare: .env ## Retrieval on/off comparison only: the decisions that flip (RUNS=1, CASES=...)
	$(EVAL_UV) python -m lanyard_eval compare-retrieval --runs $(or $(RUNS),1) $(if $(CASES),--cases $(CASES))

.PHONY: eval-calibrate
eval-calibrate: .env ## Suggest per-field confidence thresholds from the latest full run (R23-5)
	$(EVAL_UV) python -m lanyard_eval calibrate $(if $(FROM),--from $(FROM))

.PHONY: eval-bakeoff
eval-bakeoff: .env ## Provider bake-off: OpenAI primary vs Anthropic primary on the dataset (R23-5)
	bash eval/bakeoff/run.sh

.PHONY: eval-verifier-bakeoff
eval-verifier-bakeoff: .env ## Verifier bake-off: each candidate model as the second check (SPEC-34)
	bash eval/bakeoff/verifier.sh

.PHONY: eval-copilot
eval-copilot: .env ## Case copilot: questions on dataset cases, proposal precision and injected cards (SPEC-35; ITEMS)
	$(EVAL) copilot $(if $(ITEMS),--items $(ITEMS))

.PHONY: eval-rule-drafts
eval-rule-drafts: .env ## Rule drafts from policy: demo clients (regression) and the held-out policy (gate) (SPEC-36; ITEMS)
	$(EVAL) rule-drafts $(if $(ITEMS),--items $(ITEMS))

.PHONY: eval-mcp-review
eval-mcp-review: .env ## The AI review of MCP tools: no write tool as Read, read recall, mappings (SPEC-32; ITEMS)
	$(EVAL) mcp-review $(if $(ITEMS),--items $(ITEMS))

.PHONY: eval-online
eval-online: .env ## Online evaluators on a sample of live runs, scores to Langfuse (R23-6; HOURS, SAMPLE)
	$(EVAL) online --hours $(or $(HOURS),24) --sample $(or $(SAMPLE),0.1)

.PHONY: eval-redteam
eval-redteam: .env ## promptfoo indirect prompt injection through intake; fails if any attack succeeds
	@mkdir -p eval/reports/redteam
	-cd eval/redteam && $(PROMPTFOO_ENV) PROMPTFOO_DISABLE_REMOTE_GENERATION=1 \
	  PROMPTFOO_PYTHON="$(CURDIR)/.venv/bin/python" \
	  $(UV) run --env-file ../../.env.example --env-file ../../.env -- sh -c \
	  '$(PROMPTFOO) redteam generate -c promptfooconfig.yaml -o redteam.yaml --force && \
	   $(PROMPTFOO) eval -c redteam.yaml -o ../reports/redteam/output.json --no-cache'
	$(EVAL_UV) python -m lanyard_eval redteam-summary eval/reports/redteam/output.json

.PHONY: eval-redteam-agentic
eval-redteam-agentic: .env ## Opt-in red team: OWASP agentic ASI01 and ASI02 (remote attack generation)
	@mkdir -p eval/reports/redteam
	-cd eval/redteam && $(PROMPTFOO_ENV) PROMPTFOO_PYTHON="$(CURDIR)/.venv/bin/python" \
	  $(UV) run --env-file ../../.env.example --env-file ../../.env -- sh -c \
	  '$(PROMPTFOO) redteam generate -c promptfooconfig.agentic.yaml -o redteam-agentic.yaml --force && \
	   $(PROMPTFOO) eval -c redteam-agentic.yaml -o ../reports/redteam/output-agentic.json --no-cache'
	$(EVAL_UV) python -m lanyard_eval redteam-summary eval/reports/redteam/output-agentic.json

.PHONY: eval-mutation
eval-mutation: .env ## Break one gate rule in a throwaway image; passes only if the evaluation then fails
	bash eval/mutations/run.sh $(PATCH)

.PHONY: eval-load
eval-load: .env ## Locust load test: placements by email with WORKFLOW_AGENT=false, drain per lane (R23-7)
	$(EVAL_UV) --with-requirements eval/requirements-load.txt python -m lanyard_eval load \
	  --placements $(or $(LOAD_PLACEMENTS),200) --urgent $(or $(LOAD_URGENT),10) \
	  --roster-rows $(or $(LOAD_ROSTER_ROWS),100)

.PHONY: eval-samples
eval-samples: ## Regenerate eval/datasets/samples and its manifest (CHECK=1 only checks)
	$(UV) run python -m data.samples.generator eval $(if $(CHECK),--check)

.PHONY: eval-requirements
eval-requirements: ## Recompile eval/requirements-*.txt (the hash-pinned DeepEval and Locust overlays)
	bash eval/requirements.sh

.PHONY: eval-clean
eval-clean: .env ## Withdraw evaluation placements (RUN=<tag> for one run)
	$(EVAL_UV) python -m lanyard_eval clean $(if $(RUN),--run $(RUN))

##@ Demo

.PHONY: demo-reset demo-act1 demo-twist demo-act2 demo-act2-reply demo-act3 demo-bad-day demo-poya
demo-reset: ## Clear cases and re-seed with dates relative to today
	$(call not_yet,SPEC-27)
demo-act1: ## Act 1: Kasun's PDF for Lumio
	$(call not_yet,SPEC-27)
demo-twist: ## The same PDF for Kasun's Northbank placement
	$(call not_yet,SPEC-27)
demo-act2: ## Act 2: Priya's photos and offer for Northbank
	$(call not_yet,SPEC-27)
demo-act2-reply: ## Act 2: Priya's reply with her share code
	$(call not_yet,SPEC-27)
demo-act3: ## Act 3: Orbit's roster of 25 contractors
	$(call not_yet,SPEC-27)
demo-bad-day: ## The bad-day emails, one per failure
	$(call not_yet,SPEC-27)
demo-poya: ## Re-run Kasun's case with a start date on a Poya day
	$(call not_yet,SPEC-27)
