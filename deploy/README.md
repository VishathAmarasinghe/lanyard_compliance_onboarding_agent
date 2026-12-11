# Deploying Lanyard

The runbook for the hosted instance (SPEC-25; architecture sections 20, 21 and 25). One VM runs everything on Docker Compose. Caddy is the only process the internet reaches.

| Host | Serves | Login |
| --- | --- | --- |
| `https://<domain>` | The web app (`/v1/*` goes straight to the API) | The admin and the compliance lead from the bootstrap seed (`PROD_ADMIN_*`, `PROD_LEAD_*`) |
| `https://api.<domain>` | The API for machines (email webhook, Gmail push), and `/mcp`, the read-only MCP server | HMAC, OIDC or bearer tokens |
| `https://files.<domain>` | Signed, short-lived document links (GET only) | The signature |
| `https://langfuse.<domain>` | Langfuse: traces, evaluations, prompts | `LANGFUSE_INIT_USER_EMAIL` / `_PASSWORD` |
| `https://grafana.<domain>` | Grafana: system dashboard and alerts | `admin` / `GRAFANA_ADMIN_PASSWORD` |
| `https://db.<domain>` | pgAdmin (read-only connections pre-registered), on demand: see "pgAdmin" below | Gate, then `PGADMIN_DEFAULT_EMAIL` / `_PASSWORD` |
| `https://rabbitmq.<domain>` | RabbitMQ console | Gate, then `RABBITMQ_ADMIN_USER` / `_PASSWORD` |
| `https://qdrant.<domain>` | Qdrant dashboard | Gate, then `QDRANT_READ_KEY` (or the write key) |

"Gate" means Caddy's basic auth (`ADMIN_BASIC_AUTH_USER` / `ADMIN_BASIC_AUTH_PASSWORD`), plus `ADMIN_ALLOWED_IPS` when you narrow it. Every value lives in `deploy/env/production.sops.env`. To read them:

```sh
export SOPS_AGE_KEY_FILE=~/.config/sops/age/lanyard.txt
sops decrypt deploy/env/production.sops.env | grep -E 'PASSWORD|ADMIN_BASIC|PGADMIN|LANGFUSE_INIT'
```

## Layout on the VM

```
/opt/lanyard/
  releases/<sha>/      one folder per release: deploy/, config/, data/, scripts/, .env.example
                       (plus the full sources when built on the VM), and RELEASE (image tag)
  current -> releases/<sha>
  state/               current, previous, history, deploy logs, deploy.lock
  age/keys.txt         the age private key (deploy:deploy, 0640)
  backups/<time>/      encrypted backups
/usr/local/sbin/lanyard-ssh-gate   forced command of the release key (root-owned)
```

Day-to-day commands go through the compose wrapper. It decrypts the settings into memory for one command at a time:

```sh
C=/opt/lanyard/current/deploy/scripts/compose.sh
sudo -u deploy $C ps
sudo -u deploy $C logs -f --tail 100 workflow-urgent
sudo -u deploy $C run --rm seed --profile bootstrap
```

## A fresh VM, start to finish

1. **DNS.** Add A records to the VM for `<domain>` and for `api`, `files`, `langfuse`, `grafana`, `db`, `rabbitmq` and `qdrant` under it. Add no AAAA unless the VM's IPv6 works end to end.
2. **Your SSH key.** `ssh-copy-id -i ~/.ssh/<key>.pub <admin>@<vm>`. Check that the key logs in before step 3, which turns passwords off.
3. **Bootstrap and harden.** `scp deploy/scripts/bootstrap-vm.sh <admin>@<vm>:/tmp/`, then `sudo ADMIN_USER=<admin> bash /tmp/bootstrap-vm.sh`. It is idempotent. It installs Docker, sops, age, ufw (22 rate-limited, 80, 443), keys-only SSH, fail2ban and unattended upgrades. It also turns IPv6 off (`LANYARD_IPV6=1` keeps it), adds swap, creates the `deploy` user and creates `/opt/lanyard`.
4. **The age key.** Copy the operator's key to `/opt/lanyard/age/keys.txt` (owner `deploy:deploy`, mode `0640`). It decrypts the settings and the backups.
5. **The gate.** `install -o root -g root -m 0755 deploy/scripts/ssh-gate.sh /usr/local/sbin/lanyard-ssh-gate`.
6. **The first release.** Copy the sources: tracked files and untracked-but-not-ignored ones, never `.env` or `VPS.txt`. Then build on the VM:
   ```sh
   rsync -a --files-from=<(git ls-files -co --exclude-standard | grep -vE '^(VPS\.txt|\.env)$') \
     ./ <admin>@<vm>:/tmp/lanyard-stage/
   sudo rsync -a --chown=deploy:deploy /tmp/lanyard-stage/ /opt/lanyard/releases/<id>/
   sudo -u deploy LANYARD_SMOKE=0 /opt/lanyard/releases/<id>/deploy/scripts/deploy.sh <id> --build
   ```
   The first run takes 20 to 40 minutes: the image builds, plus ClamAV's first signature download.
