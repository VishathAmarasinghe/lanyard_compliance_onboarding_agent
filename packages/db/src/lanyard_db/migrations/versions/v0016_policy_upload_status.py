"""A policy upload's outcome is recorded on its file row (SPEC-12 decisions log, 2026-11-29).

Until now only the workflow wrote scan verdicts on `upload_files`, and only for case uploads. A
policy file the scan refused (or one ingestion could not read before registering a version) kept
`scan_status = 'pending'`, so the knowledge screen showed it as scanning forever.

The ingestion worker now records each policy file's verdict, in the consumer's transaction, and
the reason it could not ingest a file that passed: `ingest_failure_reason`, internal detail for
staff (for example "document control block has no version"). Least privilege:

- a column grant: only the scan-result columns and the new one, never the file's identity,
  source or keys of other uploads;
- a restrictive policy: only rows of policy uploads, so the worker can never touch a case
  upload's files.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | None = None
depends_on: str | None = None

INGESTION = "lanyard_ingestion"
COLUMNS = (
    "scan_status, scan_failure_reason, clean_key, true_type, page_count, name_mismatch, "
    "scanned_at, ingest_failure_reason"
)

# Only rows of policy uploads; the role name is spelled out, so this is a constant statement.
POLICY_ONLY = (
    "CREATE POLICY ingestion_policy_files ON upload_files AS RESTRICTIVE FOR UPDATE "
    "TO lanyard_ingestion "
    "USING (EXISTS (SELECT 1 FROM uploads u "
    "WHERE u.id = upload_files.upload_id AND u.purpose = 'policy'))"
)


def upgrade() -> None:
    op.add_column(
        "upload_files",
        sa.Column(
            "ingest_failure_reason",
            sa.Text,
            comment="Policy files only: why ingestion refused a file that passed the scan.",
        ),
    )
    op.create_check_constraint(
        "ck_upload_files_ingest_failure_length",
        "upload_files",
        "ingest_failure_reason IS NULL OR length(ingest_failure_reason) <= 500",
    )
    op.execute(f"GRANT UPDATE ({COLUMNS}) ON upload_files TO {INGESTION}")
    op.execute(POLICY_ONLY)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS ingestion_policy_files ON upload_files")
    op.execute(f"REVOKE UPDATE ({COLUMNS}) ON upload_files FROM {INGESTION}")
    op.drop_constraint("ck_upload_files_ingest_failure_length", "upload_files", type_="check")
    op.drop_column("upload_files", "ingest_failure_reason")
