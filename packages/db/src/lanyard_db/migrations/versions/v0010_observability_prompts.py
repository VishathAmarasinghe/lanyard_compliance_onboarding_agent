"""Observability and prompt releases (SPEC-21 R21-2, SPEC-22).

- `cases.trace_id`: the trace that opened the case (the intake), so the case page links to a
  trace before any agent run exists. `api_case_detail.trace_id` is the latest agent run's trace,
  or that one when the case has no run yet.
- `agent_runs.observation_id`: the run's `invoke_agent` span, so review decisions and corrections
  become Langfuse scores on that observation (R21-4).
- `lanyard_prompts`: the login role of CI's prompt promotion (`scripts/prompts promote`). It can
  read and add `prompt_releases` rows and write their `audit_log` entries, nothing else; the
  workers never touch `prompt_releases`. `make migrate` sets its password from
  `POSTGRES_PROMPTS_PASSWORD` when that is set; without it the role cannot log in.
- `lanyard_prompt_watchdog`: the prompt watchdog's role. It reads `prompt_releases` and writes
  `audit_log` rows when it moves a label back; it can restore an approved version but never
  approve one. Its password comes from `POSTGRES_PROMPT_WATCHDOG_PASSWORD`.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-28
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | None = None
depends_on: str | None = None

READER = "lanyard_reader"
API = "lanyard_api"
PROMPTS = "lanyard_prompts"
WATCHDOG = "lanyard_prompt_watchdog"

RUN_TRACE = "run.trace_id,"
CASE_TRACE = "COALESCE(run.trace_id, c.trace_id) AS trace_id,"


def _case_detail(body: str) -> None:
    # Same columns, same order: CREATE OR REPLACE keeps the grants and dependent objects.
    op.execute(f"CREATE OR REPLACE VIEW api_case_detail WITH (security_barrier) AS {body}")
    op.execute(f"ALTER VIEW api_case_detail OWNER TO {READER}")
    op.execute(f"GRANT SELECT ON api_case_detail TO {API}")


def _detail_body() -> str:
    """`api_case_detail` as migration 0005 created it (no later migration changed it)."""
    path = Path(__file__).with_name("v0005_rls_views_roles.py")
    spec = importlib.util.spec_from_file_location("lanyard_db_migration_0005", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    body: str = module.VIEWS["api_case_detail"]
    if body.count(RUN_TRACE) != 1:
        raise RuntimeError("api_case_detail changed; update migration 0010")
    return body


def upgrade() -> None:
    op.add_column(
        "cases",
        sa.Column("trace_id", sa.Text, comment="The intake trace (SPEC-21 R21-2)"),
    )
    op.create_check_constraint(
        "ck_cases_trace_id", "cases", "trace_id IS NULL OR trace_id ~ '^[0-9a-f]{32}$'"
    )
    _case_detail(_detail_body().replace(RUN_TRACE, CASE_TRACE))
    op.add_column(
        "agent_runs",
        sa.Column("observation_id", sa.Text, comment="The invoke_agent span (SPEC-21 R21-4)"),
    )

    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'lanyard_prompts') "
        "THEN CREATE ROLE lanyard_prompts LOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {PROMPTS}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {PROMPTS}")
    op.execute(f"GRANT SELECT, INSERT ON prompt_releases TO {PROMPTS}")
    op.execute(f"GRANT SELECT ON tenants TO {PROMPTS}")
    op.execute(f"GRANT INSERT ON audit_log TO {PROMPTS}")

    op.execute(
        "DO $$ BEGIN IF NOT EXISTS "
        "(SELECT FROM pg_roles WHERE rolname = 'lanyard_prompt_watchdog') "
        "THEN CREATE ROLE lanyard_prompt_watchdog LOGIN NOINHERIT NOBYPASSRLS; END IF; END $$"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public, app TO {WATCHDOG}")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.tenant_id() TO {WATCHDOG}")
    op.execute(f"GRANT SELECT ON prompt_releases TO {WATCHDOG}")
    op.execute(f"GRANT INSERT ON audit_log TO {WATCHDOG}")


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS "
        "(SELECT FROM pg_roles WHERE rolname = 'lanyard_prompt_watchdog') THEN "
        "REVOKE ALL ON prompt_releases, audit_log FROM lanyard_prompt_watchdog; "
        "REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM lanyard_prompt_watchdog; "
        "REVOKE ALL ON SCHEMA public, app FROM lanyard_prompt_watchdog; "
        "DROP ROLE lanyard_prompt_watchdog; END IF; END $$"
    )
    op.execute(f"REVOKE ALL ON prompt_releases, tenants, audit_log FROM {PROMPTS}")
    op.execute(f"REVOKE EXECUTE ON FUNCTION app.tenant_id() FROM {PROMPTS}")
    op.execute(f"REVOKE ALL ON SCHEMA public, app FROM {PROMPTS}")
    op.execute(f"DROP ROLE IF EXISTS {PROMPTS}")
    op.drop_column("agent_runs", "observation_id")
    _case_detail(_detail_body())
    op.drop_constraint("ck_cases_trace_id", "cases")
    op.drop_column("cases", "trace_id")