7. **Data.** The bootstrap profile writes only the tenant, its client defaults (`config/shared/client-defaults.yaml`), the shared country and agency rule layers (`config/shared/rules.yaml`) and two users: the admin (`PROD_ADMIN_EMAIL`, `_NAME`, `_PASSWORD`) and the compliance lead (`PROD_LEAD_*`). Clients, policies, people and contacts are then added in the app (SPEC-31, ADR-0049). The demo profile (`--profile demo`) refuses to run in production.
   ```sh
   sudo -u deploy $C run --rm seed --profile bootstrap
   ```
8. **Smoke test.** `sudo -u deploy /opt/lanyard/current/deploy/scripts/smoke.sh <id>`, then open every host in the table above.
9. **Backups.** See "Backups" below.
10. **Releases from GitHub.** See "Release key" below.

## Configuration

The settings are one SOPS-encrypted dotenv file, `deploy/env/production.sops.env`, encrypted to the age key in `.sops.yaml`. Every key of `.env.example` appears in it, and it overrides that file's defaults.

- **Edit:** `SOPS_AGE_KEY_FILE=~/.config/sops/age/lanyard.txt sops edit deploy/env/production.sops.env`, then commit. The next release picks it up. To apply it now, copy the file into the current release and run `$C up -d <service>`.
- **New VM or new domain:** run `python3 deploy/scripts/new-production-env.py --domain <domain> --openai-key-file .env > /tmp/p.env`, then `sops encrypt --filename-override deploy/env/production.sops.env --input-type dotenv --output-type dotenv /tmp/p.env > deploy/env/production.sops.env`, then `rm /tmp/p.env`. Every secret is freshly generated.
- **Never** commit the age private key, a decrypted file, `.env` or `VPS.txt`.

## Connect a mailbox

An admin connects the agency's Gmail mailbox at **Settings → Email** (`/admin/email`) with Google's sign-in (SPEC-28, ADR-0045). The API reads new email from that mailbox, and the action runner sends from it. The operator sets up Google Cloud once; after that, connecting, checking, reconnecting and disconnecting are done in the app, with no redeploy.

