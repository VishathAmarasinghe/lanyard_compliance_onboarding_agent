# SPEC-25 · Deployment

| Phase | Status | Scope level · priority |
| --- | --- | --- |
| 5 · Ship | Done (the tag path awaits its first tagged run) | Simple · Must for one-command local start; hosted deployment is Could (cut line 3) |

## Goal

A release tag deploys Lanyard to the VM after approval, with health checks, a smoke test, automatic rollback and backups.

## Depends on

SPEC-24.

## Paths

`deploy/`, `.github/workflows/release.yml`.

## Context to read

- `docs/architecture.md` §25 (CI/CD and deployment: VMs, deploy steps, configuration)
- `docs/architecture.md` §20 (Security architecture: network zones, host, secrets)
- `docs/architecture.md` §21 (Failure handling and resilience: backups)
- `docs/architecture.md` §22 (Scalability and performance: scaling on one VM, growth path)
- `docs/product/build-scope.md` — P6, cut lines

## Builds

- Production compose files for the app VM and the ops VM (architecture section 25).
- Caddy with TLS and security headers; an allow-listing egress proxy; the four Docker networks.
- SOPS-encrypted environment files decrypted with an age key on the VM.
- A VM bootstrap runbook and hardening script: ufw, SSH keys only, fail2ban, unattended upgrades, Docker.
- `deploy.sh`: pull the release's SHAs, migrate, restart one service at a time, wait for `/readyz`, run the smoke test, roll back on failure.
- `release.yml`: on a version tag, wait for environment approval, then run `deploy.sh` over SSH with a restricted key.
- Backups: nightly encrypted Postgres dump with WAL archiving, and bucket sync, both off the VM; a restore runbook.

## Acceptance

