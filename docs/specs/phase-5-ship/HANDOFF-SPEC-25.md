# HANDOFF · SPEC-25 deployment (temporary, delete when SPEC-25 is done)

Written 2026-11-28 when the session hit its usage limit. Read `CLAUDE.md`, then this file, then `SPEC-25-deployment.md`. **Nothing is committed or staged.** The user commits; never run git commit/add/push.

## The goal (the user's words, summarised)

Deploy the whole application to the user's **one** VPS, securely, following phase 5 (SPEC-25). Everything runs on that VPS and must work through the URLs. Use `gh` where useful. **Don't create any branch-related rules** (no branch protection, no deployment branch policies).

## Access

| What | Where |
| --- | --- |
| VPS | `77.216.143.58`, Ubuntu 24.04, 8 vCPU, 23 GB, 290 GB, 4 GB swap. Admin login `vishamar`; its password (needed for `sudo -S`) is in `VPS.txt` at the repo root (untracked, **not gitignored**: never stage it) |
| SSH | **Password login is OFF.** Key: `~/.ssh/lanyard_vps_ed25519` on the laptop. `ssh -i ~/.ssh/lanyard_vps_ed25519 -o IdentitiesOnly=yes vishamar@77.216.143.58`. ufw rate-limits SSH (6 new connections in 30 s get blocked), so reuse one connection: ControlMaster with `ControlPath ~/.ssh/cm-%C` (a long path fails) |
| sudo | `printf '%s\n' "$PW" \| ssh … 'sudo -S -p "" <cmd>'`, with PW taken from `VPS.txt` |
| age key (SOPS and backups) | Laptop: `~/.config/sops/age/lanyard.txt` (set `SOPS_AGE_KEY_FILE` to it). VPS: `/opt/lanyard/age/keys.txt` (deploy:deploy, 0640). Public key `age1q6rmr4p64cqj5c2dfpf7upcvydrcrvf5dlhcfhyh399xzdfzncgqtwn4jj` |
| Laptop tools | `/opt/homebrew/bin/sops` 3.13.3 and `/opt/homebrew/bin/age` 1.3.2 |
| GitHub | `gh` is logged in as `VishathAmarasinghe` (scopes: repo, workflow, read:org, gist; **no read:packages**). Repo `VishathAmarasinghe/lanyard_compliance_onboarding_agent` (private). An environment **`Lanyard - Production`** already exists, with no rules and no secrets |
| DNS | Netlify, `app.netlify.com/teams/vishathamarasinghe/dns/vishathamarasinghe.com` (Claude in Chrome works there). Leave the apex, `www` and `dev.rudi` alone |

## Done

