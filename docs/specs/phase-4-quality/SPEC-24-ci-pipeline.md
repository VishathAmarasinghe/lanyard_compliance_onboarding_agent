# SPEC-24 · CI pipeline

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 4 · Quality | Built, awaiting its first GitHub run (nightly not built) | Full · Must | `spec/24-ci-pipeline` |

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
- [x] A search finds no action referenced by tag. (`python3 .github/scripts/check_action_pins.py`, also in the `repo` job)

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
| 2026-11-28 | Build the nightly workflow (commit 5)? | **Not now** (you): `nightly.yml` is not built. The full evaluation on both models, the red team and the dependency audit stay manual (`make eval`, `make eval-redteam`) until it is | Vishath |
| 2026-11-28 | When does a pull request call a real model? | Only the `stack` job, and only when the pull request changes prompts, `config/`, tools, `eval/`, policies, the agent, the gate, the model server, ingestion or the model and prompt layers of py-common, **and** is ready for review (not a draft). A new push cancels the run before it (`concurrency`). The smoke subset costs about $0.40 a run; every other job uses the scripted fake model or none (rule 5) | Vishath |
| 2026-11-28 | Runner | Standard GitHub-hosted `ubuntu-24.04` (free for a public repository). The `stack` job uses the SPEC-23 laptop settings (rerank 120 s, tool 150 s, fused limit 10, one case at a time, judge off), frees disk for the images and waits on `wait-ready` before testing. A larger or self-hosted runner can come with the nightly workflow | Agent (logged) |
| 2026-11-28 | Path filters and required checks | Filters run inside the workflow (`dorny/paths-filter` in a `changes` job), never at the trigger, so a check is never left pending. A skipped job counts as passed in GitHub, so `ci-ok` (`if: always()`) fails when any job failed or was cancelled. **Branch protection on `main`, for you to set in GitHub settings:** required checks `ci-ok` and `never-skip (isolation, gate, scan, masking)`; require a pull request with one approval and CODEOWNERS review; no force push; linear history | Agent (logged) |
| 2026-11-28 | R24-1: tests that are never skipped | The `never-skip` job runs on every pull request with no filter, as `.github/scripts/never-skip.sh` lists them: gate rules (SPEC-15); EICAR, encrypted and archive-bomb, and the real-ClamAV tests (SPEC-07); isolation of row security, search scope and the MCP server, and the evaluation's leakage evaluator (SPEC-05, SPEC-13, SPEC-23); the API's isolation route tests against Postgres, Valkey and SeaweedFS (R05-1); masking in Python and TypeScript (SPEC-04, SPEC-21). A skipped test fails the job. Verified locally: 309 Python tests, 19 Node unit tests, 35 API route tests, none skipped | Agent (logged) |
| 2026-11-28 | R24-2: ClamAV in CI | `.github/scripts/clamav.sh`: the signature folder is cached per day (`actions/cache`, restore from the latest), refreshed with one freshclam run in the pinned `clamav/clamav-debian:1.5.5` image, then clamd starts on it with no updater; the job fails unless clamd answers PONG and reports a loaded daily version. The full stack's signature volume is seeded from the same cache. Rehearsed locally (daily 28194). **It found a real bug:** `test_scan_clamav_integration.py` raised only the soft age limit, which ADR-0044's hard limit rejects; it always skipped without clamd, so nobody saw it. Fixed (out of path, SPEC-07's test, both limits raised) | Agent (logged) |
| 2026-11-28 | Security scans and thresholds | Measured on the code first, so the first pull request does not fail on old findings. gitleaks-action v3 with gitleaks 8.30.1 (the pre-commit version; no licence on a personal account; no comments, no artifact). pip-audit 2.10.1 on every locked package (`--require-hashes`): no findings. Bandit 1.9.4 fails on **high** severity only: 0 high, 27 medium already reviewed under ruff's `S` rules at lint time, which Bandit cannot read. `pnpm audit --audit-level high`: no findings. Trivy 0.76.2 on the file system (vulnerabilities, secrets, misconfigurations; high and critical with a fix): no findings | Agent (logged) |
| 2026-11-28 | Images on merge | `main.yml`: one image per service (eleven: the same Dockerfile serves outbox-relay and prompt-watchdog, as in Compose), `ghcr.io/<owner, lowercase>/lanyard-<service>:<commit SHA>`, built and loaded, scanned by Trivy (a fixable **critical** finding fails the job before the push; high reported), then pushed from the layer cache (GitHub Actions cache per service) with OCI source and revision labels, and an SPDX SBOM (`anchore/sbom-action`) attached to the run | Agent (logged) |
| 2026-11-28 | Action versions and pins | Each action is the newest release at least two weeks old on 2026-11-28, pinned to the commit its tag resolves to (looked up with `git ls-remote`), with the version in a comment; each `action.yml` was read at that commit for its inputs (rule 6). `.github/scripts/check_action_pins.py` fails on any `uses:` that is not a 40-character SHA, a local action or a digest-pinned image; it runs in the `repo` job. Checked with actionlint 1.7.7 (with shellcheck) and zizmor 1.32.0: no warnings (zizmor's only suggestion, the newer `$/` local-action syntax, is not taken) | Agent (logged) |
| 2026-11-28 | Renovate | `renovate.json`: `config:recommended` with action digests pinned, a 14-day `minimumReleaseAge` (`internalChecksFilter: strict`), Monday mornings Colombo time, lock-file maintenance, the pre-commit hooks and the compose images included, majors held for approval on the dependency dashboard, TypeScript below 7 and Node below 23 | Agent (logged) |
| 2026-11-28 | What can only be verified on GitHub | The workflows have not run: nothing is pushed. Checked locally: actionlint, zizmor, the pin check, the never-skip suites, the ClamAV steps, every scanner on the current code. **To verify after the first push** (acceptance): a prompt change runs the smoke subset; a planted wrong-Ready fails the pull request (for example `eval/mutations/gate-skip-coordinator-checks.patch` applied in a test branch: the gate tests and the smoke subset fail); a README-only pull request still runs `never-skip`; images appear in GHCR tagged by SHA. **You need to add** the repository secret `OPENAI_API_KEY`, and set branch protection as above | Agent (logged) |
| 2026-11-28 | (open, for you) The image scan would stop 9 of 11 images on the first merge | Measured with Trivy on the current images: every Python image has 7 **critical** findings with a fix (openssl, libssl3, libgnutls30, perl-base) and 39 high. The cause: the Dockerfiles use `python:3.12.12-slim-bookworm`, a patch tag Docker stopped rebuilding when 3.12.13 came out (last built 2026-02-24), so Debian's later security fixes never reached it. `python:3.12.15-slim-bookworm` (built 2026-10-21) has 0 critical and 9 high; 3.12.16 (2026-11-24) 0 and 5. **Proposed:** bump the 8 Python Dockerfiles (16 `FROM` lines, outside SPEC-24's paths) to 3.12.15, and Renovate proposes 3.12.16 after its 14 days. The API and web images (Node 22.23.5) have no critical findings | Waiting for you |
| 2026-11-28 | Trivy removed from the pipelines, for the moment | Asked by you. `pr.yml`: the Trivy file-system step is gone (the security job is now `security (secrets, dependencies, code)`; it is not a required check, so branch protection is unaffected). `main.yml`: both Trivy image steps are gone and the separate build-and-load step with them; each image is now built and pushed in one step, then its SBOM attached. gitleaks, pip-audit, Bandit and npm audit still run. This departs from architecture §20 and §25 (Trivy file-system and image scans) until it is restored; the open row above on the Python base images no longer blocks a merge, but the critical findings it measured are still in the images | You |
