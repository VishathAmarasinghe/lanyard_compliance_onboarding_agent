# SPEC-23 testing: handoff (temporary, 2026-11-28)

A temporary note for the next session. Delete it when SPEC-23 is done. Nothing is staged or committed.

## The user's instructions in force

- Test SPEC-23 fully, fix what breaks, complete the spec. Whole-spec mode: no stopping at commit points, never `git add` or commit.
- **OpenAI only for now.** No Anthropic key in `.env`. Skip the judge (run with `--no-judge`) and the bake-off (R23-5, both need Anthropic). Report them as not run.
- The scanner work below was approved by the user ("do the recommended steps").

## Done in this session

### 1. Unit tests fixed (all 78 eval tests pass)

- `data/samples/generator/adversarial.py` `corrupt_pdf()`: a merely truncated PDF is repaired by MuPDF, so the scan worker would have accepted it. Now it keeps the header and the middle third only (no catalogue or page objects); it opens with 0 pages and the scanner refuses it as `corrupt`.
- `eval/tests/test_eval_generator.py`: the roster test now parses the CSV properly (the quoted `=HYPERLINK(...)` cell broke `split(",")`). The corrupt-PDF test asserts 0 pages or open failure.
- `eval/src/lanyard_eval/report.py`: a skipped retrieval benchmark still names "recall@5, MRR, nDCG@5".
- `make check` passed after these fixes (1059 Python tests, plus web, API and ts-common). **It has not been rerun since the scanner changes below.** Targeted tests and mypy pass (see 2).

### 2. Scanner outage found and fixed (ADR-0044, out of SPEC-23's paths, approved)

**Cause:** the first live run stalled. ClamAV had published no daily signatures since 25 Nov 06:26 UTC (version 28194 is still the newest, per freshclam). At 73.5 hours old they were over `SCAN_SIGNATURE_MAX_AGE_HOURS=72`, so every file was refused and dead-lettered within minutes.

**Fix:** read `docs/adr/0044-virus-signature-freshness.md` first.

- `deploy/clamav/updater.sh` (new) and the new `clamav-updater` service in `deploy/compose/infra.yml`. It is the only ClamAV process with internet access. It runs freshclam every 2 hours and writes `{"checked_at","daily_version"}` to the `clamav-status` volume on success.
- `clamav` now runs clamd only (`CLAMAV_NO_FRESHCLAMD=true`), on the `scan` network only, with no egress. It depends on the updater being healthy.
- `services/scan/src/lanyard_scan/freshness.py` (new) applies two limits:
  - signatures up to 24 h old (72 h locally) are always trusted;
  - up to 168 h, they are trusted only while the updater checked within 6 h and clamd has loaded that version;
  - past 168 h, never.

  Wired into `pipeline.py` `ensure_fresh_signatures`, with a new gauge `lanyard_clamav_updater_silence_seconds`. New settings are in `settings.py`.
- Holding during an outage:
  - py-common `messaging/errors.py` adds `DependencyUnavailable(hold_s)`.
  - `consumer.py` `_fail` holds such messages: `defer(delay_attempt=RETRY_LIMIT)`, uncounted, new outcome `held`, until `hold_s` after `occurred_at`. After that come the normal retries and the DLQ.
  - The scan worker (`worker.py`, `__main__.py`) turns `ScannerUnavailable` into a hold of `SCAN_OUTAGE_HOLD_HOURS` (24).
- `deploy/compose/app.yml`: the scan worker mounts `clamav-status` read-only and gets the new `SCAN_*` env.
- `.env.example`: new `SCAN_SIGNATURE_HARD_MAX_AGE_HOURS`, `SCAN_UPDATER_MAX_SILENCE_HOURS`, `SCAN_OUTAGE_HOLD_HOURS`, `CLAMAV_UPDATE_INTERVAL_S`, `CLAMAV_RETRY_INTERVAL_S`, `EVAL_SCAN_STALL_S`.
- `Makefile` `INFRA` includes `clamav-updater`. `deploy/compose/check.sh` checks the updater is healthy, has a record, and that clamd has no egress.
- Grafana `lanyard-rules.yaml`: the stale-signatures alert is now a warning at 72 h; new alerts `lanyard-signature-updater-silent` (page, over 6 h) and `lanyard-files-held` (page).
- Tests:
  - `services/scan/tests/test_scan_freshness.py` (new): every branch of `judge`, `read_status`, and the scanner reading the file.
  - `test_scan_worker.py`: an outage holds the file.
  - `packages/py-common/tests/test_common_messaging_hold.py` (new): held, then after the hold the usual retries and DLQ; zero hold; other errors are never held.
  - scan plus py-common: 267 pass. mypy clean on `services/scan/src` and `packages/py-common/src`.
