"""Remove the demo data from a database (SPEC-31 build 6, ADR-0049).

    python -m lanyard_db.purge_demo [--apply] [--shared-demo] [--keep EMAIL,EMAIL]

A **dry run by default**: it prints how many rows it would delete per table, the Qdrant points per
collection and the stored objects per bucket, and changes nothing. `--apply` deletes, in
foreign-key order inside one database transaction:

- the demo clients (`lumio`, `northbank`, `orbit`, `test_client`), and the unassigned cases (no
  client), with every row that hangs off them: cases and everything under a case, batches,
  placements, candidates left with nothing, contacts, settings versions, templates, client rule
  sets, tool switches, MCP grants, knowledge chats, activity cards, and the uploads and inbound
  emails nothing else uses;
- every user except the two kept ones (`PROD_ADMIN_EMAIL` and `PROD_LEAD_EMAIL` by default, or
  `--keep`), with their sessions and assignments;
- the audit rows about the removed clients, cases, users and policies, and those the removed users
  wrote;
- the `orbit-tickets` MCP connection;
- the client policies, and with `--shared-demo` the shared ones too.

After the commit it deletes the removed policies' points from Qdrant **by payload filter** (it
never drops a collection), the removed clients' entries in the client-name entity index, and the
stored files under each removed upload's prefix, in the quarantine and clean buckets. A storage
failure after the commit is reported with the IDs and prefixes left to delete by hand.

The owner runs this against production; an agent never does (SPEC-31 agent notes).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, create_engine, text

from lanyard_db.seed.demo import TENANT_ID
from lanyard_db.settings import DatabaseSettings, SettingsMissingError

DEMO_CLIENTS = ("lumio", "northbank", "orbit", "test_client")
DEMO_MCP_CONNECTIONS = ("orbit-tickets",)
APPEND_ONLY = ("case_events", "audit_log")
CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


class PurgeError(RuntimeError):
    """The purge cannot run safely; nothing was changed."""


@dataclass
class PurgePlan:
    """What the purge removes. Row counts per table, then the storage it clears after the commit."""

    rows: dict[str, int] = field(default_factory=dict)
    document_ids: list[str] = field(default_factory=list)
    upload_prefixes: list[str] = field(default_factory=list)
    clean_keys: list[str] = field(default_factory=list)
    client_scopes: list[str] = field(default_factory=list)
    kept_users: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"keep users: {', '.join(self.kept_users)}"]
        out += [f"{table}: {count}" for table, count in self.rows.items() if count]
        out.append(f"policy versions (Qdrant points by document_id): {len(self.document_ids)}")
        out.append(f"upload prefixes (quarantine and clean buckets): {len(self.upload_prefixes)}")
        out.append(f"policy files outside an upload prefix: {len(self.clean_keys)}")
        return out


# The working sets, as temporary tables so every statement below reads the same IDs.
_COLLECT = [
    # Clients to remove: the demo ones that exist.
    """CREATE TEMP TABLE purge_clients ON COMMIT DROP AS
       SELECT id FROM clients WHERE tenant_id = :t AND id = ANY(:clients)""",
    # Users to remove: everyone but the kept ones.
    """CREATE TEMP TABLE purge_users ON COMMIT DROP AS
       SELECT id, email FROM users
        WHERE tenant_id = :t AND NOT (lower(email) = ANY(:keep))""",
    # Cases of the removed clients, and the demo's unassigned cases (no client yet).
    """CREATE TEMP TABLE purge_cases ON COMMIT DROP AS
       SELECT id FROM cases
        WHERE tenant_id = :t
          AND (client_id IN (SELECT id FROM purge_clients) OR client_id IS NULL)""",
    """CREATE TEMP TABLE purge_placements ON COMMIT DROP AS
       SELECT id, candidate_id FROM placements
        WHERE tenant_id = :t AND client_id IN (SELECT id FROM purge_clients)""",
    """CREATE TEMP TABLE purge_batches ON COMMIT DROP AS
       SELECT id, upload_id, file_id FROM batches
        WHERE tenant_id = :t AND client_id IN (SELECT id FROM purge_clients)""",
    # Policy versions: the removed clients', and the shared ones with --shared-demo.
    """CREATE TEMP TABLE purge_documents ON COMMIT DROP AS
       SELECT id, upload_id, clean_key FROM knowledge_documents
        WHERE tenant_id = :t
          AND (scope IN (SELECT id FROM purge_clients) OR (:shared AND scope = 'shared'))""",
    # Uploads nothing kept uses: those of a removed case, placement, batch, client roster or
    # policy, and every case upload not tied to a surviving case, placement or batch (triage
    # leftovers from the demo).
    """CREATE TEMP TABLE purge_uploads ON COMMIT DROP AS
       SELECT u.id FROM uploads u
        WHERE u.tenant_id = :t AND (
              u.case_id IN (SELECT id FROM purge_cases)
           OR u.placement_id IN (SELECT id FROM purge_placements)
           OR u.roster_client_id IN (SELECT id FROM purge_clients)
           OR u.id IN (SELECT upload_id FROM purge_batches)
           OR u.id IN (SELECT upload_id FROM purge_documents WHERE upload_id IS NOT NULL)
           OR (u.purpose = 'policy' AND (u.knowledge_scope IN (SELECT id FROM purge_clients)
                                         OR (:shared AND u.knowledge_scope = 'shared')))
           OR (u.purpose <> 'policy'
               AND (u.case_id IS NULL OR u.case_id IN (SELECT id FROM purge_cases))
               AND (u.placement_id IS NULL
                    OR u.placement_id IN (SELECT id FROM purge_placements))
               AND NOT EXISTS (SELECT 1 FROM batches b
                                WHERE b.upload_id = u.id
                                  AND b.client_id NOT IN (SELECT id FROM purge_clients))
               AND NOT EXISTS (SELECT 1 FROM documents d JOIN upload_files f ON f.id = d.file_id
                                WHERE f.upload_id = u.id
                                  AND d.case_id NOT IN (SELECT id FROM purge_cases))))""",
    # Inbound emails no surviving upload refers to.
    """CREATE TEMP TABLE purge_emails ON COMMIT DROP AS
       SELECT e.id FROM inbound_emails e
        WHERE e.tenant_id = :t
          AND NOT EXISTS (SELECT 1 FROM uploads u
                           WHERE u.inbound_email_id = e.id
                             AND u.id NOT IN (SELECT id FROM purge_uploads))""",
    # Candidates left with no surviving placement or case.
    """CREATE TEMP TABLE purge_candidates ON COMMIT DROP AS
       SELECT c.id FROM candidates c
        WHERE c.tenant_id = :t
          AND NOT EXISTS (SELECT 1 FROM placements p
                           WHERE p.candidate_id = c.id
                             AND p.id NOT IN (SELECT id FROM purge_placements))
          AND NOT EXISTS (SELECT 1 FROM cases k
                           WHERE k.candidate_id = c.id
                             AND k.id NOT IN (SELECT id FROM purge_cases))""",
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
        "DELETE FROM outbox WHERE tenant_id = :t AND case_id IN (SELECT id FROM purge_cases)",
    ),
    # Delivered events about a removed upload (scans, files ready) carry file names and keys.
    (
        "outbox (uploads)",
        """DELETE FROM outbox WHERE tenant_id = :t AND case_id IS NULL
              AND coalesce(envelope->'payload'->>'upload_id',
                           envelope->'payload'->'file'->>'upload_id')
                  IN (SELECT id::text FROM purge_uploads)""",
    ),
    ("action_runs", "DELETE FROM action_runs WHERE case_id IN (SELECT id FROM purge_cases)"),
    (
        "audit_samples",
        "DELETE FROM audit_samples WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    (
        "dataset_candidates",
        """DELETE FROM dataset_candidates WHERE case_id IN (SELECT id FROM purge_cases)
           OR reviewer_id IN (SELECT id FROM purge_users)""",
    ),
    (
        "activity",
        """DELETE FROM activity WHERE tenant_id = :t AND (
            client_id IN (SELECT id FROM purge_clients)
         OR case_id IN (SELECT id FROM purge_cases)
         OR upload_id IN (SELECT id FROM purge_uploads)
         OR inbound_email_id IN (SELECT id FROM purge_emails)
         OR (client_id IS NULL AND case_id IS NULL AND upload_id IS NULL))""",
    ),
    # Cases cascade to approvals, decisions, documents, extractions, reviews, events, timers,
    # sign-off tokens, right-to-work checks, agent runs and field corrections.
    ("cases", "DELETE FROM cases WHERE id IN (SELECT id FROM purge_cases)"),
    ("batches", "DELETE FROM batches WHERE id IN (SELECT id FROM purge_batches)"),
    ("placements", "DELETE FROM placements WHERE id IN (SELECT id FROM purge_placements)"),
    ("candidates", "DELETE FROM candidates WHERE id IN (SELECT id FROM purge_candidates)"),
    (
        "knowledge_documents",
        "DELETE FROM knowledge_documents WHERE id IN (SELECT id FROM purge_documents)",
    ),
    (
        "index_versions",
        """DELETE FROM index_versions WHERE tenant_id = :t
          AND scope IN (SELECT id FROM purge_clients)""",
    ),
    ("uploads", "DELETE FROM uploads WHERE id IN (SELECT id FROM purge_uploads)"),
    ("inbound_emails", "DELETE FROM inbound_emails WHERE id IN (SELECT id FROM purge_emails)"),
    (
        "client_contacts",
        "DELETE FROM client_contacts WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    (
        "client_settings_versions",
        "DELETE FROM client_settings_versions WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    (
        "email_templates",
        "DELETE FROM email_templates WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    (
        "tool_enablement",
        "DELETE FROM tool_enablement WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    (
        "mcp_client_tokens",
        "DELETE FROM mcp_client_tokens WHERE client_id IN (SELECT id FROM purge_clients)",
    ),
    ("mcp_connections", "DELETE FROM mcp_connections WHERE tenant_id = :t AND name = ANY(:mcp)"),
    (
        "knowledge_chats",
        """DELETE FROM knowledge_chats WHERE client_id IN (SELECT id FROM purge_clients)
           OR user_id IN (SELECT id FROM purge_users)""",
    ),
    (
        "user_client_assignments",
        """DELETE FROM user_client_assignments WHERE client_id IN (SELECT id FROM purge_clients)
           OR user_id IN (SELECT id FROM purge_users)""",
    ),
    (
        "rule_sets",
        """DELETE FROM rule_sets WHERE tenant_id = :t AND layer = 'client'
          AND scope IN (SELECT id FROM purge_clients)""",
    ),
    (
        "clients",
        "DELETE FROM clients WHERE id IN (SELECT id FROM purge_clients) AND tenant_id = :t",
    ),
    ("sessions", "DELETE FROM sessions WHERE user_id IN (SELECT id FROM purge_users)"),
    ("users", "DELETE FROM users WHERE id IN (SELECT id FROM purge_users)"),
    # The audit rows about what was removed, and those the removed users wrote.
    (
        "audit_log",
        """DELETE FROM audit_log WHERE tenant_id = :t AND (
            actor IN (SELECT id::text FROM purge_users)
         OR actor IN (SELECT email FROM purge_users)
         OR target IN (SELECT 'case:' || id FROM purge_cases)
         OR target IN (SELECT 'client:' || id FROM purge_clients)
         OR target IN (SELECT 'user:' || id::text FROM purge_users)
         OR target IN (SELECT 'knowledge:' || id::text FROM purge_documents)
         OR details->>'client_id' IN (SELECT id FROM purge_clients)
         OR details->>'case_id' IN (SELECT id FROM purge_cases))""",
    ),
]

# What a dry run counts for each delete (the same WHERE, as a SELECT).
_COUNT_ONLY_CASCADES = ("approvals", "decisions", "documents", "case_events", "reviews")


def _count_sql(statement: str) -> str:
    _head, _, rest = statement.partition("DELETE FROM ")
    return "SELECT count(*) FROM " + rest  # noqa: S608 - the module's own constant statements


def _kept_users(env: Mapping[str, str], keep: str | None) -> list[str]:
    if keep:
        emails = [e.strip().lower() for e in keep.split(",") if e.strip()]
    else:
        emails = [
            env.get("PROD_ADMIN_EMAIL", "").strip().lower(),
            env.get("PROD_LEAD_EMAIL", "").strip().lower(),
        ]
    if len([e for e in emails if "@" in e]) != len(emails) or not emails:
        raise PurgeError(
            "say which users to keep: set PROD_ADMIN_EMAIL and PROD_LEAD_EMAIL, or pass --keep"
        )
    return emails


def _collect(db: Connection, params: dict[str, Any]) -> PurgePlan:
    db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT_ID})
    found = (
        db.execute(
            text(
                "SELECT lower(email) AS email FROM users "
                "WHERE tenant_id = :t AND lower(email) = ANY(:keep)"
            ),
            params,
        )
        .scalars()
        .all()
    )
    missing = sorted(set(params["keep"]) - set(found))
    if missing:
        raise PurgeError(
            f"the kept users do not exist yet: {', '.join(missing)}. "
            "Run `seed --profile bootstrap` first, so they can log in after the purge."
        )
    for statement in _COLLECT:
        db.execute(text(statement), params)
    plan = PurgePlan(kept_users=list(params["keep"]))
    for table in _COUNT_ONLY_CASCADES:
        plan.rows[f"{table} (with their cases)"] = db.execute(
            text(f"SELECT count(*) FROM {table} WHERE case_id IN (SELECT id FROM purge_cases)")  # noqa: S608
        ).scalar_one()
    for table, statement in _DELETES:
        plan.rows[table] = (
            plan.rows.get(table, 0) + db.execute(text(_count_sql(statement)), params).scalar_one()
        )
    plan.document_ids = [
        str(r) for r in db.execute(text("SELECT id FROM purge_documents")).scalars()
    ]
    plan.upload_prefixes = [
        f"{TENANT_ID}/{r}/" for r in db.execute(text("SELECT id FROM purge_uploads")).scalars()
    ]
    plan.clean_keys = [
        str(k)
        for k in db.execute(
            text(
                "SELECT clean_key FROM purge_documents WHERE clean_key IS NOT NULL "
                "AND (upload_id IS NULL OR upload_id NOT IN (SELECT id FROM purge_uploads))"
            )
        ).scalars()
    ]
    plan.client_scopes = [
        str(r) for r in db.execute(text("SELECT id FROM purge_clients")).scalars()
    ]
    return plan


def _check_blockers(db: Connection) -> None:
    """Rows of surviving cases that point at a removed user would block the delete; say which."""
    blockers = db.execute(
        text(
            """
            SELECT 'approvals' AS t, count(*) AS n FROM approvals
             WHERE approver_id IN (SELECT id FROM purge_users)
               AND case_id NOT IN (SELECT id FROM purge_cases)
            UNION ALL
            SELECT 'reviews', count(*) FROM reviews
             WHERE reviewer_id IN (SELECT id FROM purge_users)
               AND case_id NOT IN (SELECT id FROM purge_cases)
            UNION ALL
            SELECT 'field_corrections', count(*) FROM field_corrections
             WHERE corrected_by IN (SELECT id FROM purge_users)
               AND case_id NOT IN (SELECT id FROM purge_cases)
            UNION ALL
            SELECT 'rtw_checks', count(*) FROM rtw_checks
             WHERE checked_by IN (SELECT id FROM purge_users)
               AND case_id NOT IN (SELECT id FROM purge_cases)
            """
        )
    ).all()
    found = [f"{row.t}: {row.n}" for row in blockers if row.n]
    if found:
        raise PurgeError(
            "cases of clients that stay were worked by users the purge removes ("
            + ", ".join(found)
            + "); keep those users with --keep, or remove those clients first"
        )


def _apply(db: Connection, params: dict[str, Any]) -> None:
    _check_blockers(db)
    # The mailbox connection stays; whoever connected it may be a removed user.
    db.execute(
        text(
            """
            UPDATE mailbox_connections SET connected_by = (
                SELECT id FROM users WHERE tenant_id = :t AND lower(email) = :admin)
             WHERE tenant_id = :t AND connected_by IN (SELECT id FROM purge_users)
            """
        ),
        {"t": params["t"], "admin": params["keep"][0]},
    )
    # The append-only guards stay on for every other session; inside this transaction only, the
    # purge may delete the removed cases' events and the demo's audit rows (ALTER is
    # transactional, so a failure rolls it back with the deletes).
    for table in APPEND_ONLY:
        db.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {table}_append_only"))
    for _table, statement in _DELETES:
        db.execute(text(statement), params)
    for table in APPEND_ONLY:
        db.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {table}_append_only"))


def _purge_storage(plan: PurgePlan, env: Mapping[str, str]) -> list[str]:
    """Qdrant points by payload filter, and the stored objects. Returns what failed."""
    failures: list[str] = []
    try:
        from qdrant_client import QdrantClient, models

        qdrant = QdrantClient(
            url=env.get("QDRANT_URL", "http://127.0.0.1:6333"),
            api_key=env.get("QDRANT_WRITE_KEY") or None,
            timeout=60,
        )
        names = [c.name for c in qdrant.get_collections().collections]
        policy_filter = (
            models.Filter(
                must=[
                    models.FieldCondition(
                        key="tenant_id", match=models.MatchValue(value=TENANT_ID)
                    ),
                    models.FieldCondition(
                        key="document_id", match=models.MatchAny(any=plan.document_ids)
                    ),
                ]
            )
            if plan.document_ids
            else None
        )
        entity_filter = (
            models.Filter(
                must=[
                    models.FieldCondition(
                        key="entity_id", match=models.MatchAny(any=plan.client_scopes)
                    )
                ]
            )
            if plan.client_scopes
            else None
        )
        for name in names:
            chosen = (
                policy_filter
                if name.startswith("policies__")
                else entity_filter
                if name.startswith("entities__clients")
                else None
            )
            if chosen is None:
                continue
            qdrant.delete(
                collection_name=name,
                points_selector=models.FilterSelector(filter=chosen),
                wait=True,
            )
            print(f"  qdrant {name}: deleted by filter")
    except Exception as error:  # reported with what is left
        failures.append(f"qdrant: {error}")

    try:
        import boto3
        from botocore.config import Config

        s3 = boto3.client(
            "s3",
            endpoint_url=env.get("S3_ENDPOINT", "http://127.0.0.1:8333"),
            region_name=env.get("S3_REGION", "us-east-1"),
            aws_access_key_id=env.get("S3_ADMIN_ACCESS_KEY"),
            aws_secret_access_key=env.get("S3_ADMIN_SECRET_KEY"),
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )
        buckets = (
            env.get("S3_BUCKET_QUARANTINE", "quarantine"),
            env.get("S3_BUCKET_CLEAN", "clean"),
        )
        for bucket in buckets:
            keys: list[str] = []
            for prefix in plan.upload_prefixes:
                pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
                for page in pages:
                    keys.extend(item["Key"] for item in page.get("Contents", []))
            if bucket == buckets[1]:
                keys.extend(plan.clean_keys)
            for start in range(0, len(keys), 1000):
                chunk = keys[start : start + 1000]
                s3.delete_objects(
                    Bucket=bucket, Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True}
                )
            print(f"  storage {bucket}: {len(keys)} objects deleted")
    except Exception as error:  # reported with what is left
        failures.append(f"storage: {error}")
    return failures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_db.purge_demo")
    parser.add_argument("--apply", action="store_true", help="delete (default: a dry run)")
    parser.add_argument(
        "--shared-demo", action="store_true", help="also remove the shared policy versions"
    )
    parser.add_argument(
        "--keep",
        default=None,
        help="comma-separated emails of the users to keep "
        "(default: PROD_ADMIN_EMAIL, PROD_LEAD_EMAIL)",
    )
    args = parser.parse_args(argv)
    env = os.environ
    try:
        keep = _kept_users(env, args.keep)
        settings = DatabaseSettings.from_env()
    except (PurgeError, SettingsMissingError) as error:
        print(f"purge_demo: nothing changed.\n{error}", file=sys.stderr)
        return 1

    params: dict[str, Any] = {
        "t": TENANT_ID,
        "clients": list(DEMO_CLIENTS),
        "keep": keep,
        "shared": args.shared_demo,
        "mcp": list(DEMO_MCP_CONNECTIONS),
    }
    engine = create_engine(settings.url())
    try:
        with engine.begin() as db:
            plan = _collect(db, params)
            mode = "apply" if args.apply else "dry run"
            print(f"purge_demo ({mode}) on database {settings.database}:")
            for line in plan.lines():
                print(f"  {line}")
            if args.apply:
                _apply(db, params)
            else:
                db.rollback()
    except PurgeError as error:
        print(f"purge_demo: nothing changed.\n{error}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    if not args.apply:
        print("dry run: nothing changed. Re-run with --apply to delete.")
        return 0
    print("database: committed. Clearing storage:")
    failures = _purge_storage(plan, env)
    if failures:
        for failure in failures:
            print(f"  failed: {failure}", file=sys.stderr)
        print("The database is clean. Delete what is left by hand:", file=sys.stderr)
        print(f"  Qdrant document_ids: {plan.document_ids}", file=sys.stderr)
        print(f"  object prefixes: {plan.upload_prefixes}", file=sys.stderr)
        print(f"  clean keys: {plan.clean_keys}", file=sys.stderr)
        return 3
    print("done. Restart the workers so no process holds a removed client in memory.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
