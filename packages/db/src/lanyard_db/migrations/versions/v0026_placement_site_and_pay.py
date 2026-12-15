"""Site and pay on placements (SPEC-38).

A client's policy may require the contract's site and pay to match the agency's record
(Harbour Health does). `placements.location` existed but nothing set it, and there was no pay,
so the agent could only ask a reviewer every time. Now:

- `placements.pay_amount`, `pay_currency`, `pay_period`: the agreed pay, all three or none.
  Pay is sensitive (PRD F24): it is never sent to Slack and never logged unmasked.
- `api_people_placements` gains `location` and the pay columns as its last columns (CREATE OR
  REPLACE keeps the grants), so the People screen can show and edit them.

The workflow role already has table-wide rights on `placements`.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | None = None
depends_on: str | None = None

PERIODS = ("hour", "day", "month", "year")

VIEW_0018 = """
    SELECT p.tenant_id, p.id AS placement_id, p.external_ref, p.candidate_id, p.client_id,
           cl.name AS client_name, p.role, p.contract_type, p.country, p.start_date,
           p.end_date, p.status, p.previous_placement_id, p.created_at
      FROM placements p
      JOIN clients cl ON cl.tenant_id = p.tenant_id AND cl.id = p.client_id
     WHERE app.can_see_client(p.client_id)
"""

VIEW_0026 = """
    SELECT p.tenant_id, p.id AS placement_id, p.external_ref, p.candidate_id, p.client_id,
           cl.name AS client_name, p.role, p.contract_type, p.country, p.start_date,
           p.end_date, p.status, p.previous_placement_id, p.created_at,
           p.location, p.pay_amount, p.pay_currency, p.pay_period
      FROM placements p
      JOIN clients cl ON cl.tenant_id = p.tenant_id AND cl.id = p.client_id
     WHERE app.can_see_client(p.client_id)
"""


def upgrade() -> None:
    op.execute(
        "ALTER TABLE placements ADD COLUMN pay_amount numeric(14, 2), "
        "ADD COLUMN pay_currency char(3), ADD COLUMN pay_period text"
    )
    periods = ", ".join(f"'{p}'" for p in PERIODS)
    op.execute(
        f"ALTER TABLE placements ADD CONSTRAINT ck_placements_pay_period "
        f"CHECK (pay_period IS NULL OR pay_period IN ({periods}))"
    )
    op.execute(
        "ALTER TABLE placements ADD CONSTRAINT ck_placements_pay_complete CHECK ("
        "(pay_amount IS NULL AND pay_currency IS NULL AND pay_period IS NULL) OR "
        "(pay_amount IS NOT NULL AND pay_amount > 0 AND pay_currency IS NOT NULL "
        "AND pay_currency ~ '^[A-Z]{3}$' AND pay_period IS NOT NULL))"
    )
    op.execute(
        f"CREATE OR REPLACE VIEW api_people_placements WITH (security_barrier) AS {VIEW_0026}"
    )


def downgrade() -> None:
    op.execute("DROP VIEW api_people_placements")
    op.execute(f"CREATE VIEW api_people_placements WITH (security_barrier) AS {VIEW_0018}")
    op.execute("GRANT SELECT ON api_people_placements TO lanyard_api")
    op.execute("ALTER TABLE placements DROP CONSTRAINT ck_placements_pay_complete")
    op.execute("ALTER TABLE placements DROP CONSTRAINT ck_placements_pay_period")
    op.execute(
        "ALTER TABLE placements DROP COLUMN pay_period, DROP COLUMN pay_currency, "
        "DROP COLUMN pay_amount"
    )
