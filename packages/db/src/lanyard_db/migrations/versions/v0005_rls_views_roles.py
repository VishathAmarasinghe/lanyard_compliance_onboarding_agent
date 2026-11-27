"""Row-level security, the API read views and one database role per service.

Every table with a `tenant_id` gets a policy that matches it against `app.tenant_id`, set with
`SET LOCAL` per transaction; with nothing set, queries return no rows. The API reads only the
`api_*` views. They are owned by `lanyard_reader`, a role with no login that is subject to
row-level security, and they show a coordinator only their assigned clients (`app.user_id`).

Login roles are created without passwords; `make migrate` sets them from the environment.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27
"""

from __future__ import annotations

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None

READER = "lanyard_reader"
API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
INGESTION = "lanyard_ingestion"
LOGIN_ROLES = (API, WORKFLOW, INGESTION)

# Tables a service may read and write, by privilege (architecture section 7).
GRANTS: dict[str, dict[str, tuple[str, ...]]] = {
    API: {
        "SELECT": (
            "users",
            "user_client_assignments",
            "sessions",
            "inbound_emails",
            "uploads",
            "upload_files",
            "mailbox_cursors",
        ),
        "INSERT": (
            "users",
            "user_client_assignments",
            "sessions",
            "inbound_emails",
            "uploads",
            "upload_files",
            "outbox",
            "mailbox_cursors",
            "audit_log",
        ),
        "UPDATE": ("users", "sessions", "mailbox_cursors"),
        "DELETE": ("user_client_assignments", "sessions"),
    },
    WORKFLOW: {
        "SELECT": (
            "tenants",
            "clients",
            "client_settings_versions",
            "client_contacts",
            "rule_sets",
            "requirements",
            "email_templates",
            "users",
            "user_client_assignments",
            "inbound_emails",
            "uploads",
            "upload_files",
            "candidates",
            "placements",
            "case_counters",
            "cases",
            "case_events",
            "documents",
            "extractions",
            "agent_runs",
            "decisions",
            "reviews",
            "rtw_checks",
            "field_corrections",
            "batches",
            "batch_rows",
            "outbox",
            "inbox",
            "scheduled_jobs",
            "approvals",
            "signoff_tokens",
            "tools",
            "tool_enablement",
            "mcp_connections",
            "mcp_tool_grants",
            "knowledge_documents",
            "index_versions",
            "prompt_releases",
        ),
        "INSERT": (
            "candidates",
            "placements",
            "case_counters",
            "cases",
            "case_events",
            "documents",
            "extractions",
            "agent_runs",
            "decisions",
            "reviews",
            "rtw_checks",
            "field_corrections",
            "batches",
            "batch_rows",
            "outbox",
            "inbox",
            "scheduled_jobs",
            "audit_log",
            "approvals",
            "signoff_tokens",
            "tools",
        ),
        "UPDATE": (
            "uploads",
            "upload_files",
            "candidates",
            "placements",
            "case_counters",
            "cases",
            "documents",
            "extractions",
            "agent_runs",
            "batches",
            "batch_rows",
            "outbox",
            "scheduled_jobs",
            "approvals",
            "signoff_tokens",
            "tools",
        ),
        "DELETE": ("documents", "extractions"),
    },
    INGESTION: {
        "SELECT": (
            "tenants",
            "clients",
            "uploads",
            "upload_files",
            "knowledge_documents",
            "index_versions",
            "inbox",
        ),
        "INSERT": ("knowledge_documents", "index_versions", "inbox", "audit_log"),
        "UPDATE": ("knowledge_documents", "index_versions"),
    },
}

# Tables the view owner reads to build the API views.
READER_TABLES = (
    "tenants",
    "clients",
    "users",
    "user_client_assignments",
    "candidates",
    "placements",
    "cases",
    "case_events",
    "uploads",
    "upload_files",
    "documents",
    "extractions",
    "agent_runs",
    "decisions",
    "approvals",
    "rtw_checks",
    "knowledge_documents",
    "tools",
    "tool_enablement",
)

