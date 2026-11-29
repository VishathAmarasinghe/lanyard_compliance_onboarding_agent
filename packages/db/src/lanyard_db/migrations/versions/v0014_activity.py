"""The live activity board (SPEC-29, ADR-0046).

`activity` holds one card per arrival (an email, an upload) or per piece of work Lanyard starts
itself (a timer, a re-check, an outbound action); `activity_steps` holds its steps in order. The
board is a window, not a record: retention deletes finished cards after a few hours, and the case
history (`case_events`) stays the record.

Cards carry no document text, extracted values, email bodies, prompts or model output: the
subject is masked before it is written, and step text comes from fixed templates. Neither table
references `cases` or `inbound_emails`, so writing a card never locks or blocks the work it
describes, and deleting one never touches the record.

- `lanyard_api` opens email and upload cards and finishes those intake refuses; it reads cards
  only through `api_activity` and `api_activity_steps`, which apply the client rule
  (`app.can_see_client`) and show a card with no case to compliance leads and admins only.
- `lanyard_workflow` (the worker, the scheduler and the action runner) writes steps, finishes
  cards and deletes old ones.

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, tenant_id, updated_at, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
TS = sa.TIMESTAMP(timezone=True)

KINDS = ("email", "upload", "timer", "recheck", "send")
STATUSES = ("running", "done", "not_accepted", "failed", "stalled")
STEP_STATUSES = ("running", "done", "warning", "failed")
STAGES = (
    "received",
    "scanned",
    "matched",
    "agent",
    "tool",
    "decided",
    "actions",
    "timer",
    "review",
    "signoff",
    "sending",
    "finished",
)

ACTIVITY_VIEW = """
    SELECT a.id, a.tenant_id, a.kind, a.status, a.title, a.sender, a.subject, a.file_count,
           a.case_id, a.client_id, cl.name AS client_name, a.outcome, a.trace_id,
           a.started_at, a.finished_at, a.updated_at
      FROM activity a
      LEFT JOIN clients cl ON cl.tenant_id = a.tenant_id AND cl.id = a.client_id
     WHERE app.can_see_client(a.client_id)
       AND (a.case_id IS NOT NULL
            OR EXISTS (SELECT 1 FROM users u
                        WHERE u.id = app.user_id()
                          AND u.tenant_id = app.tenant_id()
                          AND u.active
                          AND u.role IN ('admin', 'compliance_lead')))
"""

STEPS_VIEW = """
    SELECT s.activity_id, s.id, s.stage, s.status, s.label, s.detail, s.started_at, s.finished_at
      FROM activity_steps s
      JOIN api_activity a ON a.id = s.activity_id
"""


def upgrade() -> None:
    op.create_table(
        "activity",
        uuid_pk(),
        tenant_id(),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="running"),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("sender", sa.Text, comment="The sender's address (email cards)"),
        sa.Column("subject", sa.Text, comment="Masked at the source"),
        sa.Column("file_count", sa.Integer),
        sa.Column("inbound_email_id", pg.UUID(as_uuid=True)),
        sa.Column("upload_id", pg.UUID(as_uuid=True)),
        sa.Column("case_id", sa.Text),
        sa.Column("client_id", sa.Text),
        sa.Column("idempotency_key", sa.Text, comment="The outbound action (send cards)"),
        sa.Column("trace_id", sa.Text),
        sa.Column("outcome", sa.Text, comment="How it ended, in plain words"),
        sa.Column("started_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", TS),
        updated_at(),
        check_in("ck_activity_kind", "kind", KINDS),
        check_in("ck_activity_status", "status", STATUSES),
        sa.CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)", name="ck_activity_finished"
        ),
        sa.CheckConstraint("char_length(title) BETWEEN 1 AND 200", name="ck_activity_title"),
        sa.CheckConstraint(
            "subject IS NULL OR char_length(subject) BETWEEN 1 AND 200", name="ck_activity_subject"
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR char_length(outcome) BETWEEN 1 AND 500", name="ck_activity_outcome"
        ),
        sa.CheckConstraint("file_count IS NULL OR file_count >= 0", name="ck_activity_file_count"),
        sa.CheckConstraint(
            "trace_id IS NULL OR trace_id ~ '^[0-9a-f]{32}$'", name="ck_activity_trace_id"
        ),
        comment="The live activity board's cards (SPEC-29, ADR-0046); deleted after a few hours.",
    )
    op.create_index("ix_activity_status", "activity", ["tenant_id", "status", "started_at"])
    op.create_index("ix_activity_finished", "activity", ["tenant_id", "finished_at"])
    op.create_index("ix_activity_upload", "activity", ["upload_id"])
    op.create_index(
        "ix_activity_running_case",
        "activity",
        ["case_id"],
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "uq_activity_idempotency_key",
        "activity",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "activity_steps",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "activity_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("activity.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("stage", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("detail", sa.Text),
        sa.Column("started_at", TS, nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("finished_at", TS),
        check_in("ck_activity_steps_stage", "stage", STAGES),
        check_in("ck_activity_steps_status", "status", STEP_STATUSES),
        sa.CheckConstraint(
            "(status = 'running') = (finished_at IS NULL)", name="ck_activity_steps_finished"
        ),
        sa.CheckConstraint("char_length(label) BETWEEN 1 AND 200", name="ck_activity_steps_label"),
        sa.CheckConstraint(
            "detail IS NULL OR char_length(detail) BETWEEN 1 AND 500",
            name="ck_activity_steps_detail",
        ),
        comment="The steps of each activity card, in order of started_at (SPEC-29).",
    )
    op.create_index("ix_activity_steps_card", "activity_steps", ["activity_id", "started_at"])

    for table in ("activity", "activity_steps"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
        )
        op.execute(f"GRANT SELECT ON {table} TO {READER}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO {API}")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {WORKFLOW}")

    for name, body in (("api_activity", ACTIVITY_VIEW), ("api_activity_steps", STEPS_VIEW)):
        op.execute(f"CREATE VIEW {name} WITH (security_barrier) AS {body}")
        op.execute(f"ALTER VIEW {name} OWNER TO {READER}")
        op.execute(f"GRANT SELECT ON {name} TO {API}")


def downgrade() -> None:
    op.execute("DROP VIEW api_activity_steps")
    op.execute("DROP VIEW api_activity")
    op.drop_table("activity_steps")
    op.drop_table("activity")
