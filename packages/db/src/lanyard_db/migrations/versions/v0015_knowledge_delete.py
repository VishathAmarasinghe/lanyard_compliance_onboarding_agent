"""Deleting a policy version from the knowledge screen (SPEC-20 decisions log, 2026-11-29).

Only a version that no case decision relied on may be deleted: each agent run records the policy
versions it used (`agent_runs.versions -> policy_versions`, title to version), and any decision
must stay replayable (architecture section 14). A used version is switched off instead. A version
must also be switched off first (so no new run can use it while it is deleted) and not still
being scanned or ingested.

`app.delete_knowledge_document(id, actor)` enforces this, and writes the `knowledge.deleted` audit
entry in the same transaction, so a delete is never left unaudited (even when the API stopped
waiting for the worker's answer). It is a SECURITY DEFINER function owned by
`lanyard_knowledge_admin` (no login), called by the ingestion worker, which also removes the
version's chunks from Qdrant in the same transaction (it alone holds the Qdrant write key). The
function deletes the registry row and queues the original file's clean key in
`knowledge_file_purges`; the retention sweep (`lanyard_workflow`), the only identity that may
delete in the clean bucket, deletes the file and the queue row. Case events and agent runs are
untouched.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import tenant_id, uuid_pk

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | None = None
depends_on: str | None = None

INGESTION = "lanyard_ingestion"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
OWNER = "lanyard_knowledge_admin"


def upgrade() -> None:
    op.create_table(
        "knowledge_file_purges",
        uuid_pk(),
        tenant_id(),
        sa.Column("clean_key", sa.Text, nullable=False),
        sa.Column(
            "requested_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "char_length(clean_key) BETWEEN 1 AND 1024", name="ck_knowledge_file_purges_key"
        ),
        comment="Original files of deleted policy versions, deleted by the next retention run.",
    )
    op.execute("ALTER TABLE knowledge_file_purges ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE knowledge_file_purges FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON knowledge_file_purges "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT ON knowledge_file_purges TO {READER}")
    op.execute(f"GRANT SELECT, DELETE ON knowledge_file_purges TO {WORKFLOW}")

    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_knowledge_admin')"
        " THEN CREATE ROLE lanyard_knowledge_admin NOLOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {OWNER}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {OWNER}")
    op.execute(f"GRANT SELECT, DELETE ON knowledge_documents TO {OWNER}")
    # Only so the function can lock the row it checks (SELECT ... FOR UPDATE needs an UPDATE
    # privilege); it never updates anything.
    op.execute(f"GRANT UPDATE (updated_at) ON knowledge_documents TO {OWNER}")
    op.execute(f"GRANT SELECT ON agent_runs TO {OWNER}")
    op.execute(f"GRANT INSERT ON knowledge_file_purges TO {OWNER}")
    op.execute(f"GRANT INSERT ON audit_log TO {OWNER}")
    op.execute(
        """
        CREATE FUNCTION app.delete_knowledge_document(p_id uuid, p_actor text) RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, app, pg_temp
        AS $fn$
        DECLARE
            tenant text := app.tenant_id();
            doc record;
            runs integer;
        BEGIN
            IF tenant IS NULL THEN
                RAISE EXCEPTION 'no tenant in this transaction' USING ERRCODE = '42501';
            END IF;
            IF p_actor IS NULL OR p_actor = '' THEN
                RAISE EXCEPTION 'a delete names who asked for it' USING ERRCODE = '22004';
            END IF;
            SELECT scope, title, version, status, active, clean_key INTO doc
              FROM knowledge_documents
             WHERE tenant_id = tenant AND id = p_id
               FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'no such policy version' USING ERRCODE = 'P0002';
            END IF;
            IF doc.status IN ('scanning', 'ingesting') THEN
                RAISE EXCEPTION 'this version is still being processed; try again when it is ready'
                    USING ERRCODE = '55006';
            END IF;
            IF doc.active THEN
                RAISE EXCEPTION 'this version is switched on; switch it off before deleting it'
                    USING ERRCODE = '55006';
            END IF;
            SELECT count(*) INTO runs
              FROM agent_runs
             WHERE tenant_id = tenant
               AND versions -> 'policy_versions' ->> doc.title = doc.version;
            IF runs > 0 THEN
                RAISE EXCEPTION 'case decisions relied on this version (% agent runs)', runs
                    USING ERRCODE = '23503';
            END IF;
            IF doc.clean_key IS NOT NULL AND NOT EXISTS (
                SELECT FROM knowledge_documents
                 WHERE tenant_id = tenant AND clean_key = doc.clean_key AND id <> p_id
            ) THEN
                INSERT INTO knowledge_file_purges (tenant_id, clean_key)
                VALUES (tenant, doc.clean_key);
            END IF;
            DELETE FROM knowledge_documents WHERE tenant_id = tenant AND id = p_id;
            INSERT INTO audit_log (tenant_id, actor, action, target, details)
            VALUES (tenant, p_actor, 'knowledge.deleted', 'knowledge:' || p_id,
                    jsonb_build_object('scope', doc.scope, 'title', doc.title,
                                       'version', doc.version));
        END
        $fn$
        """
    )
    function = "app.delete_knowledge_document(uuid, text)"
    op.execute(f"ALTER FUNCTION {function} OWNER TO {OWNER}")
    op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO {INGESTION}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app.delete_knowledge_document(uuid, text)")
    op.drop_table("knowledge_file_purges")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_knowledge_admin') "
        "THEN REVOKE ALL ON ALL TABLES IN SCHEMA public FROM lanyard_knowledge_admin; "
        "REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM lanyard_knowledge_admin; "
        "REVOKE ALL ON SCHEMA public, app FROM lanyard_knowledge_admin; "
        "DROP ROLE lanyard_knowledge_admin; END IF; END $$"
    )