1. **DNS:** A records to 77.216.143.58, no AAAA (the VPS has no IPv6 egress) for `lanyard`, `api.lanyard`, `files.lanyard`, `langfuse.lanyard`, `grafana.lanyard`, `db.lanyard`, `rabbitmq.lanyard` and `qdrant.lanyard`. **Still to add: `mail.lanyard`** (the Caddyfile serves Mailpit there).
2. **The VPS is bootstrapped and hardened** by `deploy/scripts/bootstrap-vm.sh`: Docker 29 with Compose v5, sops and age, ufw (22 limit, 80, 443 tcp/udp), keys-only SSH, fail2ban, unattended upgrades, swap, sysctl and a `deploy` user. `vishamar` is in the docker and deploy groups. `/opt/lanyard/{age,backups,releases,run,state}` exist.
3. **SSH gate:** installed at `/usr/local/sbin/lanyard-ssh-gate` (root). The CI deploy key is **not yet** in `/home/deploy/.ssh/authorized_keys`.
4. **Release files copied:** release id `3e6dc7444c78` is in `/opt/lanyard/releases/3e6dc7444c78/`, owned by deploy. That ID is a content hash: HEAD `50d38cd` plus the uncommitted SPEC-25 work. The file list was `git ls-files -co --exclude-standard`, minus `VPS.txt` and `.env`. If you change files, copy them again (see step 1 below).
5. **Code written (uncommitted). Commit grouping follows SPEC-25's commit plan:**
   - Commit 1, compose and migration:
     - `deploy/compose/prod.yml`: the VM overlay. One compose project `lanyard` = infra + app + ops + prod. It adds Caddy, the `api-2` replica, the Squid `egress-proxy`, pgAdmin, WAL archiving, `egress` made internal, the new `admin` and `internet` networks, and one-off jobs in the `jobs` profile: `migrate`, `seed`, `ops-setup`, `ingest-demo`.
     - `packages/db/.../v0011_readonly_role.py`: the `lanyard_readonly` role. SELECT only and read-only transactions, NOBYPASSRLS, no `sessions` and no `users.password_hash`.
     - `settings.py` and `migrate.py`: `POSTGRES_READONLY_*`, and the role's default `app.tenant_id` set to the first of `LANYARD_TENANTS`.
     - Tests in `packages/db/tests` (conftest, test_db_security). **All 62 db tests pass.**
   - Commit 2, Caddy, proxy and network rules: `deploy/caddy/Caddyfile`, `deploy/egress/squid.conf`, `deploy/pgadmin/servers.json`, and the proxy lines added to `deploy/clamav/updater.sh`.
   - Commit 3, SOPS:
     - `.sops.yaml`.
     - `deploy/env/production.sops.env`: the full production settings, encrypted, every secret freshly generated, the real OpenAI key taken from `.env`.
     - `deploy/scripts/new-production-env.py`: the generator.
     - `.env.example`: new keys `POSTGRES_READONLY_*` and a "Deployment (SPEC-25)" section.
   - Commit 4, bootstrap: `deploy/scripts/bootstrap-vm.sh`.
   - Commit 5, deploy: `deploy/scripts/compose.sh` (decrypts into /dev/shm for one command), `deploy/scripts/deploy.sh` (`<sha> --pull|--build`, `--rollback`), `deploy/scripts/smoke.sh`, `deploy/scripts/ops-setup.sh`.
   - Commit 6, release: `deploy/scripts/ssh-gate.sh`; **`.github/workflows/release.yml` is NOT written yet.**
   - Commit 7, backups: `deploy/scripts/backup.sh`, `deploy/scripts/restore.sh`, `deploy/systemd/*` (the units are **not installed** on the VM yet).
   - Docs: `SPEC-25-deployment.md` gained R25-5 (pgAdmin) and three decisions-log rows.

## Next steps, in order

1. **First deploy (build on the VM).** The images can't be pulled from GHCR: the token has no read:packages and the work isn't pushed. On the VPS:
   ```
   sudo -u deploy LANYARD_SMOKE=0 /opt/lanyard/releases/3e6dc7444c78/deploy/scripts/deploy.sh 3e6dc7444c78 --build
   ```
   Run it in the background; the first build plus ClamAV's first signature download can take 20 to 40 minutes. If you edit files first, re-copy them with `rsync -a --files-from=<list> -e ssh ./ vps:/opt/lanyard/releases/<id>/`, then `sudo chown -R deploy:deploy` that folder. Use a new id if the content changed.
2. **Fix whatever breaks. Nothing has run end to end yet.** Untested spots to watch:
   - `prod.yml` merging: `extends` for `api-2`, the `environment: *egress-proxy-env` merges, and `<<: [*job-env, *egress-proxy-env]`.
   - The `ubuntu/squid:6.6-24.04_edge` image and its config path.
   - The Caddy `admin_gate` with `ADMIN_ALLOWED_IPS` expanded from the environment (the value is quoted in the env file).
   - pgAdmin's `PassFile` (if it doesn't work, operators type the read-only password).
   - Whether httpx honours `HTTPS_PROXY` for OpenAI calls. Check `docker logs lanyard-egress-proxy-1`.
   - Whether the API serves `/readyz` and `/healthz` at the root.
   - The table names in `restore.sh` (`placements`, `candidates`: check they exist).
   - The seed's DEMO password length check: the generated passwords are 20 characters.
3. **Data:** `…/compose.sh run --rm seed`, then `…/compose.sh run --rm ingest-demo`, which needs OpenAI through the proxy.
4. **Smoke:** `deploy/scripts/smoke.sh 3e6dc7444c78`, then open every URL in a browser.
5. **Add `mail.lanyard`** in Netlify DNS.
6. **Backups:**
   - Install the `deploy/systemd/*` units to `/etc/systemd/system`, then `systemctl enable --now lanyard-backup.timer lanyard-restore-test.timer`.
   - Run `backup.sh` once, then `restore.sh test <dir>`. This is the acceptance check: one backup restored.
   - Off-VM: `BACKUP_REMOTE` is empty because no off-site target exists yet. Tell the user.
