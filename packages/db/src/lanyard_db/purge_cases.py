"""Remove every case and the people data behind it, keeping the setup (owner request 2026-11-29).

    python -m lanyard_db.purge_cases [--apply]

A **dry run by default**: it prints how many rows it would delete per table and the stored-file
prefixes it would clear, and changes nothing. `--apply` deletes, in foreign-key order inside one
database transaction:

- every case, with everything under it (events, documents, extractions, agent runs and their
  trails, decisions, reviews, approvals, actions, timers, sign-off tokens, right-to-work checks,
  corrections, audit samples, evaluation candidates);
- every placement, candidate and batch (People CSV imports and rosters);
- every case upload (not policy uploads) and every inbound email, with their files;
- every Live board card, the case-related outbox events and the case graph's checkpoints;
- the audit rows about cases (they carry personal data).

It keeps the users and their sessions and client assignments, the clients with their settings,
contacts, templates, rule sets and tool switches, the shared rules, every policy (its upload,
file and Qdrant points), the MCP connections, the mailbox connection, the knowledge test
conversations, the prompt releases and the case counter (so a case ID is never reused).

After the commit it deletes the stored files under each removed upload's prefix in the
quarantine and clean buckets. A storage failure after the commit is reported with the prefixes
left to delete by hand (exit 3).

The owner runs this against production after a backup (deploy/README.md, "Clear the case data");
an agent never does.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection, create_engine, text

from lanyard_db.purge_demo import APPEND_ONLY, PurgeError, PurgePlan, _purge_storage
from lanyard_db.seed.demo import TENANT_ID
from lanyard_db.settings import DatabaseSettings, SettingsMissingError

# Outbox events that are not case work: policy ingestion and the knowledge test agent.
KEPT_OUTBOX_EVENTS = ("ingest.requested", "knowledge.chat.requested")

_COLLECT = [
    "CREATE TEMP TABLE purge_cases ON COMMIT DROP AS SELECT id FROM cases WHERE tenant_id = :t",
    """CREATE TEMP TABLE purge_uploads ON COMMIT DROP AS
       SELECT id FROM uploads WHERE tenant_id = :t AND purpose <> 'policy'""",
    # Inbound emails no kept (policy) upload refers to: in practice, all of them.
    """CREATE TEMP TABLE purge_emails ON COMMIT DROP AS
       SELECT e.id FROM inbound_emails e
        WHERE e.tenant_id = :t
          AND NOT EXISTS (SELECT 1 FROM uploads u
                           WHERE u.inbound_email_id = e.id
                             AND u.id NOT IN (SELECT id FROM purge_uploads))""",
]

# Deletes in foreign-key order. Each is (table, statement); the count is the rows it removes.
_DELETES: list[tuple[str, str]] = [
    (
        "checkpoint_writes",
        "DELETE FROM checkpoint_writes WHERE thread_id IN (SELECT id FROM purge_cases)",
    ),
    (
        "checkpoint_blobs",
        "DELETE FROM checkpoint_blobs WHERE thread_id IN (SELECT id FROM purge_cases)",
    ),
    ("checkpoints", "DELETE FROM checkpoints WHERE thread_id IN (SELECT id FROM purge_cases)"),
    (
        "outbox",
        "DELETE FROM outbox WHERE tenant_id = :t AND NOT (event_type = ANY(:kept_events))",
    ),
    ("activity", "DELETE FROM activity WHERE tenant_id = :t"),
    # Cases cascade to events, documents, extractions, agent runs and trails, decisions,
    # reviews, approvals, action runs, timers, sign-off tokens, right-to-work checks,
    # corrections, audit samples and evaluation candidates.
    ("cases", "DELETE FROM cases WHERE id IN (SELECT id FROM purge_cases)"),
    ("batches", "DELETE FROM batches WHERE tenant_id = :t"),
    ("placements", "DELETE FROM placements WHERE tenant_id = :t"),
    ("candidates", "DELETE FROM candidates WHERE tenant_id = :t"),
    ("uploads", "DELETE FROM uploads WHERE id IN (SELECT id FROM purge_uploads)"),
    ("inbound_emails", "DELETE FROM inbound_emails WHERE id IN (SELECT id FROM purge_emails)"),
    (
        "audit_log",
        """DELETE FROM audit_log WHERE tenant_id = :t AND (
            target IN (SELECT 'case:' || id FROM purge_cases)
         OR target LIKE 'case:%'
         OR target LIKE 'candidate:%'
         OR target LIKE 'person:%'
         OR target LIKE 'placement:%'
         OR target LIKE 'upload:%'
         OR details ? 'case_id')""",
    ),
]

# Counted in a dry run, removed with their cases by ON DELETE CASCADE.
_CASCADES = (
    "case_events",
    "documents",
    "extractions",
    "agent_runs",
    "agent_run_events",
    "decisions",
    "reviews",
    "approvals",
    "action_runs",
    "scheduled_jobs",
    "signoff_tokens",
    "rtw_checks",
    "field_corrections",
    "audit_samples",
    "dataset_candidates",
)


def _count_sql(statement: str) -> str:
    _head, _, rest = statement.partition("DELETE FROM ")
    return "SELECT count(*) FROM " + rest  # noqa: S608 - the module's own constant statements


def _collect(db: Connection, params: dict[str, Any]) -> PurgePlan:
    db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT_ID})
    for statement in _COLLECT:
        db.execute(text(statement), params)
    users = db.execute(
        text("SELECT lower(email) FROM users WHERE tenant_id = :t ORDER BY 1"), params
    ).scalars()
    plan = PurgePlan(kept_users=[str(u) for u in users])
    for table in _CASCADES:
        plan.rows[f"{table} (with their cases)"] = db.execute(
            text(f"SELECT count(*) FROM {table} WHERE case_id IN (SELECT id FROM purge_cases)")  # noqa: S608
        ).scalar_one()
    for table, statement in _DELETES:
        plan.rows[table] = db.execute(text(_count_sql(statement)), params).scalar_one()
    plan.upload_prefixes = [
        f"{TENANT_ID}/{r}/" for r in db.execute(text("SELECT id FROM purge_uploads")).scalars()
    ]
    return plan


def _apply(db: Connection, params: dict[str, Any]) -> None:
    # The append-only guards stay on for every other session; inside this transaction only, the
    # purge may delete the cases' events and audit rows (ALTER is transactional, so a failure
    # rolls it back with the deletes).
    for table in APPEND_ONLY:
        db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {table}_append_only"))
    for _table, statement in _DELETES:
        db.execute(text(statement), params)
    for table in APPEND_ONLY:
        db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {table}_append_only"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_db.purge_cases")
    parser.add_argument("--apply", action="store_true", help="delete (default: a dry run)")
    args = parser.parse_args(argv)
    env = os.environ
    try:
        settings = DatabaseSettings.from_env()
    except SettingsMissingError as error:
        print(f"purge_cases: nothing changed.\n{error}", file=sys.stderr)
        return 1

    params: dict[str, Any] = {"t": TENANT_ID, "kept_events": list(KEPT_OUTBOX_EVENTS)}
    engine = create_engine(settings.url())
    try:
        with engine.begin() as db:
            plan = _collect(db, params)
            mode = "apply" if args.apply else "dry run"
            print(f"purge_cases ({mode}) on database {settings.database}:")
            print(f"  keep users ({len(plan.kept_users)}): {', '.join(plan.kept_users)}")
            for table, count in plan.rows.items():
                if count:
                    print(f"  {table}: {count}")
            print(f"  upload prefixes (quarantine and clean buckets): {len(plan.upload_prefixes)}")
            if args.apply:
                _apply(db, params)
            else:
                db.rollback()
    except PurgeError as error:
        print(f"purge_cases: nothing changed.\n{error}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    if not args.apply:
        print("dry run: nothing changed. Run again with --apply to delete.")
        return 0
    print("database: committed. Clearing stored files...")
    failures = _purge_storage(plan, env)
    if failures:
        print("purge_cases: the database is clean, but some storage was not:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        for prefix in plan.upload_prefixes:
            print(f"  left to delete: {prefix}", file=sys.stderr)
        return 3
    print("done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