**1. Google Cloud, once per project** (console.cloud.google.com, the project that will own Lanyard's OAuth app):

1. **APIs:** enable the **Gmail API** and the **Cloud Pub/Sub API**.
2. **Consent screen** (Google Auth Platform → Branding, Audience, Data access):
   - User type: **Internal** if the mailbox is on a Google Workspace domain you administer. Otherwise **External**; then add the mailbox's address under Test users.
   - Scopes: `openid`, `email`, `.../auth/gmail.readonly`, `.../auth/gmail.send`.
3. **OAuth client** (Clients → Create client): type **Web application**. Authorised redirect URI: `https://<domain>/v1/admin/mailbox/oauth/callback`. This is the **web** domain, not `api.`, because Caddy sends `/v1` to the API there. It must match `GOOGLE_OAUTH_REDIRECT_URI` exactly. Keep the client ID and the client secret.
4. **Pub/Sub topic:** create a topic, for example `lanyard-gmail`. On the topic, grant `gmail-api-push@system.gserviceaccount.com` the **Pub/Sub Publisher** role. If an organisation policy restricts sharing to your domain, add an exception for that account.
5. **Push subscription:** create a service account for the push, for example `lanyard-push`, with no roles. Then create a subscription on the topic:
   - Delivery type **Push**. Endpoint `https://api.<domain>/v1/webhooks/email`.
   - **Enable authentication**, with that service account. Audience: `https://api.<domain>/v1/webhooks/email`, the value of `GMAIL_PUSH_AUDIENCE`.
   - Older projects may also need the Pub/Sub service agent to hold **Service Account Token Creator** on that service account.

**2. Settings** (`sops edit deploy/env/production.sops.env`, see "Configuration"):

```dotenv
GOOGLE_OAUTH_CLIENT_ID=<client ID>.apps.googleusercontent.com
LANYARD_SECRET_GOOGLE_OAUTH_CLIENT=<client secret>
GOOGLE_OAUTH_REDIRECT_URI=https://<domain>/v1/admin/mailbox/oauth/callback
LANYARD_SECRET_MAILBOX_TOKEN_KEY=<openssl rand -base64 32>   # new-production-env.py makes one
EMAIL_MODE=push
GMAIL_MAILBOX=<the mailbox address>
GMAIL_PUBSUB_TOPIC=projects/<project>/topics/lanyard-gmail
GMAIL_PUSH_AUDIENCE=https://api.<domain>/v1/webhooks/email
GMAIL_PUSH_SERVICE_ACCOUNT=lanyard-push@<project>.iam.gserviceaccount.com
ACTIONS_EMAIL_TRANSPORT=auto
```

- Production sends with `ACTIONS_EMAIL_TRANSPORT=gmail`, set in `prod.yml` whatever the settings file says: email goes only from the connected mailbox, and waits while none is connected or it needs reconnecting. Mailpit does not run in production (see "Resource limits"). On a laptop, `auto` sends through Mailpit when no mailbox is connected.
- A settings file generated before SPEC-28 lacks `LANYARD_SECRET_MAILBOX_TOKEN_KEY`. Add one. In production, with `GOOGLE_OAUTH_CLIENT_ID` set, the API refuses to start with `.env.example`'s dummy key.
- Changing the key makes the stored sign-in unreadable. The mailbox then shows "Needs reconnecting" and an admin reconnects it. No email is lost.
- Remove the old `GMAIL_READ_CREDENTIALS` and `GMAIL_SEND_CREDENTIALS` lines if they are still there. Nothing reads them now.

Commit, then release. To apply now, copy the file into the current release and run `$C up -d api api-2 action-runner`.

**3. Connect:** sign in to Lanyard as an admin and open Settings → Email. Click **Connect Gmail** and sign in as the mailbox. Leave both Gmail permissions ticked. The page should show "Connected", "Reads email" and "Sends replies", plus a "Gmail notifications until" date: the watch, which the API renews daily. Send an email with an attachment to the mailbox. It should become a case within a minute.

**On a laptop** (`EMAIL_MODE=pull`, no public endpoint):
- Use a **Pull** subscription instead of the push one. Give a service account the **Pub/Sub Subscriber** role on it, and put its JSON key, on one line, in `.env` as `LANYARD_SECRET_GMAIL_PUBSUB`.
- Set `GMAIL_PUBSUB_SUBSCRIPTION`.
- Add `http://localhost:3000/v1/admin/mailbox/oauth/callback` to the OAuth client's redirect URIs, and set `GOOGLE_OAUTH_REDIRECT_URI` to it.

**Limits while the consent screen is External and in "Testing":**
- Google expires the refresh token after **7 days**. The page then shows "Needs reconnecting", and one click on Reconnect resumes from where reading stopped.
- At most **100** test users.
- An Internal consent screen on Workspace has neither limit. Publishing an External app with the restricted Gmail scopes needs Google's verification.

**Signed test webhook:** while `WEBHOOK_HMAC_SECRET` is set, the signed test webhook keeps working beside push, so the smoke test and `make eval` do not change.

## Releases

`release.yml` (see the comment at its top) deploys a release tag's commit, or the newest commit of `dev` or `main`.

**From `dev`** (or `main`):

1. Push to `dev`. `main.yml` builds and pushes one image per service, tagged with the commit SHA. Wait for that run to finish (Actions > main).
2. **Approve:** Actions > release > Run workflow. Under "Use workflow from" pick `dev`, and set `ref` to `dev`. From a terminal: `gh workflow run release.yml --ref dev -f ref=dev`.
   Until `main` has this version of `release.yml`, "Use workflow from" must be `dev`: `main`'s copy only takes a tag.

**From a tag:**

1. Push the commit (to `main` or `dev`), so `main.yml` builds its images.
2. `git tag vX.Y.Z <commit> && git push origin vX.Y.Z`. The `check` job confirms the images exist.
3. **Approve:** Actions > release > Run workflow, with `ref` set to `vX.Y.Z`.

Either way, the `deploy` job copies the release's deploy files to the VM and runs `deploy.sh <sha> --pull`:
   - pull images;
   - start the stores, then the set-up jobs;
   - migrate (expand-and-contract only);
   - restart the services one at a time, the two API replicas in turn;
   - check `/readyz` and every public host;
   - run the smoke test;
   - **roll back automatically** to the previous release if any step after the migration fails;
   - once the release is live, remove the parked services (Mailpit, the fake Orbit server, pgAdmin).

**Manual rollback:** `sudo -u deploy /opt/lanyard/current/deploy/scripts/deploy.sh --rollback`.

### Release key

This is a separate ed25519 key. Its private half is the `DEPLOY_SSH_KEY` secret of the `Lanyard - Production` environment, alongside `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` (`ssh-keyscan -t ed25519 <vm>`). Its public half is the only line in `/home/deploy/.ssh/authorized_keys`:

```
restrict,command="/usr/local/sbin/lanyard-ssh-gate" ssh-ed25519 AAAA... lanyard-release
```

The gate allows an rsync upload into `/opt/lanyard/releases/<sha>/` and `deploy <sha>`, nothing else. Refusals go to the journal: `journalctl -t lanyard-ssh-gate`. To rotate the key, generate a new pair, replace that line, and run `gh secret set DEPLOY_SSH_KEY --env "Lanyard - Production" < key`.

## Resource limits

The VM is shared with another application (2026-12-11, SPEC-25 decisions log), so Lanyard keeps to a fixed footprint. `prod.yml` sets:

- **A CPU and memory limit on every long-running service**, at about twice the memory each one peaked at over its first 12 days. A service that reaches its memory limit is restarted by Docker (`restart: unless-stopped`); `docker inspect -f '{{.State.OOMKilled}}' <container>` tells you if that happened. Raise its limit in `prod.yml` and release. Current use: `docker stats --no-stream`.
- **Health checks every 30 s** (every 5 s while a service starts).
- **Parked services:** Mailpit and the fake Orbit server never run in production, and pgAdmin runs on demand.

### pgAdmin

```sh
sudo -u deploy $C up -d pgadmin     # then https://db.<domain>
sudo -u deploy $C stop pgadmin      # when done; a deploy also removes it
```

### ClickHouse system logs

Langfuse's ClickHouse no longer writes the system log tables Langfuse never reads (`deploy/clickhouse/system-logs.xml`). On an instance that already has them, drop them once after the first release that carries the file. They do not come back:

```sh
for t in trace_log text_log opentelemetry_span_log asynchronous_metric_log metric_log latency_log; do
  sudo -u deploy $C exec -T langfuse-clickhouse clickhouse-client -q "DROP TABLE IF EXISTS system.$t SYNC"
done
```

Older numbered copies (`system.trace_log_0` and so on) can exist after an upgrade. List what is left with `SHOW TABLES FROM system LIKE '%_log%'`.

## Network rules

| Network | Members | Rule |
| --- | --- | --- |
| `edge` | Caddy, the API replicas, web, the MCP server | Only Caddy publishes ports (80, 443) |
| `admin` (internal) | Caddy and the UIs it fronts: Langfuse, Grafana, pgAdmin, RabbitMQ, Qdrant, SeaweedFS | Caddy never joins `core` |
| `core` (internal) | Workers and every store | No route out |
| `scan` (internal) | Scan worker, ClamAV, RabbitMQ, SeaweedFS, collector | No route out |
| `egress` (internal) | Workflow, ingestion and action workers, freshclam, the proxy | Out only through `egress-proxy` |
| `internet` | The proxy only | |

The egress proxy (`deploy/egress/squid.conf`) allows OpenAI, Anthropic, the Google APIs, Slack's webhooks and ClamAV's mirror, all over TLS, and refuses everything else with 403. See what it decided with `$C logs egress-proxy`.

## Backups

`deploy/scripts/backup.sh` runs nightly at 02:30 UTC. Every file is encrypted with age to `BACKUP_AGE_RECIPIENT`. It produces:

- a `pg_dump` of Lanyard;
- a `pg_basebackup` plus the archived WAL, for point-in-time recovery;
- a dump of Langfuse;
- the SeaweedFS buckets;
- `SHA256SUMS`.

It keeps `BACKUP_KEEP_DAYS` of backups and copies each one off the VM when `BACKUP_REMOTE` is set. To install the timers:

```sh
sudo cp /opt/lanyard/current/deploy/systemd/lanyard-* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lanyard-backup.timer lanyard-restore-test.timer
sudo systemctl start lanyard-backup.service && journalctl -u lanyard-backup -n 30
```

## Restore

- **Test (changes nothing):** `sudo -u deploy /opt/lanyard/current/deploy/scripts/restore.sh test /opt/lanyard/backups/<time>`. It restores into a scratch database and compares row counts with live. It also runs monthly via `lanyard-restore-test.timer`.
- **Replace live Lanyard:** `restore.sh lanyard <dir>`. It stops the app services, restores the dump and starts them again, and asks for confirmation first.
- **Point in time:**
  1. Stop the stack with `$C stop`.
  2. Move the `lanyard_postgres-data` volume aside.
  3. Decrypt and untar `lanyard-base.tar.gz.age` into a new volume at `/var/lib/postgresql/18/docker`.
  4. Untar `wal.tar.gz.age` to `/var/lib/postgresql/wal-archive`.
  5. Add `restore_command = 'cp /var/lib/postgresql/wal-archive/%f %p'` and `recovery_target_time = '...'` to `postgresql.auto.conf`.
  6. Create `recovery.signal`.
  7. Start Postgres alone, check the data, then start the rest.
- **Langfuse:** `pg_restore` the Langfuse dump the same way, into `langfuse-postgres`.
- **Buckets:** untar the buckets archive into the `lanyard_seaweedfs-data` volume while SeaweedFS is stopped.

## Start clean

Removes the demo data from a running instance (SPEC-31, ADR-0049): the demo clients (`lumio`, `northbank`, `orbit`, `test_client`) and the unassigned cases, with all their cases, documents, approvals, actions, timers, activity, candidates, placements, contacts, settings, templates, rule sets, tool switches and MCP grants; every user except the admin and the compliance lead; the demo's audit rows; the `orbit-tickets` MCP connection; and, after the database commit, the removed policies' Qdrant points (by payload filter, never by dropping a collection) and the stored files under the removed uploads. Shared policies stay unless you add `--shared-demo`. It cannot be undone, so take a backup first.

1. **Back up.** `sudo systemctl start lanyard-backup.service && journalctl -u lanyard-backup -n 30`.
2. **Confirm the restore point.** `sudo -u deploy /opt/lanyard/current/deploy/scripts/restore.sh test /opt/lanyard/backups/<time>`, and check that the row counts match.
3. **The two users.** Set `PROD_ADMIN_EMAIL`, `_NAME`, `_PASSWORD` and `PROD_LEAD_EMAIL`, `_NAME`, `_PASSWORD` in `deploy/env/production.sops.env` (see "Configuration"), then create them. The purge refuses to run until both exist.
   ```sh
   sudo -u deploy $C run --rm seed --profile bootstrap
   ```
4. **Dry run.** It prints the rows per table, the policy versions and the storage prefixes it would remove, and changes nothing.
   ```sh
   sudo -u deploy $C run --rm purge-demo
   ```
5. **Apply.** Add `--shared-demo` only if the shared country and agency policies should go too.
   ```sh
   sudo -u deploy $C run --rm purge-demo --apply
   ```
   If storage fails after the database commit, it exits 3 and prints the Qdrant document IDs and object prefixes left to delete.
6. **Check.** Log in as both users. Clients, People and the Inbox are empty. Add a client and a person, and send one email to see a case run.
7. **Restart the workers**, so no process holds a removed client in memory:
   ```sh
   sudo -u deploy $C restart workflow-intake workflow-urgent workflow-normal workflow-bulk \
     workflow-decisions workflow-knowledge scheduler ingestion-worker action-runner mcp-server api api-2
   ```
8. Update `credentials/production-logins.md` on your laptop to the two logins. Tokens for Lanyard's own MCP server are issued in the app (Admin → MCP → Outside assistants, SPEC-32); `MCP_SERVER_TOKENS` is no longer read and can be deleted from the settings file.

## Clear the case data

Removes every case and the people data behind it, and keeps the users and the setup (`lanyard_db.purge_cases`). It deletes all cases with everything under them (documents, extractions, agent runs and their trails, decisions, reviews, approvals, actions, timers, sign-off tokens, right-to-work checks, corrections), every placement, candidate and batch, every case upload and inbound email with their stored files, the Live board cards, the case-related outbox events and checkpoints, and the audit rows about cases. It keeps users, sessions and assignments, clients with their settings, contacts, templates, rule sets and tool switches, the shared rules, every policy (upload, file, Qdrant points), MCP and mailbox connections, knowledge test conversations, prompt releases and the case counter (case IDs are never reused). It cannot be undone, so take a backup first. The release that runs it must include `purge_cases` (deploy it first).

1. **Back up.** `sudo systemctl start lanyard-backup.service && journalctl -u lanyard-backup -n 30`.
2. **Confirm the restore point.** `sudo -u deploy /opt/lanyard/current/deploy/scripts/restore.sh test /opt/lanyard/backups/<time>`, and check that the row counts match.
3. **Dry run.** It prints the users it keeps, the rows per table and the storage prefixes, and changes nothing.
   ```sh
   sudo -u deploy $C run --rm purge-cases
   ```
4. **Apply.**
   ```sh
   sudo -u deploy $C run --rm purge-cases --apply
   ```
   If storage fails after the database commit, it exits 3 and prints the object prefixes left to delete.
5. **Restart the workers**, so no process holds a removed case in memory (the same command as in "Start clean", step 7).
6. **Check.** The Inbox, People, Approvals and Live are empty; Clients, Rules, Knowledge and Users are unchanged. Send one email to see a case run.

## Troubleshooting

- `sudo -u deploy $C ps`: every service should be `healthy`. `$C logs <service>` shows why one is not.
- The deploy logs are in `/opt/lanyard/state/`, and the history is `state/history`.
- A worker can't reach a provider: check `$C logs egress-proxy` for `TCP_DENIED`, and add the host to `squid.conf` in a reviewed change.
- TLS: Caddy gets certificates on its first request to each host. Its logs show ACME errors, usually a DNS record missing for that host.

## Open MCP (SPEC-32)

Before the first release with SPEC-32 reaches the VM:

1. Add the key that seals MCP secrets: `openssl rand -base64 32`, then `sops deploy/env/production.sops.env` and add `LANYARD_SECRET_MCP_TOKEN_KEY=<the value>`. The example key in `.env.example` is refused in production; without a key, connections with a token, key, headers or OAuth cannot be saved (connections with no sign-in still work).
2. Deploy as usual: `deploy.sh` runs migration 0023 (MCP tools, client tokens, one switch table; a client's old ticket hand-off becomes a mapped action) before restarting. Run `rabbitmq-init` once for the new queues (`mcp.review.requested`, `rpc.mcp.oauth`) and the workflow user's permission. Every image changes (contracts).
3. `MCP_HTTPS_PROXY` (Squid's port 3129), `MCP_OAUTH_REDIRECT_URI` and `MCP_SERVER_PUBLIC_URL` come from `prod.yml` and `LANYARD_DOMAIN`; nothing else to set. Check with the production `config` render (deploy/README, "Configuration") that the API and the workflow services carry them.
4. Optionally run `deploy/egress/smoke-mcp-port.sh` on the VM: the MCP port must open `example.org:443` and refuse `10.0.0.1:443`.
5. Every MCP tool approved before 0023 comes back as *Needs review*: open Admin → MCP, discover, approve.