7. **`release.yml`** (commit 6):
   - On a `v*.*.*` tag, `environment: Lanyard - Production`.
   - It rsyncs `deploy/ config/ data/ scripts/ .env.example` to `/opt/lanyard/releases/<sha>/` as the `deploy` user, then runs `ssh deploy@host "deploy <sha>"` with `${{ github.token }}` (`packages: read`) piped on stdin.
   - Actions pinned by SHA (see `main.yml`).
   - Secrets via `gh secret set --env "Lanyard - Production"`: `DEPLOY_SSH_KEY` (a new ed25519 key whose public half goes in `/home/deploy/.ssh/authorized_keys` as `restrict,command="/usr/local/sbin/lanyard-ssh-gate" …`), `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` (`ssh-keyscan`).
   - Approval: try adding the user as a required reviewer on the environment with `gh api -X PUT repos/…/environments/Lanyard%20-%20Production`. A private repo on a free plan may refuse; if so, record that. **No branch policies.**
8. **Test rollback:** deploy a release whose `/readyz` is broken on purpose and confirm `deploy.sh` rolls back. That's an acceptance check.
9. **Write `deploy/README.md`** (the runbook): fresh VM, then bootstrap, the age key, the first deploy, seed, release key, backups and restore. Several scripts already cite "deploy/README.md".
10. **Finish SPEC-25's paperwork:**
    - Fill its decisions log: one VPS, the build-on-VM first deploy, Squid as the proxy, basic auth plus an optional IP allow-list instead of a fixed allow-list, the readonly role under RLS, mcp at `api.<domain>/mcp`, Mailpit public behind the gate, the API kept off `egress` while `EMAIL_MODE=test`, Langfuse and Grafana UIs localhost-published.
    - Fix R25-5's text: it says "only from allow-listed addresses", but the build uses basic auth plus an optional `ADMIN_ALLOWED_IPS`.
    - Tick acceptance boxes honestly. Update `docs/specs/README.md`.
    - Run `make check`, and `pre-commit run --files <new files>` (never `git add -N`).
11. **Report to the user:** the URLs, where the logins are (`SOPS_AGE_KEY_FILE=~/.config/sops/age/lanyard.txt sops decrypt deploy/env/production.sops.env | grep -E 'PASSWORD|ADMIN_BASIC|PGADMIN|LANGFUSE_INIT|GRAFANA'`; never print them into the repo), the open items, the staged-file list per commit, and suggested commit messages.

## Facts worth knowing

- **Logins:**
  - Web app: the seeded `DEMO_*` users (emails in `packages/db/.../seed/demo.py`, passwords in the SOPS file).
  - Langfuse: `admin@lanyard.vishathamarasinghe.com` / `LANGFUSE_INIT_USER_PASSWORD`.
  - Grafana: `admin` / `GRAFANA_ADMIN_PASSWORD`.
  - pgAdmin: `PGADMIN_DEFAULT_EMAIL` / `PGADMIN_DEFAULT_PASSWORD`.
  - Admin gate (db, rabbitmq, qdrant, mail): `lanyard` / `ADMIN_BASIC_AUTH_PASSWORD`.
- **Email:** `EMAIL_MODE=test` (signed webhook, so no Gmail credentials needed), `SHEET_BACKEND=xlsx`, Slack in `log` mode. Outbound email lands in Mailpit (`mail.<domain>`). No Anthropic key, so there's no fallback provider.
- **Reranker:** the laptop needed `SEARCH_RERANK_TIMEOUT_S=120`. Production uses the `.env.example` default; raise it in the SOPS file if the smoke test times out on reranking (`sops edit deploy/env/production.sops.env`).
- **Editing settings:** `sops edit deploy/env/production.sops.env` on the laptop with `SOPS_AGE_KEY_FILE` set, then copy the file to the release on the VPS.
- **Preferences:** the user wants root-cause fixes, no unplanned workarounds, and every decision written down (memory `away-decide-and-document`).
