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

## Decisions log

_Empty at the start; filled during the build._

| Date | Question | Decision | By |
| --- | --- | --- | --- |
