# SPEC-00 · Repository bootstrap

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 0 · Foundation | In progress | Simple · Must (scope P6) | `spec/00-repo-bootstrap` |

## Goal

A monorepo with tooling, agent rules and the architecture in place, where `make check` passes.

## Depends on

Nothing.

## Paths

Repository root, `docs/`, `.claude/`, empty top-level folders.

## Context to read

- `docs/architecture.md` §26 (Repository and engineering practices: layout, tooling, git workflow, code quality)
- `docs/architecture.md` §25 (CI/CD and deployment: what `make` targets later feed)
- `docs/architecture.md` §27 (Architecture decision records: the ADR index)
- `docs/specs/RULES.md`

## Builds

- Folder layout from architecture section 26, with `.gitkeep` in empty folders.
- uv workspace (`pyproject.toml`, Python 3.12 pinned in `.python-version`); pnpm workspace with Turborepo (`package.json`, `pnpm-workspace.yaml`, `turbo.json`, Node LTS pinned in `.nvmrc`).
- `Makefile` targets: `dev`, `up`, `down`, `check`, `test`, `gen`, `migrate`, `seed`, `eval`.
- Pre-commit hooks: ruff, mypy, eslint, prettier, gitleaks.
- `CLAUDE.md` with the agent rules, commands and boundaries; `.claude/settings.json` with the git deny list.
- `docs/architecture.md` (the architecture doc exported as Markdown), `docs/specs/` (this document), `docs/adr/0000-template.md` and an ADR index.
- MIT `LICENSE`, `.gitignore`, `.editorconfig`, a README stub.

## Acceptance

- [ ] `make check` passes on the empty workspace.
- [ ] `pre-commit run --all-files` passes.
- [ ] An agent session refuses `git commit` because of the deny list.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `chore(repo): initialise monorepo layout and licence` | Folders, `LICENSE`, `.gitignore`, `.editorconfig`, README stub |
| 2 | `build(repo): add uv and pnpm workspaces with Turborepo` | `pyproject.toml`, `package.json`, `pnpm-workspace.yaml`, `turbo.json`, version files |
| 3 | `chore(repo): add Makefile and pre-commit hooks` | `Makefile`, `.pre-commit-config.yaml` |
| 4 | `docs: add architecture, specs and ADR template` | `docs/` |
| 5 | `chore(agents): add CLAUDE.md and agent permissions` | `CLAUDE.md`, `.claude/settings.json` |

## Agent notes

Keep `CLAUDE.md` short: rules, commands, where things live. Long design text belongs in `docs/architecture.md`, which `CLAUDE.md` links to.

## Review additions

**R00-1 · Folders the later specs need but §26 does not list** (REVIEW G36, G16, G15). Add these to the layout in commit 1, each with `.gitkeep`:

| Folder | Used by |
| --- | --- |
| `packages/db/` | SPEC-03 (Alembic, seed) |
| `config/` and `config/clients/` | SPEC-03 (client folders), SPEC-10 (`models.yaml`) |
| `data/reference/` | SPEC-12 (universities, bank branch codes), SPEC-18 (holiday calendar) |
| `data/bad-day/` | SPEC-27 |
| `scripts/dev/`, `scripts/prompts/`, `scripts/demo/` | SPEC-06, SPEC-22, SPEC-27 |
| `services/fake-orbit-mcp/` | SPEC-19 |
| `eval/retrieval/` | SPEC-13 |
| `deploy/compose/` (folder only; SPEC-02 R02-2 creates `app.yml`) | Every service spec (RULES rule 11) |

- [ ] Every folder above exists after commit 1.

**R00-2 · Make targets added by later specs.** Add placeholder targets that print "added in SPEC-NN" so `make help` shows the whole surface from day one: `gen-check` (01), `send-email` (06), `export-graphs` (09), `ingest-demo` (12), `retention-run` (18), `eval-smoke` (23), `demo-reset`, `demo-act1`, `demo-twist`, `demo-act2`, `demo-act2-reply`, `demo-act3`, `demo-bad-day`, `demo-poya` (27). Lands in commit 3.

- [ ] `make help` lists every target with a one-line description.

**R00-3 · Product documents and the split specs.** `docs/` already holds `architecture.md`, `product/prd.md`, `product/build-scope.md`, `product/brief.md`, `specs/lanyard-specs.md` and the split spec files (README, RULES, GATES, REVIEW, `_template.md`, one file per spec). Commit 4 stages `docs/architecture.md`, `docs/product/`, `docs/specs/lanyard-specs.md` and `docs/adr/`; a separate commit `docs(specs): split specs into one file per spec` stages the rest of `docs/specs/`. The copies at the repository root (`Lanyard — *.md`, `task_instructions.md`) are removed in commit 4 so there is one copy of each document.

- [ ] No document exists twice in the repository.

**R00-4 · `CLAUDE.md` content.** Include RULES rules 1 to 14, the document precedence table, the `make` targets, and a pointer to `docs/specs/README.md` for the build order. Lands in commit 5.

**R00-5 · Three new decision records** (Arch §27: changes after the architecture's date go through a new record). With the ADR template and index in commit 4, add:

| ADR | Decision | Rejected | Why |
| --- | --- | --- | --- |
| 031 | Gmail API with Pub/Sub notifications for intake (push on the VM, pull on a laptop); Gmail API for sending | A parse-webhook email provider | One Google project for mail and the Lumio sheet; real inbox in the demo; read and send credentials split |
| 032 | OpenAI primary for every model role, Anthropic as the fallback; judge from the provider not under test | One provider; Anthropic primary | Two independent providers for fallback (Arch §13); OpenAI embeddings already chosen; confirmed by the SPEC-23 bake-off |
| 033 | Google Sheets for Lumio's spreadsheet, with an XLSX backend for tests | A local file only | The scope asks for a real spreadsheet; same Google project as Gmail |

- [ ] `docs/adr/` holds ADR-031 to ADR-033 and the index lists them.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-27 | Branch per spec? | No: work directly on `main`, one commit point at a time, staged by the agent and committed by you. Pull with rebase to keep history linear | You |
| 2026-11-27 | Who creates `deploy/compose/app.yml`? | SPEC-02 (R02-2), which owns `deploy/compose/`; SPEC-00 creates the folder only | Agent, reported |
| 2026-11-27 | Which Node version? | Node 22 (`.nvmrc`, `engines` `>=22 <23`): LTS, already installed, supported until April 2027, which covers the build. Bump in its own commit if needed | Agent, reported |
| 2026-11-27 | Which TypeScript version? | `~6.0.3`, not 7.0: typescript-eslint 8.74 supports TypeScript `<6.1.0` only | Agent, reported |
| 2026-11-27 | Placeholder `make` targets | They exit 1 with "added in SPEC-NN", so a missing step can never look like a passing one | Agent, reported |
| 2026-11-27 | Where do ruff, mypy, ESLint and Prettier versions come from? | Local pre-commit hooks that call `uv run` and `pnpm exec`, so the lockfiles are the only version source; remote hooks (pre-commit-hooks, gitleaks) pinned to commit SHAs | Agent, reported |
| 2026-11-27 | Do formatters touch Markdown? | No: ruff and Prettier both exclude `*.md`, so specs and architecture tables are never reflowed | Agent, reported |
| 2026-11-27 | Who installs the git hook? | You, with `make setup` (or `pre-commit install`); the agent does not change `.git/hooks` | Agent, reported |
| 2026-11-27 | uv workspace root shape | A non-package root project (`package = false`) with `requires-python >=3.12,<3.13`, so the Python range is declared; members are added by the spec that creates each package | Agent, reported |
