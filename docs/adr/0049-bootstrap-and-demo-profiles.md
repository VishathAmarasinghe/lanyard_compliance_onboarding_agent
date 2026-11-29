# ADR-0049 · Production starts from a bootstrap seed; the demo seed and a demo purge are separate

| Status | Date | Deciders | Supersedes |
| --- | --- | --- | --- |
| Accepted | 2026-11-29 | Vishath | The single seed of SPEC-03 as the production data step (SPEC-25, deploy README step 7) |

## Context and problem

The only seed writes the demo: four clients, three candidates, two coordinators, contacts, templates and placements. Production was seeded with it and then ran the demo acts, so it holds demo cases, approvals, actions, activity and audit rows. The owner wants production to start clean, with only the admin and the compliance lead, and to keep the demo on laptops and test stacks (SPEC-31 build 6, R31-3). A new client must work with nothing from the demo, including the agency defaults a client is created from.

## Decision drivers

- Production must never receive demo data again, even by mistake.
- The admin side must work on an empty system: `POST /admin/clients` needs the agency's client defaults, and the API image holds no config files.
- Removing the demo from a live database must be safe to rehearse and impossible to half-finish.
- Shared Qdrant collections must survive; the owner may keep the shared policies.

## Considered options

1. **Two seed profiles** (`--profile bootstrap|demo`) and a **`purge_demo` job** that deletes the demo's rows in one transaction, then its points and files.
2. Restore production from an empty database and re-run migrations.
3. Keep one seed with an environment switch inside it.

## Decision

Option 1.

- **`seed --profile bootstrap`** writes exactly: the tenant, `tenants.client_defaults` (from `config/shared/client-defaults.yaml`, validated as `ClientDefaults`), the shared country and agency rule layers (`config/shared/rules.yaml`), and two users from `PROD_ADMIN_EMAIL`/`_NAME`/`_PASSWORD` and `PROD_LEAD_EMAIL`/`_NAME`/`_PASSWORD`. It is idempotent.
- **`seed --profile demo`** (the default, `make seed`) is the old seed, and now also writes the client defaults. It exits 2 when `LANYARD_ENVIRONMENT=production`.
- **Agency defaults live in the database** (`tenants.client_defaults`), written by the seed, because the API runs from an image without `config/`. Without them `POST /admin/clients` answers 503 and names the bootstrap profile.
- **`python -m lanyard_db.purge_demo`** (`purge-demo` in `prod.yml`'s `jobs` profile) is a dry run by default that prints counts. With `--apply`, inside one transaction, it removes the demo clients (`lumio`, `northbank`, `orbit`, `test_client`) and unassigned cases with everything under them; uploads, inbound emails and candidates nothing kept uses; every user except the kept two (it refuses to run until they exist); the audit rows about removed records or written by removed users; the `orbit-tickets` MCP connection; and the client policies (shared ones only with `--shared-demo`). The append-only triggers on `case_events` and `audit_log` are disabled with `ALTER TABLE … DISABLE TRIGGER` inside that transaction only, so a failure rolls them back too. After the commit it deletes the removed policies' Qdrant points by payload filter (`tenant_id` and `document_id`; client entities by `entity_id`) and never drops a collection, and it deletes the stored objects under each removed upload's prefix in the quarantine and clean buckets. A storage failure exits 3 and prints what is left.
- **Production compose:** `fake-orbit-mcp` is parked in a profile that is never enabled (an overlay cannot delete a service `app.yml` defines), and leaves `NO_PROXY` and `APP_SERVICES`. `ingest-demo` leaves the production pull list. The runbook's data step is `run --rm seed --profile bootstrap`, and *Start clean* in `deploy/README.md` lists the backup, restore check, dry run, apply, checks and worker restart.
- **The agency name stays "TalentBridge"** (tenant ID `talentbridge`, case prefix `TB`), because `LANYARD_TENANTS`, case references and storage prefixes already use it; renaming the tenant is its own change.

## Consequences

- Good: production can never be seeded with the demo; an empty system is fully usable from the app.
- Good: the purge can be rehearsed against a restored copy (it was, on a copy of the local database after the demo acts: no client, case, candidate, placement, upload or inbound email left; two users; triggers back on).
- Bad: the purge knows the demo's client IDs; a real client given one of those IDs before the purge would be removed. The dry run lists what it would delete, and the runbook requires reading it.
- Bad: case numbering continues after the purge (no reuse of case references in traces and storage).

## Links

SPEC-31 build 6, SPEC-03, SPEC-25, `packages/db/src/lanyard_db/seed/`, `packages/db/src/lanyard_db/purge_demo.py`, `deploy/README.md` "Start clean".
