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

**R25-5 · A database UI at `db.lanyard.vishathamarasinghe.com`** (user request, 2026-11-28). Run pgAdmin 4, pinned to an exact version, on `edge` and `core` (its only route to Postgres), with no published port: Caddy serves it, and only from allow-listed addresses. pgAdmin keeps its own user logins (no default account; the first admin's email and password come from the SOPS file). A `servers.json` pre-registers two connections: Lanyard's Postgres as a new `lanyard_readonly` role (SELECT on the application schema, nothing else, no access to encrypted identity columns beyond what RLS views already expose) and Langfuse's Postgres read-only. Admin credentials are never pre-registered; a deliberate fix means typing them in. The role needs a new migration in `packages/db` (outside this spec's paths; approved by this addition), with `POSTGRES_READONLY_USER` and `POSTGRES_READONLY_PASSWORD` in `.env.example`. pgAdmin also runs in the local stack on a `dev-ports.yml` port. Lands in commit 1 (compose and migration) and commit 2 (Caddy route).

- [ ] Logged in as the read-only connection, an `UPDATE` on any Lanyard table is refused.
- [ ] `db.lanyard.vishathamarasinghe.com` from an address outside the allow-list gets 403.

## Decisions log

_Filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
| 2026-11-28 | Public hostnames | Netlify DNS A records to the VPS (77.216.143.58), no AAAA (the VPS has no working IPv6 egress): `lanyard` (web), `api.lanyard` (API, Gmail push, webhooks), `files.lanyard` (SeaweedFS signed URLs), `langfuse.lanyard`, `grafana.lanyard`, `db.lanyard` (pgAdmin), `rabbitmq.lanyard` (management UI), `qdrant.lanyard` (dashboard). The admin hosts sit behind auth and an IP allow-list in Caddy | User; Claude created the records |
| 2026-11-28 | One VM or two | One VPS (8 vCPU, 23 GB, Ubuntu 24.04) runs both the app and the ops compose files | User |
| 2026-11-28 | Which database UI, and as which role | pgAdmin 4, connecting by default as a new read-only role (R25-5) | User |
