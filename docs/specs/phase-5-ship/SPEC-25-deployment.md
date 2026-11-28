# SPEC-25 · Deployment

| Phase | Status | Scope level · priority | Branch |
| --- | --- | --- | --- |
| 5 · Ship | Not started | Simple · Must for one-command local start; hosted deployment is Could (cut line 3) | `spec/25-deployment` |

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

- [ ] Following the runbook takes a fresh VM to a running stack.
- [ ] A release tag deploys only after approval.
- [ ] Breaking `/readyz` on purpose triggers a rollback to the previous SHAs.
- [ ] One backup has been restored successfully.

## Commit plan

| # | Message | Stage |
| --- | --- | --- |
| 1 | `build(deploy): add production compose files for app and ops VMs` | Compose files |
| 2 | `build(deploy): add Caddy, egress proxy and network rules` | Caddy, proxy config |
| 3 | `build(deploy): add SOPS-encrypted configuration` | `.sops.yaml`, encrypted env |
| 4 | `build(deploy): add VM bootstrap runbook and hardening script` | Runbook, script |
| 5 | `build(deploy): add deploy script with health checks and rollback` | `deploy.sh` |
| 6 | `ci: deploy release tags after approval` | `release.yml` |
| 7 | `build(deploy): add backup and restore scripts` | Backup scripts, runbook |

## Agent notes

Migrations must be expand-and-contract, so rollback never needs a down-migration. If time runs short, deploy the app VM first; the ops VM follows.

## Review additions

**R25-1 · Every process in the production files** (REVIEW G36). Start from the `deploy/compose/app.yml` entries the service specs added and include every process: API (2 replicas), web, scan worker with ClamAV and freshclam, workflow workers per lane, action runner, outbox relay, scheduler, prompt watchdog, ingestion worker, model server, fake Orbit MCP server (demo), optional Lanyard MCP server, OTel collector. Containers run as non-root with read-only root filesystems where possible, `no-new-privileges` and dropped capabilities (Arch §20). Lands in commit 1.

- [ ] `docker compose config` on the app VM file lists every process above.

**R25-2 · The egress allow-list** (Arch §20; providers decided 2026-11-27). Lands in commit 2. Allow only:

- `api.openai.com` (chat and embeddings);
- `api.anthropic.com` (fallback);
- Google: `gmail.googleapis.com`, `pubsub.googleapis.com`, `oauth2.googleapis.com`, `sheets.googleapis.com`, and `www.googleapis.com` for token-signing keys;
- Slack's webhook host;
- registered MCP servers;
- the ClamAV mirror.

The API joins `egress` only for the Google hosts (Gmail fetch, pull mode, OIDC key fetch). Workers keep the rest. The Pub/Sub push endpoint is reached through Caddy, as any webhook is.

- [ ] A request from a workflow container to an unlisted host is refused by the proxy.

**R25-3 · Queue-depth autoscaler and connection pooling** (REVIEW G46, Arch §22, Could). A small script reads queue depth and oldest-message age per lane and runs `docker compose up --scale` within a minimum and maximum per service; PgBouncer with one pool per service. New commit 8, or cut.

**R25-4 · If hosting is cut** (cut line 3). The video is recorded against the local stack (`make up`), and the README says so. `deploy/` still holds the files written so far, marked as untested where they are.

**R25-5 · A database UI at `db.lanyard.vishathamarasinghe.com`** (user request, 2026-11-28). pgAdmin 4, pinned to an exact version, on the internal `admin` network (Caddy's side), `core` (its only route to Lanyard's Postgres) and `langfuse` (Langfuse's), with no published port. Caddy serves it behind the admin gate: basic auth, plus an optional IP allow-list (`ADMIN_ALLOWED_IPS`, open by default because the operators' addresses change; decisions log). pgAdmin keeps its own logins (the first admin's email and password come from the SOPS file). `deploy/pgadmin/servers.json` pre-registers two connections with a password file written by the `ops-setup` job: Lanyard's Postgres as a new `lanyard_readonly` role (SELECT and read-only transactions only, under row-level security with a default tenant, without `sessions` or `users.password_hash`; migration 0011) and Langfuse's Postgres as `langfuse_readonly`. Admin credentials are never pre-registered; a deliberate fix means typing them in. The migration lives in `packages/db` (outside this spec's paths; approved by this addition), with `POSTGRES_READONLY_USER` and `POSTGRES_READONLY_PASSWORD` in `.env.example`. VM only: the laptop already reaches Postgres on a `dev-ports.yml` port. Lands in commit 1 (compose and migration) and commit 2 (Caddy route).

- [ ] Logged in as the read-only connection, an `UPDATE` on any Lanyard table is refused.
- [ ] `db.lanyard.vishathamarasinghe.com` without the gate's credentials gets 401, and from outside `ADMIN_ALLOWED_IPS` (when set) 403.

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
