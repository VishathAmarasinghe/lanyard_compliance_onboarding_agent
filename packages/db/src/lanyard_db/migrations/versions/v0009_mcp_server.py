"""Lanyard as an MCP server, read-only (SPEC-19 R19-5).

- `lanyard_mcp`: the login role of the MCP server. It can read one view and nothing else: no
  table, no write. `make migrate` sets its password from `POSTGRES_MCP_PASSWORD` when that is set;
  without it the role cannot log in.
- `app.mcp_client_id()`: the client the caller's credential is scoped to, from the transaction
  setting `app.mcp_client_id` the server sets after checking the bearer token.
- `mcp_cases`: a case's status for an assistant (state, start date, the latest reasons and item
  statuses, pending approvals), only for the client in `app.mcp_client_id` and the tenant in
  `app.tenant_id`. With no client set it returns nothing. Triage cases (no client yet) are never
  shown.
- `api_batches.cases_created` counts every row that became a case, flagged rows included (they
  are cases in Needs review); `flagged` stays the subset (SPEC-19 R19-2: 25 cases from Act 3).

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28
"""

from __future__ import annotations

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None

READER = "lanyard_reader"
MCP = "lanyard_mcp"

MCP_CASES = """
    SELECT c.tenant_id,
           c.id AS case_id,
           c.client_id,
           cl.name AS client_name,
           cand.full_name AS candidate_name,
           p.role,
           p.country,
           c.start_date,
           c.state,
           c.priority,
           c.review_due_at,
           c.updated_at,
           COALESCE(d.reasons, '[]'::jsonb) AS reasons,
           COALESCE(d.items, '[]'::jsonb) AS items,
           (SELECT count(*) FROM approvals a
             WHERE a.case_id = c.id AND a.status = 'pending') AS pending_approvals
      FROM cases c
      JOIN clients cl ON cl.tenant_id = c.tenant_id AND cl.id = c.client_id
      LEFT JOIN placements p ON p.id = c.placement_id
      LEFT JOIN candidates cand ON cand.id = c.candidate_id
      LEFT JOIN LATERAL (
            SELECT reasons, items FROM decisions
             WHERE case_id = c.id ORDER BY created_at DESC LIMIT 1
      ) d ON true
     WHERE c.client_id IS NOT NULL
       AND c.client_id = app.mcp_client_id()
"""

API_BATCHES = """
        SELECT b.tenant_id, b.id AS batch_id, b.client_id, cl.name AS client_name, b.filename,
               b.row_count, b.status,
               count(r.id) FILTER (WHERE r.status IN ('case_created', 'flagged')) AS cases_created,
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
    """
API_BATCHES_0008 = """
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
    """


def _batches_view(body: str) -> None:
    op.execute("DROP VIEW api_batches")
    op.execute(f"CREATE VIEW api_batches WITH (security_barrier) AS {body}")
    op.execute(f"ALTER VIEW api_batches OWNER TO {READER}")
    op.execute("GRANT SELECT ON api_batches TO lanyard_api")


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_mcp') THEN "
        "CREATE ROLE lanyard_mcp LOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(
        """
        CREATE FUNCTION app.mcp_client_id() RETURNS text
        LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT NULLIF(current_setting('app.mcp_client_id', true), '') $$
        """
    )
    op.execute(
        "COMMENT ON FUNCTION app.mcp_client_id() IS "
        "'The client an MCP caller is scoped to (SPEC-19 R19-5); set per transaction.'"
    )
    op.execute(f"CREATE VIEW mcp_cases WITH (security_barrier) AS {MCP_CASES}")
    op.execute(f"ALTER VIEW mcp_cases OWNER TO {READER}")
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {MCP}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id(), app.mcp_client_id() TO {MCP}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.mcp_client_id() TO {READER}")
    op.execute(f"GRANT SELECT ON mcp_cases TO {MCP}")
    _batches_view(API_BATCHES)


def downgrade() -> None:
    _batches_view(API_BATCHES_0008)
    op.execute("DROP VIEW mcp_cases")
    op.execute("DROP FUNCTION app.mcp_client_id()")
    op.execute(f"REVOKE ALL ON SCHEMA public, app FROM {MCP}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM {MCP}")
    op.execute(f"DROP ROLE IF EXISTS {MCP}")