VIEWS: dict[str, str] = {
    "api_case_list": """
        SELECT c.tenant_id,
               c.id AS case_id,
               c.version,
               c.state,
               c.priority,
               CASE c.priority WHEN 'urgent' THEN 0 ELSE 1 END AS priority_rank,
               c.lane,
               c.client_id,
               cl.name AS client_name,
               cand.full_name AS candidate_name,
               p.role,
               c.start_date,
               c.start_date - current_date AS days_to_start,
               c.review_due_at,
               d.reasons -> 0 ->> 'text' AS top_reason,
               COALESCE(jsonb_array_length(d.reasons), 0) AS reason_count,
               c.triage,
               c.degraded,
               c.security_flag,
               c.created_at,
               c.updated_at
          FROM cases c
          LEFT JOIN clients cl ON cl.tenant_id = c.tenant_id AND cl.id = c.client_id
          LEFT JOIN placements p ON p.id = c.placement_id
          LEFT JOIN candidates cand ON cand.id = c.candidate_id
          LEFT JOIN LATERAL (
                SELECT reasons FROM decisions
                 WHERE case_id = c.id ORDER BY created_at DESC LIMIT 1
          ) d ON true
         WHERE app.can_see_client(c.client_id)
    """,
    "api_case_detail": """
        SELECT l.*,
               c.placement_id,
               p.contract_type,
               p.country,
               p.location,
               p.start_date AS placement_start_date,
               p.end_date AS placement_end_date,
               c.candidate_id,
               cand.email AS candidate_email,
               c.rule_set_version,
               c.settings_version,
               c.closed_reason,
               c.closed_at,
               COALESCE(d.reasons, '[]'::jsonb) AS reasons,
               COALESCE(d.items, '[]'::jsonb) AS items,
               d.final_route,
               run.versions,
               run.trace_id,
               COALESCE(cost.model_calls, 0) AS model_calls,
               COALESCE(cost.tool_calls, 0) AS tool_calls,
               COALESCE(cost.tokens_in, 0) AS tokens_in,
               COALESCE(cost.tokens_out, 0) AS tokens_out,
               COALESCE(cost.cost_usd, 0) AS cost_usd,
               COALESCE(cost.duration_ms, 0) AS duration_ms,
               (SELECT count(*) FROM approvals a
                 WHERE a.case_id = c.id AND a.status = 'pending') AS pending_approvals
          FROM api_case_list l
          JOIN cases c ON c.id = l.case_id
          LEFT JOIN placements p ON p.id = c.placement_id
          LEFT JOIN candidates cand ON cand.id = c.candidate_id
          LEFT JOIN LATERAL (
                SELECT reasons, items, final_route FROM decisions
                 WHERE case_id = c.id ORDER BY created_at DESC LIMIT 1
          ) d ON true
          LEFT JOIN LATERAL (
                SELECT versions, trace_id FROM agent_runs
                 WHERE case_id = c.id ORDER BY started_at DESC LIMIT 1
          ) run ON true
          LEFT JOIN LATERAL (
                SELECT sum(model_calls) AS model_calls, sum(tool_calls) AS tool_calls,
                       sum(tokens_in) AS tokens_in, sum(tokens_out) AS tokens_out,
                       sum(cost_usd) AS cost_usd, sum(duration_ms) AS duration_ms
                  FROM agent_runs WHERE case_id = c.id
          ) cost ON true
    """,
    "api_case_events": """
        SELECT e.tenant_id, e.case_id, e.seq, e.type, e.created_at AS at, e.actor,
               e.payload ->> 'summary' AS summary, e.state
          FROM case_events e
          JOIN cases c ON c.id = e.case_id
         WHERE app.can_see_client(c.client_id)
    """,
    "api_case_files": """
        SELECT f.tenant_id, u.case_id, f.id AS file_id, f.filename, f.source, f.scan_status,
               COALESCE(f.scan_failure_reason, f.intake_rejection_reason) AS failure_reason,
               f.true_type, f.page_count, f.name_mismatch, f.created_at
          FROM upload_files f
          JOIN uploads u ON u.id = f.upload_id
          JOIN cases c ON c.id = u.case_id
         WHERE app.can_see_client(c.client_id)
    """,
    "api_case_documents": """
        SELECT d.tenant_id, d.case_id, d.id AS document_id, d.file_id, f.filename,
               d.document_type, d.pages, d.quality_notes, f.name_mismatch, d.clean_key,
               d.created_at
          FROM documents d
          JOIN upload_files f ON f.id = d.file_id
          JOIN cases c ON c.id = d.case_id
         WHERE d.deleted_at IS NULL AND app.can_see_client(c.client_id)
    """,
    "api_case_extractions": """
        SELECT x.tenant_id, x.case_id, x.document_id, x.id AS extraction_id, x.schema_version,
               x.data, x.confidence, x.created_at
          FROM extractions x
          JOIN cases c ON c.id = x.case_id
         WHERE x.superseded_at IS NULL AND app.can_see_client(c.client_id)
    """,
    "api_case_rtw_checks": """
        SELECT r.tenant_id, r.case_id, r.id AS rtw_check_id, r.method, r.checked_at, r.result,
               r.reference, r.follow_up_date, r.checked_by
          FROM rtw_checks r
          JOIN cases c ON c.id = r.case_id
         WHERE app.can_see_client(c.client_id)
    """,
    "api_approvals": """
        SELECT a.tenant_id, a.id AS approval_id, a.case_id, c.client_id, cand.full_name AS
               candidate_name, a.action_type, a.email_purpose, a.recipient, a.status,
               a.templated, a.payload, a.batch_approval_id, a.created_at, a.decided_at
          FROM approvals a
          JOIN cases c ON c.id = a.case_id
          LEFT JOIN candidates cand ON cand.id = c.candidate_id
         WHERE app.can_see_client(c.client_id)
    """,
    "api_clients": """
        SELECT cl.tenant_id, cl.id AS client_id, cl.name, cl.country, cl.auto_approval,
               cl.automation_enabled, cl.settings, cl.settings_version, cl.updated_at
          FROM clients cl
         WHERE app.can_see_client(cl.id)
    """,
    "api_users": """
        SELECT u.tenant_id, u.id AS user_id, u.email, u.display_name, u.role, u.active,
               u.last_login_at,
               CASE WHEN u.role = 'coordinator'
                    THEN COALESCE((SELECT array_agg(a.client_id ORDER BY a.client_id)
                                     FROM user_client_assignments a WHERE a.user_id = u.id),
                                  '{}')
                    ELSE (SELECT array_agg(cl.id ORDER BY cl.id)
                            FROM clients cl WHERE cl.tenant_id = u.tenant_id)
               END AS client_ids
          FROM users u
    """,
    "api_knowledge_documents": """
        SELECT k.tenant_id, k.id AS document_id, k.scope, k.title, k.version,
               k.effective_date, k.active, k.status, k.created_at AS uploaded_at
          FROM knowledge_documents k
         WHERE k.scope = 'shared' OR app.can_see_client(k.scope)
    """,
    "api_tools": """
        SELECT t.name, t.version, t.description, t.risk, t.approval, t.timeout_s,
               COALESCE((SELECT array_agg(e.client_id ORDER BY e.client_id)
                           FROM tool_enablement e
                          WHERE e.tool_name = t.name AND e.enabled), '{}') AS enabled_for
          FROM tools t
    """,
}