- [x] Following the runbook takes a fresh VM to a running stack. (The VPS was fresh Ubuntu 24.04 on 2026-11-28: bootstrap, then releases `3e6dc7444c78` and `fb0e22c`; all 9 hosts answer with valid certificates.)
- [ ] A release tag deploys only after approval.
- [x] Breaking `/readyz` on purpose triggers a rollback to the previous SHAs. (2026-11-29: release `deadbeef0001` pointed both API replicas at a missing Valkey; `api /readyz failed`, then `rolled back to fb0e22c…`, recorded in `state/history`.)
- [x] One backup has been restored successfully. (2026-11-29: `restore.sh test` on the first nightly backup; every table's count matched live.)

## Agent notes

Migrations must be expand-and-contract, so rollback never needs a down-migration. If time runs short, deploy the app VM first; the ops VM follows.

## Review additions

**R25-1 · Every process in the production files** (REVIEW G36). Start from the `deploy/compose/app.yml` entries the service specs added and include every process: API (2 replicas), web, scan worker with ClamAV and freshclam, workflow workers per lane, action runner, outbox relay, scheduler, prompt watchdog, ingestion worker, model server, fake Orbit MCP server (demo), optional Lanyard MCP server, OTel collector. Containers run as non-root with read-only root filesystems where possible, `no-new-privileges` and dropped capabilities (Arch §20).

- [x] `docker compose config` on the app VM file lists every process above.

**R25-2 · The egress allow-list** (Arch §20; providers decided 2026-11-27). Allow only:

- `api.openai.com` (chat and embeddings);
- `api.anthropic.com` (fallback);
- Google: `gmail.googleapis.com`, `pubsub.googleapis.com`, `oauth2.googleapis.com`, `sheets.googleapis.com`, and `www.googleapis.com` for token-signing keys;
- Slack's webhook host;
- registered MCP servers;
- the ClamAV mirror.

The API joins `egress` only for the Google hosts (Gmail fetch, pull mode, OIDC key fetch). Workers keep the rest. The Pub/Sub push endpoint is reached through Caddy, as any webhook is.

- [x] A request from a workflow container to an unlisted host is refused by the proxy. (`example.com` → 403 from the proxy; `api.openai.com` allowed; a direct connection has no route.)

**R25-3 · Queue-depth autoscaler and connection pooling** (REVIEW G46, Arch §22, Could). **Cut** for this build (decisions log, 2026-11-29). A small script reads queue depth and oldest-message age per lane and runs `docker compose up --scale` within a minimum and maximum per service; PgBouncer with one pool per service.

**R25-4 · If hosting is cut** (cut line 3). The video is recorded against the local stack (`make up`), and the README says so. `deploy/` still holds the files written so far, marked as untested where they are.

**R25-5 · A database UI at `db.lanyard.vishathamarasinghe.com`** (user request, 2026-11-28). pgAdmin 4, pinned to an exact version, on the internal `admin` network (Caddy's side), `core` (its only route to Lanyard's Postgres) and `langfuse` (Langfuse's), with no published port. Caddy serves it behind the admin gate: basic auth, plus an optional IP allow-list (`ADMIN_ALLOWED_IPS`, open by default because the operators' addresses change; decisions log). pgAdmin keeps its own logins (the first admin's email and password come from the SOPS file). `deploy/pgadmin/servers.json` pre-registers two connections with a password file written by the `ops-setup` job: Lanyard's Postgres as a new `lanyard_readonly` role (SELECT and read-only transactions only, under row-level security with a default tenant, without `sessions` or `users.password_hash`; migration 0011) and Langfuse's Postgres as `langfuse_readonly`. Admin credentials are never pre-registered; a deliberate fix means typing them in. The migration lives in `packages/db` (outside this spec's paths; approved by this addition), with `POSTGRES_READONLY_USER` and `POSTGRES_READONLY_PASSWORD` in `.env.example`. VM only: the laptop already reaches Postgres on a `dev-ports.yml` port.

- [x] Logged in as the read-only connection, an `UPDATE` on any Lanyard table is refused. (Live, with pgAdmin's password file: `cannot execute UPDATE in a read-only transaction`; `users.password_hash` denied; Langfuse's role refuses DELETE.)
- [x] `db.lanyard.vishathamarasinghe.com` without the gate's credentials gets 401, and from outside `ADMIN_ALLOWED_IPS` (when set) 403. (401 live; 403 with and without credentials checked on the same Caddyfile with a narrowed allow-list.)

## Decisions log

_Filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-28 | Public hostnames | Netlify DNS A records to the VPS (77.216.143.58), no AAAA (the VPS has no working IPv6 egress): `lanyard` (web), `api.lanyard` (API, Gmail push, webhooks), `files.lanyard` (SeaweedFS signed URLs), `langfuse.lanyard`, `grafana.lanyard`, `db.lanyard` (pgAdmin), `rabbitmq.lanyard` (management UI), `qdrant.lanyard` (dashboard). The admin hosts sit behind auth and an IP allow-list in Caddy | User; Claude created the records |
| 2026-11-28 | One VM or two | One VPS (8 vCPU, 23 GB, Ubuntu 24.04) runs both the app and the ops compose files | User |
| 2026-11-28 | Which database UI, and as which role | pgAdmin 4, connecting by default as a new read-only role (R25-5) | User |
| 2026-11-28 | Where the stack runs | One Compose project, `lanyard`, from infra + app + ops + `prod.yml`; the app and ops stacks share the internal `lanyard-ops` network as on a laptop. Langfuse, Grafana and Prometheus keep their 127.0.0.1 ports (reachable by SSH tunnel only) | Claude |
| 2026-11-28 | Read-only role and RLS | `lanyard_readonly` stays NOBYPASSRLS (every role keeps that invariant, `test_service_roles_cannot_bypass_row_level_security`); `make migrate` gives it the first `LANYARD_TENANTS` entry as its default `app.tenant_id` | Claude |
| 2026-11-28 | The admin gate | Basic auth (a base64 bcrypt hash in the SOPS file) plus an optional `ADMIN_ALLOWED_IPS`, open by default: a fixed allow-list would lock the operators out from changing addresses. pgAdmin, RabbitMQ, Qdrant and Mailpit sit behind it; Langfuse and Grafana keep only their own logins, since Langfuse's public API uses Basic auth itself | Claude |
| 2026-11-28 | The egress proxy | Squid (`ubuntu/squid`), CONNECT to 443 only, by host name; `egress` becomes internal on the VM. Workers use `HTTPS_PROXY` with a `NO_PROXY` of every in-stack host; freshclam uses `HTTPProxyServer`. The API stays off `egress` while `EMAIL_MODE=test` (no Google calls); joining it for Gmail mode needs Node's proxy support, noted for then | Claude |
| 2026-11-28 | Email, Sheets and Slack on the VM | No Gmail, Sheets or Slack credentials exist yet: `EMAIL_MODE=test` (signed webhook at `api.<domain>`), `SHEET_BACKEND=xlsx`, Slack `log`. Outbound email lands in Mailpit, served at `mail.<domain>` behind the gate (DNS record added) | Claude |
| 2026-11-28 | The read-only MCP server | Served at `https://api.<domain>/mcp` (no extra host); `MCP_SERVER_ALLOWED_HOSTS` includes `api.<domain>` | Claude |
| 2026-11-28 | Secrets | `deploy/scripts/new-production-env.py` writes every `.env.example` key with fresh secrets; SOPS + age, one key on the VM (`/opt/lanyard/age/keys.txt`) and with the operator. `compose.sh` decrypts into /dev/shm for one command and deletes it | Claude |
| 2026-11-28 | Host hardening | ufw (22 rate-limited, 80, 443), keys-only SSH, fail2ban, unattended upgrades. SSH is not limited to fixed addresses (the operator's and GitHub's change); the release key is restricted by a forced command instead. IPv6 is off on the host: its route resets connections, which broke image pulls | Claude |
| 2026-11-29 | Approval before deploy | GitHub refuses required reviewers on this private repository's plan (HTTP 422), and the user asked for no branch rules. So a tag push only checks the images; the deploy runs when a person starts `release` by hand for that tag (workflow_dispatch), and that run is the approval | Claude |
| 2026-11-29 | The first release | Built on the VM (`deploy.sh <id> --build`) from the working tree: the GHCR images of the committed SHAs cannot be pulled with the CLI's token (no `read:packages`). Later releases pull from GHCR through release.yml | Claude |
| 2026-11-29 | Backups off the VM | `backup.sh` copies off the VM when `BACKUP_REMOTE` is set; no off-site target exists yet, so backups stay on the VM until the user provides one | Claude |
| 2026-11-29 | Reranker timeouts on the VM | The first live run was degraded (`reranker failed (ReadTimeout)`): five parallel searches exceed 20 s here too. Production uses the settings SPEC-23 validated (0 of 43 runs degraded, retrieval benchmark unchanged): `SEARCH_RERANK_TIMEOUT_S=120`, `SEARCH_POLICY_TOOL_TIMEOUT_S=150`, `SEARCH_FUSED_LIMIT=10`. The next runs were not degraded | Claude |
| 2026-11-29 | One-off jobs and paths | The jobs read the whole settings file, whose `.env.example` paths are laptop-relative (`PROMPTS_DIR=prompts`); `prod.yml` pins the four path settings to the images' own locations | Claude |
| 2026-11-29 | What the smoke test proves | A route counts only from a decision made after the smoke email arrived (the sample's placement keeps one case across runs); a degraded run is reported, not failed, since a provider outage also degrades | Claude |
| 2026-11-29 | Caddy directive order | The admin gate and Qdrant's redirect sit in `route` blocks: Caddy's default order runs `redir` and `basic_auth` before `respond`, which answered outsiders with a redirect or a password prompt | Claude |
| 2026-11-29 | R25-3 | Cut: one VPS with the fixed worker pools carries the demo load; recorded as the growth path in architecture §22 | Claude |
| 2026-11-29 | Follow-ups found live (other specs) | onnxruntime 1.32 sends Microsoft telemetry from the workers (the proxy refuses it; `onnxruntime.disable_telemetry_events()` at start-up belongs in SPEC-13/SPEC-12 code). Langfuse rejects about 1 span in 10 (`body: Invalid input`, ZodError) while the rest arrive (SPEC-21). The act-1 sample's contract date (11 Dec) differs from the seeded placement (14 Dec), so act 1 routes to review until SPEC-27's date-relative demo seed | Claude |
| 2026-12-11 | A smaller footprint (the VM will host a second application) | The owner chose level 1 of three: no feature loss. Measured first: idle Lanyard used about 2.5 of 8 cores and 13 GB. `prod.yml` now gives every long-running service a CPU and memory limit (about twice its 12-day `memory.peak`), and runs health checks every 30 s with `start_interval: 5s`. RabbitMQ's check is `nc -z` on 5672: `rabbitmq-diagnostics` started an Erlang VM per probe (about 0.6 of a core) and timed out on a busy host. Langfuse's ClickHouse drops the system log tables Langfuse never reads (`deploy/clickhouse/system-logs.xml`, Langfuse's recommended block; 3.2 GB against 0.5 MB of traces) and logs at `warning`. Mailpit is parked (profile `never`; the action runner sends with `ACTIONS_EMAIL_TRANSPORT=gmail`, and `mail.<domain>` is gone), and pgAdmin starts on demand (profile `admin`); `deploy.sh` removes parked containers once a release is live. Levels 2 (merging the lane workers, one API replica) and 3 (Langfuse and Grafana out of production) were not taken | Claude |
| 2026-12-11 | The model server keeps 4 threads | Halving them was in the level-1 plan, but a rerank slower than `SEARCH_RERANK_TIMEOUT_S` (20 s) drops search to the fused order and marks it degraded; it is capped at 4 cores instead | Claude |
| 2026-12-11 | Deploying from `dev` | The owner asked to deploy without going through `main`. `main.yml` builds images on pushes to `main` and `dev`; `release.yml`'s manual run takes `ref`: a release tag, `dev` or `main` (the newest commit of that branch). Starting the run by hand is still the approval | Claude |
| 2026-12-11 | The first deploy from `dev` (6813f40) rolled back | Compose 5.8 on the VM refuses `start_interval` unless the compose file sets `start_period` (an image's HEALTHCHECK `--start-period` does not count; the laptop's Compose 2.33 does not check), so 11 services kept the old release; `deploy.sh` ignored the failed `up` and the smoke test then failed. Every service using the 30 s anchors now sets `start_period` (30 s; 60 s ingestion, 120 s model server), checked with `up --dry-run` on the VM, and a failed restart now fails the deploy | Claude |
