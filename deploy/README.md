# Deploying Lanyard

The runbook for the hosted instance (SPEC-25; architecture sections 20, 21 and 25). One VM runs everything on Docker Compose. Caddy is the only process the internet reaches.

| Host | Serves | Login |
| --- | --- | --- |
| `https://<domain>` | The web app (`/v1/*` goes straight to the API) | Staff users from the seed (`DEMO_*_PASSWORD`) |
| `https://api.<domain>` | The API for machines (email webhook, Gmail push), and `/mcp`, the read-only MCP server | HMAC, OIDC or bearer tokens |
| `https://files.<domain>` | Signed, short-lived document links (GET only) | The signature |
| `https://langfuse.<domain>` | Langfuse: traces, evaluations, prompts | `LANGFUSE_INIT_USER_EMAIL` / `_PASSWORD` |
| `https://grafana.<domain>` | Grafana: system dashboard and alerts | `admin` / `GRAFANA_ADMIN_PASSWORD` |
| `https://db.<domain>` | pgAdmin (read-only connections pre-registered) | Gate, then `PGADMIN_DEFAULT_EMAIL` / `_PASSWORD` |
| `https://rabbitmq.<domain>` | RabbitMQ console | Gate, then `RABBITMQ_ADMIN_USER` / `_PASSWORD` |
| `https://qdrant.<domain>` | Qdrant dashboard | Gate, then `QDRANT_READ_KEY` (or the write key) |
| `https://mail.<domain>` | Mailpit: every email Lanyard sends while Gmail is not connected | Gate |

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
sudo -u deploy $C run --rm seed
```

## A fresh VM, start to finish

1. **DNS.** Add A records to the VM for `<domain>` and for `api`, `files`, `langfuse`, `grafana`, `db`, `rabbitmq`, `qdrant` and `mail` under it. Add no AAAA unless the VM's IPv6 works end to end.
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
7. **Data.**
   ```sh
   sudo -u deploy $C run --rm seed
   sudo -u deploy $C run --rm ingest-demo
   ```
8. **Smoke test.** `sudo -u deploy /opt/lanyard/current/deploy/scripts/smoke.sh <id>`, then open every host in the table above.
9. **Backups.** See "Backups" below.
10. **Releases from GitHub.** See "Release key" below.

## Configuration

The settings are one SOPS-encrypted dotenv file, `deploy/env/production.sops.env`, encrypted to the age key in `.sops.yaml`. Every key of `.env.example` appears in it, and it overrides that file's defaults.

- **Edit:** `SOPS_AGE_KEY_FILE=~/.config/sops/age/lanyard.txt sops edit deploy/env/production.sops.env`, then commit. The next release picks it up. To apply it now, copy the file into the current release and run `$C up -d <service>`.
- **New VM or new domain:** run `python3 deploy/scripts/new-production-env.py --domain <domain> --openai-key-file .env > /tmp/p.env`, then `sops encrypt --filename-override deploy/env/production.sops.env --input-type dotenv --output-type dotenv /tmp/p.env > deploy/env/production.sops.env`, then `rm /tmp/p.env`. Every secret is freshly generated.
- **Never** commit the age private key, a decrypted file, `.env` or `VPS.txt`.

## Releases

`release.yml` (see the comment at its top):

1. Merge to main. `main.yml` builds and pushes one image per service, tagged with the commit SHA.
2. `git tag vX.Y.Z <commit> && git push origin vX.Y.Z`. The `check` job confirms the images exist.
3. **Approve:** Actions > release > Run workflow, with tag `vX.Y.Z`. The `deploy` job copies the release's deploy files to the VM and runs `deploy.sh <sha> --pull`:
   - pull images;
   - start the stores, then the set-up jobs;
   - migrate (expand-and-contract only);
   - restart the services one at a time, the two API replicas in turn;
   - check `/readyz` and every public host;
   - run the smoke test;
   - **roll back automatically** to the previous release if any step after the migration fails.
4. **Manual rollback:** `sudo -u deploy /opt/lanyard/current/deploy/scripts/deploy.sh --rollback`.

### Release key

This is a separate ed25519 key. Its private half is the `DEPLOY_SSH_KEY` secret of the `Lanyard - Production` environment, alongside `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` (`ssh-keyscan -t ed25519 <vm>`). Its public half is the only line in `/home/deploy/.ssh/authorized_keys`:

```
restrict,command="/usr/local/sbin/lanyard-ssh-gate" ssh-ed25519 AAAA... lanyard-release
```

The gate allows an rsync upload into `/opt/lanyard/releases/<sha>/` and `deploy <sha>`, nothing else. Refusals go to the journal: `journalctl -t lanyard-ssh-gate`. To rotate the key, generate a new pair, replace that line, and run `gh secret set DEPLOY_SSH_KEY --env "Lanyard - Production" < key`.

## Network rules

| Network | Members | Rule |
| --- | --- | --- |
| `edge` | Caddy, the API replicas, web, the MCP server | Only Caddy publishes ports (80, 443) |
| `admin` (internal) | Caddy and the UIs it fronts: Langfuse, Grafana, pgAdmin, RabbitMQ, Qdrant, Mailpit, SeaweedFS | Caddy never joins `core` |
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

## Troubleshooting

- `sudo -u deploy $C ps`: every service should be `healthy`. `$C logs <service>` shows why one is not.
- The deploy logs are in `/opt/lanyard/state/`, and the history is `state/history`.
- A worker can't reach a provider: check `$C logs egress-proxy` for `TCP_DENIED`, and add the host to `squid.conf` in a reviewed change.
- TLS: Caddy gets certificates on its first request to each host. Its logs show ACME errors, usually a DNS record missing for that host.