def _create_role(role: str, login: str) -> str:
    # Role names are module constants, never input.
    return (
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN "
        f"CREATE ROLE {role} {login} NOINHERIT NOBYPASSRLS; END IF;"
    )


def _create_roles() -> None:
    statements = [_create_role(READER, "NOLOGIN")]
    statements += [_create_role(role, "LOGIN") for role in LOGIN_ROLES]
    op.execute("DO $$ BEGIN " + " ".join(statements) + " END $$")


def _enable_rls() -> None:
    op.execute(
        """
        DO $$
        DECLARE t text;
        BEGIN
            FOR t IN
                SELECT c.table_name FROM information_schema.columns c
                  JOIN information_schema.tables tb
                    ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
                 WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id'
                   AND tb.table_type = 'BASE TABLE'
            LOOP
                EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
                EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
                EXECUTE format(
                    'CREATE POLICY tenant_isolation ON %I '
                    'USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())',
                    t);
            END LOOP;
        END
        $$
        """
    )
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE tenants FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON tenants "
        "USING (id = app.tenant_id()) WITH CHECK (id = app.tenant_id())"
    )
    # The API may only write its own outbox rows (REVIEW C11).
    op.execute(
        f"CREATE POLICY api_outbox_producer ON outbox AS RESTRICTIVE FOR INSERT TO {API} "
        "WITH CHECK (producer = 'api')"
    )


