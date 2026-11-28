"""Phase 3, people and flows (SPEC-16 to SPEC-20).

- `dataset_candidates`: every reviewer correction and reason decision, kept as a candidate for
  the evaluation dataset (SPEC-16 commit 5; Langfuse scores follow in SPEC-21).
- `audit_samples`: automatic Ready cases sampled for a reviewer after the fact (R16-6).
- Roster imports: the file name and sender on `batches`; the row's name, flags, placement and the
  earlier placement of a returning contractor on `batch_rows`; `placements.previous_placement_id`
  links a returning contractor's new placement to the earlier one (SPEC-19 R19-2).
- `mcp_tool_descriptions`: every description an MCP server has shown for a tool, by hash, so a
  changed description can be shown beside the approved one and the tool disabled until an admin
  approves it again (SPEC-19 commit 5, R20-6).
- Client sign-off without an account: `app.signoff_lookup`, `app.signoff_documents` and
  `app.signoff_use` run as `lanyard_signoff`, a role with no login that sees only what a sign-off
  page needs, so the API never reads case tables directly (SPEC-18 commit 4, R18-6).
- Retention may mask personal values in `case_events` payloads; nothing else may change a case
  event, and none may be deleted (SPEC-18 R18-1).
- Admin writes (SPEC-20): the API may change client settings, rule sets, tool switches and MCP
  connections, each narrowly granted and audited (ADR-0039).
- Read views for the new screens: agent runs and triage options on the case page, batches and
  their rows, and the audit queue.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, client_fk, created_at, tenant_id, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | None = None
depends_on: str | None = None

UUID = pg.UUID(as_uuid=True)
TS = sa.TIMESTAMP(timezone=True)

READER = "lanyard_reader"
API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
SIGNOFF = "lanyard_signoff"

CANDIDATE_KINDS = ("correction", "reason_decision", "approval_edit", "signoff_reject")
AUDIT_VERDICTS = ("correct", "wrong_ready")

# Document types client HR may see listed on the sign-off page: never identity documents or
# bank details, which carry identity and account numbers (R18-6).
SIGNOFF_DOCUMENT_TYPES = (
    "share_code_result",
    "right_to_work_evidence",
    "degree_certificate",
    "police_clearance",
    "signed_nda",
    "background_check_consent",
    "offer_contract",
)

VIEWS: dict[str, str] = {
    "api_case_runs": """
        SELECT r.tenant_id, r.case_id, r.id AS run_id, r.started_at, r.outcome, r.degraded,
               r.budget_hit, r.model_calls, r.tool_calls, r.tokens_in, r.tokens_out, r.cost_usd,
               COALESCE(r.duration_ms, 0) AS duration_ms
          FROM agent_runs r
          JOIN cases c ON c.id = r.case_id
         WHERE app.can_see_client(c.client_id)
    """,
    "api_case_triage_options": """
        SELECT c.tenant_id, c.id AS case_id,
               (o ->> 'placement_id')::uuid AS placement_id,
               o ->> 'client_id' AS client_id,
               cl.name AS client_name,
               o ->> 'role' AS role,
               (o ->> 'start_date')::date AS start_date
          FROM cases c
          JOIN LATERAL (
                SELECT payload FROM case_events
                 WHERE case_id = c.id AND type = 'triage' ORDER BY seq DESC LIMIT 1
          ) t ON true
          CROSS JOIN LATERAL jsonb_array_elements(COALESCE(t.payload -> 'placements', '[]'))
               AS o
          LEFT JOIN clients cl ON cl.tenant_id = c.tenant_id AND cl.id = o ->> 'client_id'
         WHERE c.triage AND app.can_see_client(o ->> 'client_id')
    """,
    "api_batches": """
        SELECT b.tenant_id, b.id AS batch_id, b.client_id, cl.name AS client_name, b.filename,
               b.row_count, b.status,
               count(r.id) FILTER (WHERE r.status = 'case_created') AS cases_created,
               count(r.id) FILTER (WHERE r.status = 'merged_duplicate') AS merged,
               count(r.id) FILTER (WHERE r.status = 'flagged') AS flagged,
               count(r.id) FILTER (WHERE r.status = 'invalid') AS invalid,
               COALESCE((SELECT jsonb_object_agg(s.state, s.n) FROM (
                    SELECT c.state, count(*) AS n FROM batch_rows r2
                      JOIN cases c ON c.id = r2.case_id
                     WHERE r2.batch_id = b.id AND r2.status IN ('case_created', 'flagged')
                     GROUP BY c.state) s), '{}'::jsonb) AS by_state,
               b.created_at, b.completed_at
          FROM batches b
          LEFT JOIN clients cl ON cl.tenant_id = b.tenant_id AND cl.id = b.client_id
          LEFT JOIN batch_rows r ON r.batch_id = b.id
         WHERE app.can_see_client(b.client_id)
         GROUP BY b.tenant_id, b.id, cl.name
    """,
    "api_batch_rows": """
        SELECT r.tenant_id, r.batch_id, r.row_number, r.status, r.display_name, r.errors,
               r.flags, r.case_id, c.state AS case_state, r.merged_into_row,
               (r.linked_placement_id IS NOT NULL) AS returning
          FROM batch_rows r
          JOIN batches b ON b.id = r.batch_id
          LEFT JOIN cases c ON c.id = r.case_id
         WHERE app.can_see_client(b.client_id)
    """,
    "api_audit_samples": """
        SELECT s.tenant_id, s.id AS sample_id, s.case_id, s.client_id,
               cand.full_name AS candidate_name, s.sampled_at, s.verdict
          FROM audit_samples s
          JOIN cases c ON c.id = s.case_id
          LEFT JOIN candidates cand ON cand.id = c.candidate_id
         WHERE app.can_see_client(s.client_id)
    """,
}

READER_TABLES = (
    "batches",
    "batch_rows",
    "audit_samples",
    "mcp_connections",
    "mcp_tool_grants",
    "mcp_tool_descriptions",
)

API_GRANTS: dict[str, tuple[str, ...]] = {
    "SELECT": (
        "clients",
        "client_settings_versions",
        "rule_sets",
        "requirements",
        "tools",
        "tool_enablement",
        "mcp_connections",
        "mcp_tool_grants",
        "mcp_tool_descriptions",
        "knowledge_documents",
        "audit_samples",
    ),
    "INSERT": (
        "client_settings_versions",
        "rule_sets",
        "requirements",
        "tool_enablement",
        "mcp_connections",
        "mcp_tool_grants",
    ),
    "DELETE": ("mcp_tool_grants",),
}

API_COLUMN_UPDATES: dict[str, tuple[str, ...]] = {
    "clients": (
        "settings",
        "settings_version",
        "auto_approval",
        "automation_enabled",
        "updated_at",
    ),
    "tool_enablement": ("enabled", "updated_by", "updated_at"),
    "mcp_connections": ("url", "credential_ref", "status"),
    "mcp_tool_grants": (
        "description_sha256",
        "approval",
        "enabled",
        "reviewed_by",
        "reviewed_at",
    ),
    "knowledge_documents": ("active", "updated_at"),
    "audit_samples": ("verdict", "reviewed_by", "reviewed_at", "note"),
}

WORKFLOW_GRANTS: dict[str, tuple[str, ...]] = {
    "SELECT": ("dataset_candidates", "audit_samples", "mcp_tool_descriptions"),
    "INSERT": ("dataset_candidates", "audit_samples", "mcp_tool_descriptions"),
    "UPDATE": ("mcp_tool_descriptions", "mcp_connections", "mcp_tool_grants"),
}

FORBID_CHANGE_WITH_RETENTION = """
    CREATE OR REPLACE FUNCTION forbid_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        -- Retention may mask personal values in a case event's payload (SPEC-18 R18-1). It
        -- marks its transaction with app.retention; every other column must stay as it was.
        -- (Nested IFs: PL/pgSQL resolves every field in an expression, so the table check
        -- must come first, on its own.)
        IF TG_TABLE_NAME = 'case_events' AND TG_OP = 'UPDATE'
           AND current_setting('app.retention', true) = 'on' THEN
            IF NEW.tenant_id = OLD.tenant_id AND NEW.case_id = OLD.case_id
               AND NEW.seq = OLD.seq AND NEW.type = OLD.type AND NEW.actor = OLD.actor
               AND NEW.created_at = OLD.created_at
               AND NEW.state IS NOT DISTINCT FROM OLD.state THEN
                RETURN NEW;
            END IF;
        END IF;
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END
    $$
