"""Intake and workflow additions for phase 1 (SPEC-06, SPEC-07, SPEC-09).

- `inbound_emails.rate_limited`: a sender over its rate limit is stored for triage, and no scan
  work is created (SPEC-06 R06-7).
- `inbound_emails.ignored_parts`: inline images under the size floor (logos, signatures,
  tracking pixels) are recorded as ignored instead of being scanned (SPEC-06 R06-5).
- One open case per placement, enforced by a partial unique index, so two uploads matched to
  the same placement at the same moment can never open two cases (SPEC-09 R09-1).
- The workflow may insert `upload_files` rows: archive members are unpacked by the scan worker,
  which has no database, so the workflow records them when the upload settles (SPEC-07 R07-2).
- `api_placements`: the placements a user may see, for checking a manual upload's placement
  (SPEC-06 R06-8) and, later, for choosing a placement in triage (SPEC-17).

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None

READER = "lanyard_reader"
API = "lanyard_api"
WORKFLOW = "lanyard_workflow"

API_PLACEMENTS = """
    SELECT p.tenant_id,
           p.id AS placement_id,
           p.external_ref,
           p.client_id,
           cl.name AS client_name,
           p.candidate_id,
           cand.full_name AS candidate_name,
           p.role,
           p.contract_type,
           p.country,
           p.start_date,
           p.end_date,
           p.status
      FROM placements p
      JOIN clients cl ON cl.tenant_id = p.tenant_id AND cl.id = p.client_id
      JOIN candidates cand ON cand.id = p.candidate_id
     WHERE app.can_see_client(p.client_id)
"""


def upgrade() -> None:
    op.add_column(
        "inbound_emails",
        sa.Column(
            "rate_limited",
            sa.Boolean,
            nullable=False,
            server_default="false",
            comment="Sender over its rate limit: stored for triage, no scan work created",
        ),
    )
    op.add_column(
        "inbound_emails",
        sa.Column(
            "ignored_parts",
            pg.JSONB,
            nullable=False,
            server_default="[]",
            comment="Inline images below the size floor (logos, signatures), not scanned",
        ),
    )
    op.create_index(
        "uq_cases_open_placement",
        "cases",
        ["placement_id"],
        unique=True,
        postgresql_where=sa.text("placement_id IS NOT NULL AND state <> 'closed'"),
    )
    op.execute(f"GRANT INSERT ON upload_files TO {WORKFLOW}")

    op.execute(f"CREATE VIEW api_placements WITH (security_barrier) AS {API_PLACEMENTS}")
    op.execute(f"ALTER VIEW api_placements OWNER TO {READER}")
    op.execute(f"GRANT SELECT ON api_placements TO {API}")


def downgrade() -> None:
    op.execute("DROP VIEW api_placements")
    op.execute(f"REVOKE INSERT ON upload_files FROM {WORKFLOW}")
    op.drop_index("uq_cases_open_placement", table_name="cases")
    op.drop_column("inbound_emails", "ignored_parts")
    op.drop_column("inbound_emails", "rate_limited")
