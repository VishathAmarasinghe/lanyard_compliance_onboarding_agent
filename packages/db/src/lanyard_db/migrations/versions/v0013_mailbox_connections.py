"""The agency's mailbox, connected from the admin screen (SPEC-28, ADR-0045).

`mailbox_connections` holds the Gmail mailbox an admin connected with Google OAuth: its address,
status, the scopes Google granted, and the refresh token sealed with AES-256-GCM
(`refresh_token_sealed`, `v1.<base64url>`). The key is in the secret store, never in the
database or its backups. One connection per tenant is live at a time (`connected` or
`needs_reconnect`); a disconnected row keeps its history and loses its token.

- `lanyard_api` connects, checks and disconnects (SELECT, INSERT, UPDATE).
- `lanyard_workflow` (the action runner) reads it to send email, and may only record that the
  token stopped working: UPDATE on `status`, `last_error`, `last_checked_at`, `updated_at`.
- `lanyard_readonly` (the database UI) sees every column except the sealed token.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, tenant_id, updated_at, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READONLY = "lanyard_readonly"
TS = sa.TIMESTAMP(timezone=True)
STATUSES = ("connected", "needs_reconnect", "disconnected")
PROVIDERS = ("gmail",)


def upgrade() -> None:
    op.create_table(
        "mailbox_connections",
        uuid_pk(),
        tenant_id(),
        sa.Column("provider", sa.Text, nullable=False, server_default="gmail"),
        sa.Column("email_address", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column(
            "scopes",
            pg.ARRAY(sa.Text),
            nullable=False,
            server_default="{}",
            comment="The scopes Google granted, as returned with the token",
        ),
        sa.Column(
            "refresh_token_sealed",
            sa.Text,
            comment="AES-256-GCM, key in the secret store; NULL once disconnected",
        ),
        sa.Column("connected_by", pg.UUID(as_uuid=True), sa.ForeignKey("users.id")),
        sa.Column("connected_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_checked_at", TS),
        sa.Column("last_error", sa.Text, comment="Short and masked; why it needs reconnecting"),
        sa.Column("disconnected_at", TS),
        updated_at(),
        check_in("ck_mailbox_connections_status", "status", STATUSES),
        check_in("ck_mailbox_connections_provider", "provider", PROVIDERS),
        sa.CheckConstraint(
            "(status = 'disconnected') = (refresh_token_sealed IS NULL)",
            name="ck_mailbox_connections_token",
        ),
        sa.CheckConstraint(
            "(status = 'disconnected') = (disconnected_at IS NOT NULL)",
            name="ck_mailbox_connections_disconnected",
        ),
        sa.CheckConstraint(
            "email_address = lower(email_address)", name="ck_mailbox_connections_lower"
        ),
        comment="The mailbox an admin connected with Google OAuth (SPEC-28, ADR-0045).",
    )
    op.create_index(
        "uq_mailbox_connections_live",
        "mailbox_connections",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'disconnected'"),
    )
    op.execute("ALTER TABLE mailbox_connections ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mailbox_connections FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON mailbox_connections "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON mailbox_connections TO {API}")
    op.execute(f"GRANT SELECT ON mailbox_connections TO {WORKFLOW}")
    op.execute(
        "GRANT UPDATE (status, last_error, last_checked_at, updated_at) "
        f"ON mailbox_connections TO {WORKFLOW}"
    )
    # The database UI gets new tables by default privilege (0011); withhold the sealed token.
    op.execute(f"REVOKE ALL ON mailbox_connections FROM {READONLY}")
    op.execute(
        "GRANT SELECT (id, tenant_id, provider, email_address, status, scopes, connected_by, "
        "connected_at, last_checked_at, last_error, disconnected_at, updated_at) "
        f"ON mailbox_connections TO {READONLY}"
    )


def downgrade() -> None:
    op.drop_table("mailbox_connections")