- Docs: ADR-0044, indexed in `docs/adr/README.md`; a SPEC-07 decisions-log entry.
- **Applied live:** the updater, clamd and the scan worker are recreated and running. `deploy/compose/check.sh` is all green for ClamAV, and the status file shows daily 28194, checked 08:30 UTC.
- **Verified:** after the fix, live case `TB-2026-0084` (clean-01) passed scanning and reached `checking`. The run was stopped there at the user's request; the workflow may still finish that case.
- The temporary `.env` relaxation was **not** needed and was not made.

### 3. Evaluation guards (SPEC-23)

- `eval/src/lanyard_eval/preflight.py` (new). Before the first email it checks API `/readyz`, the database, and that each of `scan.requested`, `case.files_ready`, `case.normal`, `case.urgent` and `case.bulk` has a consumer (RabbitMQ management API, `RABBITMQ_ADMIN_*`, `RABBITMQ_UI_HOST_PORT`). Called from `runner.execute` (`_preflight`).
- `observe.wait_for_case` raises `ScannerStalledError` when an upload's file stays `pending` over `EVAL_SCAN_STALL_S` (300). `_Collector.task` sets `aborted`, later items are skipped, and `execute` raises `StackError`, so the command exits 2 with the cause.
- `eval/tests/test_eval_preflight.py` (new): 4 tests.

### Also verified live

- Signed webhook, fixtures and the email reaching intake all work.
- `observe.read_observation` SQL works against the real schema (tested on `TB-2026-0083`).
- Overlays: `uv run --with-requirements eval/requirements-judge.txt` (DeepEval 4.3.3, Langfuse 5.2.0) and `requirements-load.txt` (Locust 2.47.0) install and import.
- The workflow images were rebuilt, so they include `PassSummary.tool_sequence`.

## Pending, in order

1. Run `make check` (not rerun since the scanner and py-common changes) and fix anything.
2. Live, one case at a time: `uv run --env-file .env.example --env-file .env python -m lanyard_eval run --cases clean-01 --runs 1 --no-off --no-judge --skip-retrieval --no-latest`, then debug the observation and scores. A clean case took about 5 minutes of agent time earlier (`TB-2026-0083`: 49 model calls, $0.17).
3. `make eval-smoke` (add `--no-judge`: run the module directly, or make the judge skip when no Anthropic key is set). Then a security case, a roster case and a leakage pair.
4. Full run: `python -m lanyard_eval run --no-judge` (3 runs per case, plus the retrieval-off pass). Then `make eval-baseline`. Acceptance: wrong-Ready 0; the on/off report shows the Act 1 flips; every security case is blocked or flagged; leakage 0.
5. Retrieval benchmark: the model server has no host port, so use `--local-reranker` (`make eval-retrieval LOCAL_RERANKER=1`). `retrieval.run_benchmark()` in a full run calls it **without** `--local-reranker`; fix that (pass it, or run inside the stack).
6. `make eval-mutation` (the patched gate must make the run fail), `make eval-redteam`, `make eval-load` (R23-7), `make eval-calibrate`, `make eval-online` (R23-6; schema and citation checks without the judge).
7. Not runnable without Anthropic: the judge (DeepEval faithfulness and clarity) and the bake-off (R23-5). Leave those boxes open and say so.
8. Update the SPEC-23 decisions log (turn "Build (for review)" into results), tick the acceptance boxes honestly, update `docs/specs/README.md` status, and delete this file.

## Gotchas

- Another session's reranker work (ADR-0043, model-server, `eval/retrieval/run.py`, NOTE-reranker-latency, SPEC-13, `tools/search_policy/.../reranker.py`) is in the same working tree. It is not SPEC-23's; don't stage it together with SPEC-23.
- 3 dead-lettered `scan.requested` messages from the stalled run (07:55 UTC, email `01a22126-955d-...`) sit in `scan.requested.dlq`; that upload never became a case. Harmless; `make eval-clean` withdraws evaluation placements.
- zsh does not word-split `$C`: use the full `docker compose --env-file .env.example --env-file .env -f deploy/compose/infra.yml -f deploy/compose/dev-ports.yml -f deploy/compose/app.yml ...` command.
- Out-of-path files changed for SPEC-23 overall: root `pyproject.toml`, `uv.lock`, `Makefile`, `.env.example`, `.gitignore`, `services/workflow/.../agent/persist.py`, `data/samples/generator/common.py`, plus the ADR-0044 files listed above.
