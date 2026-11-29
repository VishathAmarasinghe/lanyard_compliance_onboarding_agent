"""Adding and removing clients from the admin screen.

Adding (`POST /admin/clients`): the API inserts the client and its first settings version, and
copies the starting client's email templates, rule sets and tool switches. It gets INSERT on the
columns it writes in `clients`, and SELECT and INSERT on `email_templates` (to copy them); it
already inserts settings versions,
rule sets, requirements and tool switches for the existing screens.

Removing (`DELETE /admin/clients/{id}`): only a client with no history may go. The API calls
`app.delete_client(id)`, a SECURITY DEFINER function owned by `lanyard_client_admin` (no login),
instead of holding DELETE on ten tables. The function refuses a client with any placement, case,
batch or audit sample (compliance history is never deleted; switch automation off instead), then
deletes the client's configuration: settings versions, email templates, contacts, user
assignments, tool switches, MCP grants, rule sets (their requirements cascade) and policy document
records, and finally the client. It runs under the caller's tenant (row-level security applies:
`app.tenant_id()` comes from the caller's transaction).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-29
"""

from __future__ import annotations

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
OWNER = "lanyard_client_admin"

CONFIG_TABLES = (
    "client_settings_versions",
    "email_templates",
    "client_contacts",
    "user_client_assignments",
    "tool_enablement",
    "mcp_tool_grants",
    "rule_sets",
    "requirements",
    "knowledge_documents",
)
HISTORY_TABLES = ("placements", "cases", "batches", "audit_samples")


def upgrade() -> None:
    # Adding: the columns the API writes on a new client, and the copied templates.
    op.execute(
        f"GRANT INSERT (tenant_id, id, name, country, auto_approval, automation_enabled, "
        f"settings, settings_version) ON clients TO {API}"
    )
    op.execute(f"GRANT SELECT, INSERT ON email_templates TO {API}")

    # Removing: one function, owned by a role that holds exactly what it needs.
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_client_admin') "
        "THEN CREATE ROLE lanyard_client_admin NOLOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {OWNER}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {OWNER}")
    op.execute(f"GRANT SELECT, DELETE ON clients TO {OWNER}")
    for table in CONFIG_TABLES:
        op.execute(f"GRANT SELECT, DELETE ON {table} TO {OWNER}")
    for table in HISTORY_TABLES:
        op.execute(f"GRANT SELECT ON {table} TO {OWNER}")
    op.execute(
        """
        CREATE FUNCTION app.delete_client(p_client text) RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, app, pg_temp
        AS $fn$
        DECLARE
            tenant text := app.tenant_id();
            in_use text;
        BEGIN
            IF tenant IS NULL THEN
                RAISE EXCEPTION 'no tenant in this transaction' USING ERRCODE = '42501';
            END IF;
            IF NOT EXISTS (SELECT FROM clients WHERE tenant_id = tenant AND id = p_client) THEN
                RAISE EXCEPTION 'no such client' USING ERRCODE = 'P0002';
            END IF;
            SELECT string_agg(what, ', ') INTO in_use FROM (
                SELECT 'placements' AS what WHERE EXISTS
                    (SELECT FROM placements WHERE tenant_id = tenant AND client_id = p_client)
                UNION ALL SELECT 'cases' WHERE EXISTS
                    (SELECT FROM cases WHERE tenant_id = tenant AND client_id = p_client)
                UNION ALL SELECT 'roster batches' WHERE EXISTS
                    (SELECT FROM batches WHERE tenant_id = tenant AND client_id = p_client)
                UNION ALL SELECT 'audit samples' WHERE EXISTS
                    (SELECT FROM audit_samples WHERE tenant_id = tenant AND client_id = p_client)
            ) uses;
            IF in_use IS NOT NULL THEN
                RAISE EXCEPTION 'the client has %', in_use USING ERRCODE = '23503';
            END IF;
            DELETE FROM client_settings_versions WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM email_templates WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM client_contacts WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM user_client_assignments WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM tool_enablement WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM mcp_tool_grants WHERE tenant_id = tenant AND client_id = p_client;
            DELETE FROM rule_sets WHERE tenant_id = tenant AND scope = p_client;
            DELETE FROM knowledge_documents WHERE tenant_id = tenant AND scope = p_client;
            DELETE FROM clients WHERE tenant_id = tenant AND id = p_client;
        END
        $fn$
        """
    )
    op.execute(f"ALTER FUNCTION app.delete_client(text) OWNER TO {OWNER}")
    op.execute("REVOKE ALL ON FUNCTION app.delete_client(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.delete_client(text) TO {API}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS app.delete_client(text)")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_client_admin') "
        "THEN REVOKE ALL ON ALL TABLES IN SCHEMA public FROM lanyard_client_admin; "
        "REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM lanyard_client_admin; "
        "REVOKE ALL ON SCHEMA public, app FROM lanyard_client_admin; "
        "DROP ROLE lanyard_client_admin; END IF; END $$"
    )
    op.execute(f"REVOKE SELECT, INSERT ON email_templates FROM {API}")
    op.execute(
        f"REVOKE INSERT (tenant_id, id, name, country, auto_approval, automation_enabled, "
        f"settings, settings_version) ON clients FROM {API}"
    )
