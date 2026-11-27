"""Outbox, inbox, scheduled jobs, audit log, approvals, sign-off tokens and mailbox cursors.
Also makes the case history and the audit log append-only.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None

UUID = pg.UUID(as_uuid=True)
TS = sa.TIMESTAMP(timezone=True)

PRODUCERS = ("api", "workflow")
OUTBOX_STATUSES = ("pending", "sent", "failed")
EVENT_TYPES = (
    "scan.requested",
    "scan.passed",
    "scan.failed",
    "case.files_ready",
    "case.review_decided",
    "case.signoff_decided",
    "case.timer_fired",
    "action.requested",
    "ingest.requested",
)
TIMER_KINDS = (
    "reminder",
    "chase_limit",
    "review_timeout",
    "signoff_timeout",
    "pending_deadline",
    "start_date_escalation",
    "placement_started",
    "retention",
)
JOB_STATUSES = ("pending", "fired", "cancelled")
ACTION_TYPES = (
    "save_record",
    "send_email",
    "notify_slack",
    "append_sheet_row",
    "update_client_system",
)
EMAIL_PURPOSES = (
    "candidate_request",
    "reminder",
    "resend_request",
    "welcome",
    "signoff_request",
    "client_handoff",
)
RECIPIENTS = ("candidate", "client_hr")
APPROVAL_STATUSES = ("pending", "approved", "edited", "rejected", "sent")
SIGNOFF_DECISIONS = ("approve", "reject")


def upgrade() -> None:
    op.create_table(
        "outbox",
        uuid_pk(),
        tenant_id(),
        sa.Column("producer", sa.Text, nullable=False),
        sa.Column("message_id", UUID, nullable=False, unique=True),
        sa.Column("event_type", sa.Text, nullable=False),
        sa.Column("routing_key", sa.Text, nullable=False, comment="Queue name; lanes differ"),
        sa.Column("case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="SET NULL")),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("envelope", pg.JSONB, nullable=False, comment="The full message envelope"),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("available_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_error", sa.Text),
        sa.Column("external_id", sa.Text, comment="ID returned by the outside system, for actions"),
        created_at(),
        sa.Column("sent_at", TS),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_idempotency_key"),
        check_in("ck_outbox_producer", "producer", PRODUCERS),
        check_in("ck_outbox_event_type", "event_type", EVENT_TYPES),
        check_in("ck_outbox_status", "status", OUTBOX_STATUSES),
        sa.CheckConstraint("(status = 'sent') = (sent_at IS NOT NULL)", name="ck_outbox_sent_at"),
        comment="Messages to publish, written in the same transaction as the change (REVIEW C11).",
    )
    op.create_index(
        "ix_outbox_pending",
        "outbox",
        ["available_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "inbox",
        tenant_id(),
        sa.Column("consumer", sa.Text, nullable=False),
        sa.Column("message_id", UUID, nullable=False),
        sa.Column("handled_at", TS, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("consumer", "message_id"),
        comment="Message IDs each consumer has handled, so a redelivery does nothing.",
    )

    op.create_table(
        "scheduled_jobs",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("fire_at", TS, nullable=False),
        sa.Column("expected_case_version", sa.Integer, nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        created_at(),
        sa.Column("fired_at", TS),
        check_in("ck_scheduled_jobs_kind", "kind", TIMER_KINDS),
        check_in("ck_scheduled_jobs_status", "status", JOB_STATUSES),
        comment="Timers waiting to fire; they survive restarts (architecture section 8).",
    )
    op.create_index(
        "ix_scheduled_jobs_due",
        "scheduled_jobs",
        ["fire_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_scheduled_jobs_case", "scheduled_jobs", ["case_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        tenant_id(),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("target", sa.Text, nullable=False),
        sa.Column("details", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("at", TS, nullable=False, server_default=sa.func.now()),
        comment="Security-relevant actions: logins, settings, approvals, rules, prompts.",
    )
    op.create_index("ix_audit_log_at", "audit_log", ["tenant_id", "at"])

    op.create_table(
        "approvals",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("action_type", sa.Text, nullable=False),
        sa.Column("email_purpose", sa.Text),
        sa.Column("recipient", sa.Text),
        sa.Column(
            "payload", pg.JSONB, nullable=False, comment="The action, e.g. the drafted email"
        ),
        sa.Column("status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("templated", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("idempotency_key", sa.Text, nullable=False),
        sa.Column("approver_id", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("batch_approval_id", UUID),
        sa.Column("reject_reason_code", sa.Text),
        created_at(),
        sa.Column("decided_at", TS),
        sa.Column("sent_at", TS),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_approvals_idempotency_key"),
        check_in("ck_approvals_action_type", "action_type", ACTION_TYPES),
        check_in("ck_approvals_email_purpose", "email_purpose", EMAIL_PURPOSES, nullable=True),
        check_in("ck_approvals_recipient", "recipient", RECIPIENTS, nullable=True),
        check_in("ck_approvals_status", "status", APPROVAL_STATUSES),
        sa.CheckConstraint(
            "(action_type = 'send_email') = (email_purpose IS NOT NULL AND recipient IS NOT NULL)",
            name="ck_approvals_email_fields",
        ),
        sa.CheckConstraint(
            "status = 'pending' OR approver_id IS NOT NULL", name="ck_approvals_decided_by"
        ),
        comment="Outbound actions waiting for a person (REVIEW G23).",
    )
    op.create_index(
        "ix_approvals_pending",
        "approvals",
        ["tenant_id", "created_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_approvals_case", "approvals", ["case_id"])

    op.create_table(
        "signoff_tokens",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token_hash", sa.Text, nullable=False, unique=True, comment="SHA-256 only"),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS),
        sa.Column("decision", sa.Text),
        created_at(),
        check_in("ck_signoff_tokens_decision", "decision", SIGNOFF_DECISIONS, nullable=True),
        sa.CheckConstraint("(used_at IS NULL) = (decision IS NULL)", name="ck_signoff_tokens_used"),
        comment="Signed, single-use, expiring client sign-off links (SPEC-18).",
    )

    op.create_table(
        "mailbox_cursors",
        tenant_id(),
        sa.Column("mailbox", sa.Text, nullable=False),
        sa.Column("history_id", sa.Text),
        sa.Column("watch_expires_at", TS),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("tenant_id", "mailbox"),
        comment="Last Gmail historyId processed per mailbox (SPEC-06 R06-9).",
    )

    op.execute(
        """
        CREATE FUNCTION forbid_change() RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    for table in ("case_events", "audit_log"):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )


def downgrade() -> None:
    for table in ("case_events", "audit_log"):
        op.execute(f"DROP TRIGGER {table}_append_only ON {table}")
    op.execute("DROP FUNCTION forbid_change()")
    for table in (
        "mailbox_cursors",
        "signoff_tokens",
        "approvals",
        "audit_log",
        "scheduled_jobs",
        "inbox",
        "outbox",
    ):
        op.drop_table(table)
