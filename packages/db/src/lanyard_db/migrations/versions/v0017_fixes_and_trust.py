"""Fixes and sender trust (SPEC-30, ADR-0047).

- `approvals.status` gains `superseded`: a newer draft of the same request (same case and email
  purpose) replaced a pending one. A superseded approval was never decided by a person, so
  `ck_approvals_decided_by` allows it without an approver. The duplicates already waiting are
  cleaned once: per case and purpose, only the newest pending document request stays.
- `inbound_emails.auth_domain`: the `From` organisational domain when DKIM or SPF passed aligned
  to it (DMARC relaxed alignment), written by the API's intake. Null means the sender could not
  be verified, and the email may not match a case by its sender address.
- `tools` mirrors how the registry decides enablement, so the admin screen can show the
  effective state per client: `always_on`, `terminal`, `locked` (the agent cannot work without
  it; no switch) and `enabled_for` (the code-level client cap, null for every client). The
  workers write them at start (`sync_tools`).

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | None = None
depends_on: str | None = None

OLD_STATUSES = ("pending", "approved", "edited", "rejected", "sent")
NEW_STATUSES = (*OLD_STATUSES, "superseded")


# Older pending copies of the same request (same case and purpose), as the gate now does.
SUPERSEDE_DUPLICATES = """
    UPDATE approvals a SET status = 'superseded', decided_at = now(), approver_id = NULL
      FROM (SELECT id, row_number() OVER (PARTITION BY tenant_id, case_id, email_purpose
                                          ORDER BY created_at DESC, id DESC) AS n
              FROM approvals
             WHERE status = 'pending'
               AND email_purpose IN ('candidate_request', 'resend_request')) older
     WHERE a.id = older.id AND older.n > 1
"""


def _in(values: tuple[str, ...]) -> str:
    return "status IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_approvals_status", "approvals", type_="check")
    op.create_check_constraint("ck_approvals_status", "approvals", _in(NEW_STATUSES))
    op.drop_constraint("ck_approvals_decided_by", "approvals", type_="check")
    op.create_check_constraint(
        "ck_approvals_decided_by",
        "approvals",
        "status IN ('pending', 'superseded') OR approver_id IS NOT NULL",
    )
    op.execute(SUPERSEDE_DUPLICATES)

    op.add_column(
        "inbound_emails",
        sa.Column(
            "auth_domain",
            sa.Text,
            comment="From's organisational domain when DKIM or SPF passed aligned; else null.",
        ),
    )
    op.create_check_constraint(
        "ck_inbound_emails_auth_domain",
        "inbound_emails",
        "auth_domain IS NULL OR length(auth_domain) <= 253",
    )

    op.add_column(
        "tools", sa.Column("always_on", sa.Boolean, nullable=False, server_default="true")
    )
    op.add_column(
        "tools", sa.Column("terminal", sa.Boolean, nullable=False, server_default="false")
    )
    op.add_column("tools", sa.Column("locked", sa.Boolean, nullable=False, server_default="false"))
    op.add_column(
        "tools",
        sa.Column(
            "enabled_for",
            pg.ARRAY(sa.Text),
            comment="Clients the tool may ever run for; null means every client.",
        ),
    )


def downgrade() -> None:
    op.drop_column("tools", "enabled_for")
    op.drop_column("tools", "locked")
    op.drop_column("tools", "terminal")
    op.drop_column("tools", "always_on")
    op.drop_constraint("ck_inbound_emails_auth_domain", "inbound_emails", type_="check")
    op.drop_column("inbound_emails", "auth_domain")
    # A superseded request was never decided and never ran; the older schema cannot hold it.
    op.execute("DELETE FROM approvals WHERE status = 'superseded'")
    op.drop_constraint("ck_approvals_decided_by", "approvals", type_="check")
    op.create_check_constraint(
        "ck_approvals_decided_by", "approvals", "status = 'pending' OR approver_id IS NOT NULL"
    )
    op.drop_constraint("ck_approvals_status", "approvals", type_="check")
    op.create_check_constraint("ck_approvals_status", "approvals", _in(OLD_STATUSES))