"""

FORBID_CHANGE_ORIGINAL = """
    CREATE OR REPLACE FUNCTION forbid_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END
    $$
"""

_SIGNOFF_TYPES = ", ".join(f"'{t}'" for t in SIGNOFF_DOCUMENT_TYPES)

SIGNOFF_FUNCTIONS: tuple[str, ...] = (
    """
    CREATE FUNCTION app.signoff_lookup(p_hash text)
    RETURNS TABLE (token_id uuid, case_id text, case_version integer, case_state text,
                   expires_at timestamptz, used_at timestamptz, decision text,
                   client_id text, client_name text, candidate_name text, role text,
                   start_date date, summary jsonb)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT t.id, c.id, c.version, c.state, t.expires_at, t.used_at, t.decision,
               c.client_id, cl.name, cand.full_name, p.role, p.start_date,
               COALESCE((
                   SELECT jsonb_agg(jsonb_build_object(
                              'requirement_id', i ->> 'requirement_id',
                              'status', i ->> 'status',
                              'title', (SELECT r.title FROM requirements r
                                          JOIN rule_sets rs ON rs.id = r.rule_set_id
                                         WHERE r.requirement_id = i ->> 'requirement_id'
                                         ORDER BY rs.version DESC LIMIT 1))
                          ORDER BY i ->> 'requirement_id')
                     FROM decisions d, jsonb_array_elements(d.items) i
                    WHERE d.id = (SELECT d2.id FROM decisions d2 WHERE d2.case_id = c.id
                                   ORDER BY d2.created_at DESC LIMIT 1)
               ), '[]'::jsonb)
          FROM signoff_tokens t
          JOIN cases c ON c.id = t.case_id
          LEFT JOIN clients cl ON cl.tenant_id = c.tenant_id AND cl.id = c.client_id
          LEFT JOIN candidates cand ON cand.id = c.candidate_id
          LEFT JOIN placements p ON p.id = c.placement_id
         WHERE t.token_hash = p_hash
    $$
    """,
    """
    CREATE FUNCTION app.signoff_documents(p_hash text)
    RETURNS TABLE (document_id uuid, document_type text, filename text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT d.id, d.document_type, f.filename
          FROM signoff_tokens t
          JOIN documents d ON d.case_id = t.case_id
          JOIN upload_files f ON f.id = d.file_id
         WHERE t.token_hash = p_hash AND t.used_at IS NULL AND t.expires_at > now()
           AND d.deleted_at IS NULL AND d.document_type IN (__SIGNOFF_TYPES__)
         ORDER BY d.created_at
    $$
    """.replace("__SIGNOFF_TYPES__", _SIGNOFF_TYPES),
    """
    CREATE FUNCTION app.signoff_use(p_hash text, p_decision text)
    RETURNS TABLE (token_id uuid, case_id text, case_version integer)
    LANGUAGE sql VOLATILE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        UPDATE signoff_tokens t
           SET used_at = now(), decision = p_decision
         WHERE t.token_hash = p_hash AND t.used_at IS NULL AND t.expires_at > now()
           AND EXISTS (SELECT 1 FROM cases c WHERE c.id = t.case_id
                        AND c.state = 'client_signoff')
        RETURNING t.id, t.case_id, (SELECT c.version FROM cases c WHERE c.id = t.case_id)
    $$
    """,
)

SIGNOFF_FUNCTION_NAMES = (
    "app.signoff_lookup(text)",
    "app.signoff_documents(text)",
    "app.signoff_use(text, text)",
)


def _tenant_policy(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )


def upgrade() -> None:
    # ------------------------------------------------------------- review and audit (SPEC-16)
    op.create_table(
        "dataset_candidates",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("review_id", UUID, comment="The decision that produced it"),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("document_id", UUID),
        sa.Column("field_path", sa.Text),
        sa.Column("original", pg.JSONB, comment="What the system had (masked for identifiers)"),
        sa.Column("corrected", pg.JSONB, comment="What the person decided"),
        sa.Column("reason_codes", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("reviewer_id", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        created_at(),
        sa.Column("exported_at", TS, comment="When it was added to the evaluation dataset"),
        check_in("ck_dataset_candidates_kind", "kind", CANDIDATE_KINDS),
        comment="Corrections and decisions kept as evaluation dataset candidates (SPEC-16).",
    )
    op.create_index("ix_dataset_candidates_case", "dataset_candidates", ["case_id"])
    op.create_index(
        "uq_dataset_candidates_review",
        "dataset_candidates",
        ["tenant_id", "review_id", "kind", sa.text("COALESCE(field_path, '')")],
        unique=True,
        postgresql_where=sa.text("review_id IS NOT NULL"),
    )
    op.create_table(
        "audit_samples",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column(
            "decision_id",
            UUID,
            sa.ForeignKey("decisions.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("sampled_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("verdict", sa.Text),
        sa.Column("reviewed_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", TS),
        sa.Column("note", sa.Text),
        client_fk(),
        check_in("ck_audit_samples_verdict", "verdict", AUDIT_VERDICTS, nullable=True),
        sa.CheckConstraint(
            "(verdict IS NULL) = (reviewed_at IS NULL)", name="ck_audit_samples_reviewed"
        ),
        comment="Automatic Ready cases sampled for review after the fact (REVIEW G37).",
    )
    op.create_index("ix_audit_samples_open", "audit_samples", ["tenant_id", "sampled_at"])

    # ------------------------------------------------------------------- roster (SPEC-19)
    op.add_column("batches", sa.Column("filename", sa.Text))
    op.add_column("batches", sa.Column("sender", sa.Text, comment="The client contact's address"))
    op.add_column("batch_rows", sa.Column("display_name", sa.Text))
    op.add_column(
        "batch_rows",
        sa.Column("flags", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
    )
    op.add_column(
        "batch_rows",
        sa.Column("placement_id", UUID, sa.ForeignKey("placements.id", ondelete="SET NULL")),
    )
    op.add_column(
        "batch_rows",
        sa.Column(
            "linked_placement_id",
            UUID,
            sa.ForeignKey("placements.id", ondelete="SET NULL"),
            comment="A returning contractor's earlier placement",
        ),
    )
    op.add_column(
        "placements",
        sa.Column(
            "previous_placement_id",
            UUID,
            sa.ForeignKey("placements.id", ondelete="SET NULL"),
            comment="The same person's earlier placement (a returning contractor)",
        ),
    )

    # ------------------------------------------------------------------- MCP (SPEC-19, 20)
    op.create_table(
        "mcp_tool_descriptions",
        tenant_id(),
        sa.Column(
            "connection_id",
            UUID,
            sa.ForeignKey("mcp_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_name", sa.Text, nullable=False),
        sa.Column("description_sha256", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False, comment="Untrusted data; never a prompt"),
        sa.Column("input_schema", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("read_only", sa.Boolean, comment="The server's own hint"),
        sa.Column("current", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("first_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("connection_id", "tool_name", "description_sha256"),
        sa.CheckConstraint(
            "description_sha256 ~ '^[0-9a-f]{64}$'", name="ck_mcp_tool_descriptions_sha256"
        ),
        comment="Every description an MCP server has shown for a tool, by hash.",
    )
    op.add_column("mcp_connections", sa.Column("last_error", sa.Text))

    for table in ("dataset_candidates", "audit_samples", "mcp_tool_descriptions"):
        _tenant_policy(table)

    # ------------------------------------------------------- retention masking (SPEC-18)
    op.execute(FORBID_CHANGE_WITH_RETENTION)
    op.execute(f"GRANT UPDATE (payload) ON case_events TO {WORKFLOW}")

    # ----------------------------------------------------------------- sign-off (SPEC-18)
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = "
        f"'{SIGNOFF}') THEN CREATE ROLE {SIGNOFF} NOLOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {SIGNOFF}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {SIGNOFF}")
    op.execute(
        "GRANT SELECT ON signoff_tokens, cases, clients, candidates, placements, documents, "
        f"upload_files, decisions, requirements, rule_sets TO {SIGNOFF}"
    )
    op.execute(f"GRANT UPDATE (used_at, decision) ON signoff_tokens TO {SIGNOFF}")
    for statement in SIGNOFF_FUNCTIONS:
        op.execute(statement)
    for name in SIGNOFF_FUNCTION_NAMES:
        op.execute(f"ALTER FUNCTION {name} OWNER TO {SIGNOFF}")
        op.execute(f"REVOKE EXECUTE ON FUNCTION {name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {name} TO {API}")

    # ------------------------------------------------------------- grants and views
    op.execute(f"GRANT SELECT ON {', '.join(READER_TABLES)} TO {READER}")
    for privilege, tables in API_GRANTS.items():
        op.execute(f"GRANT {privilege} ON {', '.join(tables)} TO {API}")
    for table, columns in API_COLUMN_UPDATES.items():
        op.execute(f"GRANT UPDATE ({', '.join(columns)}) ON {table} TO {API}")
    for privilege, tables in WORKFLOW_GRANTS.items():
        op.execute(f"GRANT {privilege} ON {', '.join(tables)} TO {WORKFLOW}")
    for name, body in VIEWS.items():
        op.execute(f"CREATE VIEW {name} WITH (security_barrier) AS {body}")
        op.execute(f"ALTER VIEW {name} OWNER TO {READER}")
        op.execute(f"GRANT SELECT ON {name} TO {API}")


def downgrade() -> None:
    for name in reversed(list(VIEWS)):
        op.execute(f"DROP VIEW {name}")
    for privilege, tables in WORKFLOW_GRANTS.items():
        op.execute(f"REVOKE {privilege} ON {', '.join(tables)} FROM {WORKFLOW}")
    for table, columns in API_COLUMN_UPDATES.items():
        op.execute(f"REVOKE UPDATE ({', '.join(columns)}) ON {table} FROM {API}")
    for privilege, tables in API_GRANTS.items():
        op.execute(f"REVOKE {privilege} ON {', '.join(tables)} FROM {API}")
    op.execute(f"REVOKE SELECT ON {', '.join(READER_TABLES)} FROM {READER}")  # noqa: S608
    for name in SIGNOFF_FUNCTION_NAMES:
        op.execute(f"DROP FUNCTION {name}")
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{SIGNOFF}') THEN
                EXECUTE 'DROP OWNED BY {SIGNOFF}';
                BEGIN
                    EXECUTE 'DROP ROLE {SIGNOFF}';
                EXCEPTION WHEN dependent_objects_still_exist THEN
                    RAISE NOTICE 'role {SIGNOFF} is still used elsewhere; kept';
                END;
            END IF;
        END
        $$
        """
    )
    op.execute(f"REVOKE UPDATE (payload) ON case_events FROM {WORKFLOW}")
    op.execute(FORBID_CHANGE_ORIGINAL)
    op.drop_column("mcp_connections", "last_error")
    op.drop_table("mcp_tool_descriptions")
    op.drop_column("placements", "previous_placement_id")
    for column in ("linked_placement_id", "placement_id", "flags", "display_name"):
        op.drop_column("batch_rows", column)
    for column in ("sender", "filename"):
        op.drop_column("batches", column)
    op.drop_table("audit_samples")
    op.drop_table("dataset_candidates")
