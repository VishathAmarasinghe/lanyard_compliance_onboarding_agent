"""Exactly-once outbound actions: the action runner's claim table (SPEC-15 commit 4).

`action_runs` holds one row per outbound action, keyed by its idempotency key (case, action
type, discriminator, case version). The action runner claims a row before it calls the outside
world (`pending` or `failed` -> `running`, committed first), and stores the outside system's ID
when it is done (`succeeded`). A row found `running` on a redelivery means an earlier attempt
may have acted: the adapter checks if it can (the spreadsheet searches its key column) and
otherwise the action is marked `unknown` and dead-lettered for a person, never sent twice.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id
from sqlalchemy.dialects import postgresql as pg

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | None = None
depends_on: str | None = None

WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
TS = sa.TIMESTAMP(timezone=True)
ACTION_TYPES = (
    "save_record",
    "send_email",
    "notify_slack",
    "append_sheet_row",
    "update_client_system",
)
RUN_STATUSES = ("pending", "running", "succeeded", "failed", "unknown")


def upgrade() -> None:
    op.create_table(
        "action_runs",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, comment="The action_id"),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("action_type", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("approval_id", pg.UUID(as_uuid=True), sa.ForeignKey("approvals.id")),
        sa.Column("external_id", sa.Text, comment="The outside system's ID for the effect"),
        sa.Column("message_id", sa.Text, comment="RFC 5322 Message-ID of a sent email"),
        sa.Column("details", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("last_error", sa.Text, comment="Masked; never personal data"),
        created_at(),
        sa.Column("started_at", TS),
        sa.Column("completed_at", TS),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_action_runs_key"),
        check_in("ck_action_runs_type", "action_type", ACTION_TYPES),
        check_in("ck_action_runs_status", "status", RUN_STATUSES),
        sa.CheckConstraint("attempts >= 0", name="ck_action_runs_attempts"),
        sa.CheckConstraint(
            "(status = 'succeeded') = (completed_at IS NOT NULL)", name="ck_action_runs_completed"
        ),
        comment="One row per outbound action: claimed before it runs, so it runs once.",
    )
    op.create_index("ix_action_runs_case", "action_runs", ["case_id"])
    op.create_index(
        "ix_action_runs_open",
        "action_runs",
        ["created_at"],
        postgresql_where=sa.text("status IN ('running', 'unknown', 'failed')"),
    )
    op.execute("ALTER TABLE action_runs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE action_runs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON action_runs "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON action_runs TO {WORKFLOW}")
    op.execute(f"GRANT SELECT ON action_runs TO {READER}")
    # The action runner also records each sent email's Message-ID on its outbox row
    # (`outbox.external_id`), which thread matching reads (SPEC-09); the workflow role already
    # has UPDATE on `outbox` (0005).


def downgrade() -> None:
    # Role names are module constants, never input.
    op.execute(f"REVOKE SELECT ON action_runs FROM {READER}")  # noqa: S608
    op.drop_table("action_runs")
