"""The case agent's saved run trail (SPEC-33, ADR-0052).

`agent_run_events` holds every agent run's trail in order: thoughts and notes (masked, plain
text), tool steps (templated labels, never raw results), checklist states worked out by code,
the proposal, the gate's verdict and how the run ended. It is written while the run goes on,
before the run's `agent_runs` row exists, so `run_id` has no foreign key; the case does, and
the trail goes with the case. The retention job deletes a case's trail with its agent runs.

- `lanyard_workflow` inserts, updates and deletes (a re-run of the same pass replaces its trail).
- `lanyard_api` reads only through `api_agent_run_events`, which applies the case rule
  (`app.can_see_client`).

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, tenant_id
from sqlalchemy.dialects import postgresql as pg

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
TS = sa.TIMESTAMP(timezone=True)

KINDS = (
    "start",
    "plan",
    "thought",
    "note",
    "tool",
    "checklist",
    "rejected",
    "repair",
    "proposal",
    "gate",
    "end",
    "truncated",
)
OUTCOMES = ("running", "ok", "warning", "failed", "no_rule_found")
STATES = ("not_started", "looking", "evidence_found", "problem_found")

VIEW = """
    SELECT e.tenant_id, e.run_id, e.case_id, e.client_id, e.seq, e.kind, e.model_call_seq,
           e.label, e.text, e.tool, e.outcome, e.duration_ms, e.ids, e.requirement_id,
           e.state, e.payload, e.created_at, e.updated_at,
           r.trace_id, r.duration_ms AS run_duration_ms, r.model_calls AS run_model_calls,
           r.tool_calls AS run_tool_calls, r.cost_usd AS run_cost_usd, r.outcome AS run_outcome
      FROM agent_run_events e
      LEFT JOIN agent_runs r ON r.id = e.run_id
     WHERE app.can_see_client(e.client_id)
"""


def upgrade() -> None:
    op.create_table(
        "agent_run_events",
        sa.Column("run_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("seq", sa.Integer, primary_key=True),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("client_id", sa.Text),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("model_call_seq", sa.Integer),
        sa.Column("label", sa.Text),
        sa.Column("text", sa.Text, comment="Thought, note or plan: masked plain text"),
        sa.Column("tool", sa.Text),
        sa.Column("outcome", sa.Text),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("ids", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("requirement_id", sa.Text),
        sa.Column("state", sa.Text),
        sa.Column("payload", pg.JSONB, comment="start, proposal, gate, end or problems"),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.func.clock_timestamp()),
        check_in("ck_agent_run_events_kind", "kind", KINDS),
        check_in("ck_agent_run_events_outcome", "outcome", OUTCOMES, nullable=True),
        check_in("ck_agent_run_events_state", "state", STATES, nullable=True),
        sa.CheckConstraint("seq >= 0", name="ck_agent_run_events_seq"),
        sa.CheckConstraint(
            "label IS NULL OR char_length(label) BETWEEN 1 AND 200",
            name="ck_agent_run_events_label",
        ),
        sa.CheckConstraint(
            "text IS NULL OR char_length(text) <= 8000", name="ck_agent_run_events_text"
        ),
        comment="The case agent's run trail: thoughts, steps, checklist, proposal, gate (SPEC-33).",
    )
    op.create_index(
        "ix_agent_run_events_case", "agent_run_events", ["tenant_id", "case_id", "run_id", "seq"]
    )
    op.execute("ALTER TABLE agent_run_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE agent_run_events FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON agent_run_events "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_run_events TO {WORKFLOW}")
    op.execute(f"GRANT SELECT ON agent_run_events TO {READER}")
    op.execute(f"CREATE VIEW api_agent_run_events WITH (security_barrier) AS {VIEW}")
    op.execute(f"ALTER VIEW api_agent_run_events OWNER TO {READER}")
    op.execute(f"GRANT SELECT ON api_agent_run_events TO {API}")


def downgrade() -> None:
    op.execute("DROP VIEW api_agent_run_events")
    op.drop_table("agent_run_events")
