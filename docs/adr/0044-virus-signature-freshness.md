# ADR-0044 · Virus signature freshness: a separate updater, two age limits, and files that wait

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-28 | Vishath | SPEC-07 R07-3 (one age limit), in part |

## Context and problem

Every file is scanned by ClamAV before anything reads it (architecture section 10). R07-3 made stale signatures fail closed: older than `SCAN_SIGNATURE_MAX_AGE_HOURS` (24, 72 locally), the scanner counts as down; the job retries for about two and a half minutes (5 s, 30 s, 120 s) and is dead-lettered.

On 2026-11-28 the first SPEC-23 evaluation run stalled: ClamAV had published no daily database since 25 November 06:26 UTC, so the newest signatures in the world were 73.5 hours old. freshclam was working and reported "daily.cld database is up-to-date (version: 28194)". The scan worker refused every file anyway, and each one was dead-lettered within minutes; the email never became a case, and nothing showed a person why.

So one rule, signature age, could not tell two different states apart:

| State | Newer signatures exist? | Safe to scan? |
| --- | --- | --- |
| Our updater cannot reach ClamAV | Perhaps, and we are missing them | No |
| Our updater reaches ClamAV and it has nothing newer | No | Yes, within reason |

Three further problems showed up:

- The ClamAV container ran clamd and freshclam together, so the process that parses hostile files also had internet access.
- The image's freshclam checked once a day (`FRESHCLAM_CHECKS` defaults to 1), little margin under a 72-hour limit.
- An outage longer than two and a half minutes lost files: dead-lettered, with no automatic recovery, and no alert naming the cause.

## Decision drivers

- Never scan with signatures that may be missing known threats (fail closed stays).
- Do not stop all intake when ClamAV is merely quiet.
- The scanner that opens attachments has no route to the internet.
- A scanner outage delays files; it never loses them silently.
- Someone is told, with the cause, before candidates notice.

## Considered options

1. Raise `SCAN_SIGNATURE_MAX_AGE_HOURS` (7 days, say). Simple, but it also hides a broken updater for a week.
2. The scan worker asks ClamAV's mirror for the newest version itself. It needs internet access in the worker that holds quarantined files, against architecture section 7.
3. **A separate updater that records each successful check, and two limits in the scan worker.**

## Decision

Option 3.

**Updater** (`clamav-updater`, `deploy/clamav/updater.sh`): the same ClamAV image, the only ClamAV process on the `egress` network. It runs freshclam every two hours (`CLAMAV_UPDATE_INTERVAL_S=7200`, twelve checks a day, ClamAV's own default), and again after 15 minutes when a check fails. freshclam exits 0 when it downloaded something and also when ClamAV has nothing newer, and non-zero when it could not ask; only on 0 does the updater write `{"checked_at", "daily_version"}` to `status.json` on the `clamav-status` volume, atomically. It is healthy once the first check is recorded, and clamd starts after it, so a fresh volume still gets its first download.

**clamd** (`clamav`): `CLAMAV_NO_FRESHCLAMD=true`, on the internal `scan` network only. It reloads new signatures itself (`SelfCheck`, every 10 minutes).

**Scan worker** (`lanyard_scan.freshness`), reading `status.json` read-only:

| Signature age | Trusted when |
| --- | --- |
| Up to `SCAN_SIGNATURE_MAX_AGE_HOURS` (24; 72 locally) | Always |
| Up to `SCAN_SIGNATURE_HARD_MAX_AGE_HOURS` (168) | The updater's last successful check is under `SCAN_UPDATER_MAX_SILENCE_HOURS` (6) old, and clamd has loaded at least the daily version that check found |
| Older | Never |

A missing or malformed status file counts as no check. Without `SCAN_UPDATER_STATUS_FILE` only the first limit applies (the R07-3 behaviour).

**Files wait instead of being dropped.** While the scanner is unavailable (down, or its signatures not trusted), the scan worker raises `DependencyUnavailable` (py-common). The consumer holds the message: round the longest delay queue (120 s), without counting a failed attempt, until `SCAN_OUTAGE_HOLD_HOURS` (24) after the upload; after that the usual retries and the dead-letter queue apply, so an outage that outlasts the hold still ends somewhere a person looks. Holding is counted as outcome `held` in `lanyard_messaging_messages_total`.

**Alerts** (Grafana): updater silent over 6 hours (page); files held for 10 minutes (page); signatures over 72 hours old (warning, since scanning goes on while the updater confirms). New gauge: `lanyard_clamav_updater_silence_seconds`.

**Evaluation** (SPEC-23): before the first email, `make eval` checks the API, the database and that every queue a case passes through has a consumer; during the run, a file unscanned for `EVAL_SCAN_STALL_S` (300) stops the whole run with the cause, instead of every case waiting out its timeout.

## Consequences

- The 2026-11-28 situation scans normally: 73.5-hour-old signatures, confirmed current by a check minutes earlier.
- A broken updater still stops scanning, at most 6 hours after its last good check once the signatures pass 24 hours, and pages someone.
- The hard limit caps the exposure if ClamAV itself stops publishing: past 7 days nothing is scanned, whatever the updater says.
- clamd loses internet access; only the updater can reach ClamAV's mirror.
- One more container and one small volume. `make up` starts the updater before clamd.
- Files uploaded during an outage are scanned when it ends, up to 24 hours later, rather than lost.
- Not done here: showing "scanning delayed" to the coordinator on the case. Held files stay `pending`, as before. Production (SPEC-25) should mirror ClamAV's databases privately (ClamAV's `cvdupdate`) instead of every installation using the public mirror.
