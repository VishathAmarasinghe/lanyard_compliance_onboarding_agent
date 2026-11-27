# SPEC-24 · CI pipeline

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Not started | Full · Must | `spec/24-ci-pipeline` |

## Goal

Every pull request is linted, tested, scanned and evaluated, and every merge produces signed-off images.

## Depends on

SPEC-23.

## Paths

`.github/`, `renovate.json`.

## Context to read

- `docs/architecture.md` §25 (CI/CD and deployment: the trigger table)
- `docs/architecture.md` §20 (Security architecture: supply chain)
- `docs/architecture.md` §24 (Evaluation and testing: when it runs)
- `docs/architecture.md` §26 (Repository and engineering practices: branch protection, CODEOWNERS)

## Builds

- `pr.yml`: path-filtered jobs for Python and TypeScript lint, types and unit tests; contract drift; integration tests with Testcontainers; gitleaks, pip-audit, npm audit, Bandit and Trivy (file system); the evaluation smoke subset when prompts, agent, tools or retrieval change; Playwright against the full stack in Compose; the evaluation report posted on the pull request.
- `main.yml`: one image per service tagged with the commit SHA, an SBOM, a Trivy image scan, push to GHCR.
- `nightly.yml`: full evaluation on primary and fallback models; dependency audit.
- Every action pinned to a commit SHA; least-privilege `permissions` per job; Renovate with a waiting period.

## Acceptance

- [ ] A pull request that changes a prompt runs the evaluation smoke subset.
- [ ] A planted wrong-Ready fails the pull request.
- [ ] Images appear in GHCR tagged by SHA.
- [ ] A search finds no action referenced by tag.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `ci: add pull request checks for Python and TypeScript` | `pr.yml` (first jobs) |
| 2 | `ci: add integration tests and security scans` | `pr.yml` |
| 3 | `ci: run evaluation smoke tests on agent changes` | `pr.yml` |
| 4 | `ci: build and push images tagged by commit SHA` | `main.yml` |
| 5 | `ci: add nightly evaluation and dependency audit` | `nightly.yml` |
| 6 | `chore(deps): add Renovate with pinned action digests` | `renovate.json` |

## Agent notes

No `pull_request_target`. Evaluation secrets are available only to jobs on branches in this repository, never to forks.

## Review additions

**R24-1 · Tests that must never be skipped** (scope "Never cut"). The client isolation tests (SPEC-05, SPEC-13, SPEC-23), the gate rule tests (SPEC-15), the EICAR and archive-bomb scan tests (SPEC-07) and the masking tests (SPEC-04, SPEC-21) run on every pull request regardless of path filters, and are required checks. Lands in commit 2.

- [ ] A pull request that touches only `README.md` still runs the isolation, gate, scan and masking tests.

**R24-2 · ClamAV signatures in CI** (SPEC-07). Cache the freshclam database between runs so integration tests do not download signatures every time, and fail the job (not pass it) when signatures cannot be loaded. Lands in commit 2.

**R24-3 · Exports and prompts stay in sync** (Arch §26 workflow exports). A job runs `make export-graphs` and fails if `exports/` changes, so the graph exports and tool manifest always match the code. Lands in commit 1.

**R24-4 · Branch protection and CODEOWNERS** (Arch §26). Add `.github/CODEOWNERS` for the gate, contracts and prompts, and the pull request template (what changed, why, how it was tested, the evaluation result). Branch protection itself is set by you in GitHub settings; list the required checks in the decisions log. Lands in commit 1.

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
