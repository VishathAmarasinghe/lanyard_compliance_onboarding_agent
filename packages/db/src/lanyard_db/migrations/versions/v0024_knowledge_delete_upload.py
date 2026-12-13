"""Deleting a policy version also deletes the policy upload it came from (SPEC-20 decisions log,
2026-12-13).

Migration 0015's `app.delete_knowledge_document` deleted the registry row and queued the original
file for the retention sweep, but left the upload record (`uploads`, `upload_files`). The knowledge
screen lists policy files with no registry row as still in progress, so a deleted version came
back as "Ingesting" (or "Scanning", when its verdict had been rolled back), could not be deleted
from the screen, and stayed for 30 days. It happened twice in the 2026-12-13 production dry run.

The function now also deletes the version's `upload_files` row once no other version uses that
file (only for a policy upload), and the `uploads` row once it has no files left. The
`knowledge.deleted` audit entry stays the record of what went. The quarantine copy is not touched:
no knowledge identity may delete in the quarantine bucket.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-13
"""

from __future__ import annotations

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | None = None
depends_on: str | None = None

OWNER = "lanyard_knowledge_admin"

_FUNCTION = """
        CREATE OR REPLACE FUNCTION app.delete_knowledge_document(p_id uuid, p_actor text)
        RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, app, pg_temp
        AS $fn$
        DECLARE
            tenant text := app.tenant_id();
            doc record;
            runs integer;
            upload uuid;
        BEGIN
            IF tenant IS NULL THEN
                RAISE EXCEPTION 'no tenant in this transaction' USING ERRCODE = '42501';
            END IF;
            IF p_actor IS NULL OR p_actor = '' THEN
                RAISE EXCEPTION 'a delete names who asked for it' USING ERRCODE = '22004';
            END IF;
            SELECT scope, title, version, status, active, clean_key, file_id INTO doc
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
            -- The policy upload the version came from goes too, once no version uses its file:
            -- left behind, the knowledge screen listed it again as a file still being indexed.
            IF doc.file_id IS NOT NULL AND NOT EXISTS (
                SELECT FROM knowledge_documents WHERE tenant_id = tenant AND file_id = doc.file_id
            ) THEN
                DELETE FROM upload_files f
                 USING uploads u
                 WHERE f.tenant_id = tenant AND f.id = doc.file_id
                   AND u.id = f.upload_id AND u.purpose = 'policy'
                RETURNING f.upload_id INTO upload;
                IF upload IS NOT NULL AND NOT EXISTS (
                    SELECT FROM upload_files WHERE tenant_id = tenant AND upload_id = upload
                ) THEN
                    DELETE FROM uploads WHERE tenant_id = tenant AND id = upload;
                END IF;
            END IF;
            INSERT INTO audit_log (tenant_id, actor, action, target, details)
            VALUES (tenant, p_actor, 'knowledge.deleted', 'knowledge:' || p_id,
                    jsonb_build_object('scope', doc.scope, 'title', doc.title,
                                       'version', doc.version));
        END
        $fn$
"""

_FUNCTION_0015 = """
        CREATE OR REPLACE FUNCTION app.delete_knowledge_document(p_id uuid, p_actor text)
        RETURNS void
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


def upgrade() -> None:
    op.execute(f"GRANT SELECT, DELETE ON uploads, upload_files TO {OWNER}")
    op.execute(_FUNCTION)


def downgrade() -> None:
    op.execute(_FUNCTION_0015)
    op.execute(f"REVOKE SELECT, DELETE ON uploads, upload_files FROM {OWNER}")