def upgrade() -> None:
    _create_roles()

    op.execute("CREATE SCHEMA app")
    op.execute(
        """
        CREATE FUNCTION app.tenant_id() RETURNS text
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '') $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION app.user_id() RETURNS uuid
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION app.can_see_client(p_client text) RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT EXISTS (
                SELECT 1 FROM users u
                 WHERE u.id = app.user_id()
                   AND u.tenant_id = app.tenant_id()
                   AND u.active
                   AND (u.role IN ('admin', 'compliance_lead')
                        OR p_client IS NULL
                        OR EXISTS (SELECT 1 FROM user_client_assignments a
                                    WHERE a.user_id = u.id AND a.client_id = p_client))
            )
        $$
        """
    )
    op.execute(
        "COMMENT ON FUNCTION app.can_see_client(text) IS "
        "'True when the user in app.user_id may see the client: admins and the compliance lead "
        "see every client, a coordinator only assigned ones. Triage cases (no client) are seen "
        "by everyone in the tenant.'"
    )

    _enable_rls()

    roles = ", ".join((READER, *LOGIN_ROLES))
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {roles}")
    op.execute(f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO {roles}")
    op.execute(f"GRANT SELECT ON {', '.join(READER_TABLES)} TO {READER}")
    op.execute(f"ALTER FUNCTION app.can_see_client(text) OWNER TO {READER}")

    for name, body in VIEWS.items():
        op.execute(f"CREATE VIEW {name} WITH (security_barrier) AS {body}")
        op.execute(f"ALTER VIEW {name} OWNER TO {READER}")
        op.execute(f"GRANT SELECT ON {name} TO {API}")

    for role, privileges in GRANTS.items():
        for privilege, tables in privileges.items():
            op.execute(f"GRANT {privilege} ON {', '.join(tables)} TO {role}")
    op.execute(f"GRANT EXECUTE ON FUNCTION next_case_id(text, integer) TO {WORKFLOW}")


def downgrade() -> None:
    for name in reversed(list(VIEWS)):
        op.execute(f"DROP VIEW {name}")
    op.execute("DROP POLICY api_outbox_producer ON outbox")
    op.execute(
        """
        DO $$
        DECLARE t text;
        BEGIN
            FOR t IN
                SELECT tablename FROM pg_policies
                 WHERE schemaname = 'public' AND policyname = 'tenant_isolation'
            LOOP
                EXECUTE format('DROP POLICY tenant_isolation ON %I', t);
                EXECUTE format('ALTER TABLE %I NO FORCE ROW LEVEL SECURITY', t);
                EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
            END LOOP;
        END
        $$
        """
    )
    op.execute("DROP SCHEMA app CASCADE")
    # Roles are cluster-wide: drop their privileges here, and the role itself unless another
    # database on the same server still uses it.
    for role in (*LOGIN_ROLES, READER):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN
                    EXECUTE 'DROP OWNED BY {role}';
                    BEGIN
                        EXECUTE 'DROP ROLE {role}';
                    EXCEPTION WHEN dependent_objects_still_exist THEN
                        RAISE NOTICE 'role {role} is still used elsewhere; kept';
                    END;
                END IF;
            END
            $$
            """
        )
