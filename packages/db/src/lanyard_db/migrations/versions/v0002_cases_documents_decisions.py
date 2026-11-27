"""Candidates, placements, cases and their history, intake records, documents, extractions,
agent runs, decisions, reviews and roster batches.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import (
    check_in,
    client_fk,
    created_at,
    tenant_id,
    updated_at,
    uuid_pk,
)
from sqlalchemy.dialects import postgresql as pg

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None

UUID = pg.UUID(as_uuid=True)
TS = sa.TIMESTAMP(timezone=True)

COUNTRIES = ("LK", "GB")
CONTRACT_TYPES = ("contractor", "fixed_term", "permanent")
PLACEMENT_STATUSES = ("active", "ready", "started", "completed", "withdrawn")
CASE_STATES = (
    "received",
    "checking",
    "waiting_on_candidate",
    "needs_review",
    "client_signoff",
    "ready",
    "closed",
)
ROUTES = ("ready", "waiting_on_candidate", "needs_review", "client_signoff")
PRIORITIES = ("urgent", "normal")
LANES = ("urgent", "normal", "bulk")
AUTH_RESULTS = ("pass", "fail", "softfail", "neutral", "none", "temperror", "permerror")
UPLOAD_PURPOSES = ("case", "policy")
FILE_SOURCES = (
    "attachment",
    "inline_image",
    "archive_member",
    "forwarded_attachment",
    "manual_upload",
)
FAILURE_REASONS = (
    "infected",
    "encrypted",
    "unsupported",
    "too_large",
    "corrupt",
    "macro",
    "active_content",
    "archive_limit",
    "rejected_at_intake",
)
SCAN_STATUSES = ("pending", "passed", "failed")
DOCUMENT_TYPES = (
    "passport",
    "nic",
    "brp",
    "share_code_result",
    "right_to_work_evidence",
    "degree_certificate",
    "police_clearance",
    "signed_nda",
    "background_check_consent",
    "bank_details",
    "offer_contract",
    "emergency_contact",
    "joiner_roster",
    "unknown",
)
RTW_METHODS = ("online_share_code", "manual_document", "employer_checking_service")
RTW_RESULTS = ("permitted", "permitted_time_limited", "not_permitted")
BATCH_STATUSES = ("processing", "completed", "failed")
BATCH_ROW_STATUSES = ("case_created", "merged_duplicate", "flagged", "invalid")

CASE_ID_PATTERN = "^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$"


def _case_fk(nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(
        "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=nullable
    )


def upgrade() -> None:
    # ------------------------------------------------------------------ people and placements
    op.create_table(
        "candidates",
        uuid_pk(),
        tenant_id(),
        sa.Column("external_ref", sa.Text, nullable=False, comment="The agency's candidate ID"),
        sa.Column("full_name", sa.Text, nullable=False),
        sa.Column("email", sa.Text),
        sa.Column("phone", sa.Text),
        sa.Column("nic_ciphertext", sa.LargeBinary, comment="AES-256-GCM, key from secrets"),
        sa.Column("nic_hmac", sa.LargeBinary, comment="Keyed hash for exact matching"),
        sa.Column("passport_ciphertext", sa.LargeBinary),
        sa.Column("passport_hmac", sa.LargeBinary),
        created_at(),
        updated_at(),
        sa.UniqueConstraint("tenant_id", "external_ref", name="uq_candidates_external_ref"),
        sa.CheckConstraint(
            "(nic_ciphertext IS NULL) = (nic_hmac IS NULL)", name="ck_candidates_nic_pair"
        ),
        sa.CheckConstraint(
            "(passport_ciphertext IS NULL) = (passport_hmac IS NULL)",
            name="ck_candidates_passport_pair",
        ),
        comment="People being placed. Identity numbers are stored encrypted with a keyed hash.",
    )
    op.create_index("ix_candidates_email", "candidates", ["tenant_id", sa.text("lower(email)")])
    op.create_index(
        "uq_candidates_nic_hmac",
        "candidates",
        ["tenant_id", "nic_hmac"],
        unique=True,
        postgresql_where=sa.text("nic_hmac IS NOT NULL"),
    )
    op.create_index(
        "uq_candidates_passport_hmac",
        "candidates",
        ["tenant_id", "passport_hmac"],
        unique=True,
        postgresql_where=sa.text("passport_hmac IS NOT NULL"),
    )

    op.create_table(
        "placements",
        uuid_pk(),
        tenant_id(),
        sa.Column("external_ref", sa.Text, nullable=False, comment="The agency's placement ID"),
        sa.Column(
            "candidate_id",
            UUID,
            sa.ForeignKey("candidates.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("contract_type", sa.Text, nullable=False),
        sa.Column("country", sa.Text, nullable=False),
        sa.Column("location", sa.Text),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date),
        sa.Column("status", sa.Text, nullable=False, server_default="active"),
        sa.Column("record", pg.JSONB, comment="Final CaseRecord, written by save_record"),
        created_at(),
        updated_at(),
        client_fk(),
        sa.UniqueConstraint("tenant_id", "external_ref", name="uq_placements_external_ref"),
        check_in("ck_placements_contract_type", "contract_type", CONTRACT_TYPES),
        check_in("ck_placements_country", "country", COUNTRIES),
        check_in("ck_placements_status", "status", PLACEMENT_STATUSES),
        sa.CheckConstraint(
            "end_date IS NULL OR end_date >= start_date", name="ck_placements_dates"
        ),
        comment="One candidate at one client for one role and start date (REVIEW C13).",
    )
    op.create_index("ix_placements_candidate", "placements", ["candidate_id"])
    op.create_index(
        "ix_placements_client_start", "placements", ["tenant_id", "client_id", "start_date"]
    )

    # ------------------------------------------------------------------------------- cases
    op.create_table(
        "case_counters",
        tenant_id(),
        sa.Column("year", sa.Integer, nullable=False),
        sa.Column("last_value", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "year"),
        comment="Per-tenant, per-year counter behind case references such as TB-2026-0142.",
    )
    op.execute(
        """
        CREATE FUNCTION next_case_id(p_tenant text, p_year integer DEFAULT NULL)
        RETURNS text
        LANGUAGE sql
        VOLATILE
        AS $$
            WITH bumped AS (
                INSERT INTO case_counters AS c (tenant_id, year, last_value)
                VALUES (p_tenant, COALESCE(p_year, EXTRACT(YEAR FROM now())::int), 1)
                ON CONFLICT (tenant_id, year)
                DO UPDATE SET last_value = c.last_value + 1
                RETURNING year, last_value
            )
            SELECT t.case_prefix || '-' || b.year || '-' || lpad(b.last_value::text, 4, '0')
            FROM bumped b JOIN tenants t ON t.id = p_tenant
        $$
        """
    )
    op.execute(
        "COMMENT ON FUNCTION next_case_id(text, integer) IS "
        "'Allocates the next case reference, for example TB-2026-0142.'"
    )

    op.create_table(
        "cases",
        sa.Column("id", sa.Text, primary_key=True, comment="Case reference, e.g. TB-2026-0142"),
        tenant_id(),
        sa.Column("client_id", sa.Text, comment="Null while the case is in triage"),
        sa.Column("placement_id", UUID, sa.ForeignKey("placements.id", ondelete="RESTRICT")),
        sa.Column("candidate_id", UUID, sa.ForeignKey("candidates.id", ondelete="RESTRICT")),
        sa.Column("state", sa.Text, nullable=False, server_default="received"),
        sa.Column("version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("priority", sa.Text, nullable=False, server_default="normal"),
        sa.Column("lane", sa.Text, nullable=False, server_default="normal"),
        sa.Column("start_date", sa.Date, comment="Copied from the placement for urgency order"),
        sa.Column("triage", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("degraded", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("security_flag", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("rule_set_version", sa.Integer, comment="Rule set the case started under"),
        sa.Column("settings_version", sa.Integer),
        sa.Column("review_due_at", TS),
        sa.Column("closed_reason", sa.Text),
        created_at(),
        updated_at(),
        sa.Column("closed_at", TS),
        client_fk(),
        sa.CheckConstraint(f"id ~ '{CASE_ID_PATTERN}'", name="ck_cases_id"),
        check_in("ck_cases_state", "state", CASE_STATES),
        check_in("ck_cases_priority", "priority", PRIORITIES),
        check_in("ck_cases_lane", "lane", LANES),
        sa.CheckConstraint("version >= 0", name="ck_cases_version"),
        sa.CheckConstraint("triage OR client_id IS NOT NULL", name="ck_cases_client_unless_triage"),
        sa.CheckConstraint(
            "(state = 'closed') = (closed_at IS NOT NULL)", name="ck_cases_closed_at"
        ),
        comment="One case per placement: the working file the workflow moves through 7 states.",
    )
    op.create_index("ix_cases_inbox", "cases", ["tenant_id", "state", "priority", "start_date"])
    op.create_index("ix_cases_client", "cases", ["tenant_id", "client_id"])
    op.create_index("ix_cases_placement", "cases", ["placement_id"])

    op.create_table(
        "case_events",
        tenant_id(),
        _case_fk(),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("actor", sa.Text, nullable=False, comment="'system', 'candidate' or a user ID"),
        sa.Column("state", sa.Text, comment="The case state after the event"),
        created_at(),
        sa.PrimaryKeyConstraint("case_id", "seq"),
        sa.CheckConstraint("seq >= 1", name="ck_case_events_seq"),
        check_in("ck_case_events_state", "state", CASE_STATES, nullable=True),
        comment="Append-only history of everything that happened to a case.",
    )

    # ----------------------------------------------------------------------------- intake
    op.create_table(
        "inbound_emails",
        uuid_pk(),
        tenant_id(),
        sa.Column("message_id", sa.Text, nullable=False),
        sa.Column("in_reply_to", sa.Text),
        sa.Column("references", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("provider_thread_id", sa.Text),
        sa.Column("from_address", sa.Text, nullable=False),
        sa.Column("to_addresses", pg.ARRAY(sa.Text), nullable=False),
        sa.Column("cc_addresses", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("subject", sa.Text, nullable=False, server_default=""),
        sa.Column(
            "body_text", sa.Text, nullable=False, comment="Untrusted data, never instructions"
        ),
        sa.Column("received_at", TS, nullable=False),
        sa.Column("spf", sa.Text, nullable=False),
        sa.Column("dkim", sa.Text, nullable=False),
        sa.Column("links_found", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("is_forward", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("forwarded_from", sa.Text),
        created_at(),
        sa.UniqueConstraint("tenant_id", "message_id", name="uq_inbound_emails_message_id"),
        check_in("ck_inbound_emails_spf", "spf", AUTH_RESULTS),
        check_in("ck_inbound_emails_dkim", "dkim", AUTH_RESULTS),
        sa.CheckConstraint(
            "forwarded_from IS NULL OR is_forward", name="ck_inbound_emails_forward"
        ),
        comment="The InboundEmail contract; deduplicated by Message-ID (REVIEW G01).",
    )
    op.create_index(
        "ix_inbound_emails_thread", "inbound_emails", ["tenant_id", "provider_thread_id"]
    )

    op.create_table(
        "uploads",
        uuid_pk(),
        tenant_id(),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("knowledge_scope", sa.Text, comment="For policy uploads: a client or 'shared'"),
        sa.Column(
            "inbound_email_id", UUID, sa.ForeignKey("inbound_emails.id", ondelete="RESTRICT")
        ),
        sa.Column("case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="SET NULL")),
        sa.Column("placement_id", UUID, sa.ForeignKey("placements.id", ondelete="SET NULL")),
        sa.Column("uploaded_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("expected_file_count", sa.Integer, nullable=False),
        created_at(),
        sa.Column("settled_at", TS, comment="When case.files_ready was handled"),
        check_in("ck_uploads_purpose", "purpose", UPLOAD_PURPOSES),
        sa.CheckConstraint(
            "(purpose = 'policy') = (knowledge_scope IS NOT NULL)", name="ck_uploads_scope"
        ),
        sa.CheckConstraint("expected_file_count >= 0", name="ck_uploads_file_count"),
        comment="One upload per email or manual upload.",
    )
    op.create_index("ix_uploads_case", "uploads", ["case_id"])
    op.create_index("ix_uploads_email", "uploads", ["inbound_email_id"])

    op.create_table(
        "upload_files",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "upload_id", UUID, sa.ForeignKey("uploads.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("filename", sa.Text, nullable=False),
        sa.Column("declared_type", sa.Text, nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("parent_file_id", UUID, sa.ForeignKey("upload_files.id", ondelete="CASCADE")),
        sa.Column("quarantine_key", sa.Text, comment="Null when refused at intake"),
        sa.Column("intake_rejection_reason", sa.Text),
        sa.Column("scan_status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("scan_failure_reason", sa.Text),
        sa.Column("clean_key", sa.Text),
        sa.Column("true_type", sa.Text),
        sa.Column("page_count", sa.Integer),
        sa.Column("image_quality", pg.JSONB),
        sa.Column("name_mismatch", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("scanned_at", TS),
        created_at(),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_upload_files_sha256"),
        sa.CheckConstraint("size >= 0", name="ck_upload_files_size"),
        check_in("ck_upload_files_source", "source", FILE_SOURCES),
        sa.CheckConstraint(
            "(source = 'archive_member') = (parent_file_id IS NOT NULL)",
            name="ck_upload_files_parent",
        ),
        check_in(
            "ck_upload_files_rejection", "intake_rejection_reason", FAILURE_REASONS, nullable=True
        ),
        check_in("ck_upload_files_scan_status", "scan_status", SCAN_STATUSES),
        check_in(
            "ck_upload_files_scan_failure", "scan_failure_reason", FAILURE_REASONS, nullable=True
        ),
        sa.CheckConstraint(
            "(scan_status = 'failed') = (scan_failure_reason IS NOT NULL)",
            name="ck_upload_files_failure_reason",
        ),
        sa.CheckConstraint(
            "scan_status <> 'passed' OR clean_key IS NOT NULL", name="ck_upload_files_clean_key"
        ),
        comment="One row per file, with the scan verdict once case.files_ready arrives.",
    )
    op.create_index("ix_upload_files_upload", "upload_files", ["upload_id"])
    op.create_index("ix_upload_files_sha256", "upload_files", ["tenant_id", "sha256"])

    # -------------------------------------------------------------- documents and extraction
    op.create_table(
        "documents",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column(
            "file_id", UUID, sa.ForeignKey("upload_files.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("document_type", sa.Text, nullable=False),
        sa.Column("pages", pg.ARRAY(sa.Integer), nullable=False),
        sa.Column("scan_status", sa.Text, nullable=False, server_default="passed"),
        sa.Column("clean_key", sa.Text, nullable=False),
        sa.Column("quality_notes", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        created_at(),
        sa.Column("deleted_at", TS, comment="Set by retention; the file is gone"),
        check_in("ck_documents_type", "document_type", DOCUMENT_TYPES),
        check_in("ck_documents_scan_status", "scan_status", ("passed",)),
        sa.CheckConstraint("cardinality(pages) >= 1", name="ck_documents_pages"),
        comment="A document on a case: a passed file, or one document split out of it.",
    )
    op.create_index("ix_documents_case", "documents", ["case_id"])

    op.create_table(
        "extractions",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "document_id", UUID, sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
        ),
        _case_fk(),
        sa.Column("run_id", UUID, comment="The agent run that read it"),
        sa.Column("schema_version", sa.Integer, nullable=False),
        sa.Column("data", pg.JSONB, nullable=False, comment="Extraction (contracts)"),
        sa.Column("confidence", sa.Numeric(4, 3), comment="Lowest field confidence"),
        created_at(),
        sa.Column("superseded_at", TS, comment="Set when the document is read again"),
        sa.CheckConstraint(
            "confidence IS NULL OR confidence BETWEEN 0 AND 1", name="ck_extractions_confidence"
        ),
    )
    op.create_index("ix_extractions_document", "extractions", ["document_id"])
    op.create_index("ix_extractions_case", "extractions", ["case_id"])

    # ---------------------------------------------------------------- runs and decisions
    op.create_table(
        "agent_runs",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column("case_version", sa.Integer, nullable=False),
        sa.Column("started_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("ended_at", TS),
        sa.Column("model_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tool_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tokens_in", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer),
        sa.Column("degraded", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("budget_hit", sa.Text, comment="Which budget ended the run, if any"),
        sa.Column("outcome", sa.Text),
        sa.Column(
            "versions", pg.JSONB, nullable=False, server_default="{}", comment="VersionsUsed"
        ),
        sa.Column("trace_id", sa.Text),
        comment="One row per agent run: calls, tokens, cost and versions (REVIEW G25).",
    )
    op.create_index("ix_agent_runs_case", "agent_runs", ["case_id", "started_at"])

    op.create_table(
        "decisions",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column("run_id", UUID, sa.ForeignKey("agent_runs.id", ondelete="SET NULL")),
        sa.Column("case_version", sa.Integer, nullable=False),
        sa.Column("proposed", pg.JSONB, comment="ProposedRoute, or null for a person's decision"),
        sa.Column("proposed_route", sa.Text),
        sa.Column("final_route", sa.Text, nullable=False),
        sa.Column(
            "conditions",
            pg.JSONB,
            nullable=False,
            server_default="[]",
            comment="Gate conditions that changed the route",
        ),
        sa.Column("reasons", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("items", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("versions", pg.JSONB, nullable=False, server_default="{}"),
        created_at(),
        check_in("ck_decisions_proposed_route", "proposed_route", ROUTES, nullable=True),
        check_in("ck_decisions_final_route", "final_route", ROUTES),
        comment="Each proposal and what the gate did with it.",
    )
    op.create_index("ix_decisions_case", "decisions", ["case_id", "created_at"])

    op.create_table(
        "reviews",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column(
            "reviewer_id", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("case_version", sa.Integer, nullable=False),
        sa.Column("decision_kind", sa.Text, nullable=False),
        sa.Column("decision", pg.JSONB, nullable=False, comment="ReviewDecision (contracts)"),
        sa.Column("reason_codes", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        created_at(),
        comment="Human decisions on a case.",
    )
    op.create_index("ix_reviews_case", "reviews", ["case_id"])

    op.create_table(
        "rtw_checks",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column("method", sa.Text, nullable=False),
        sa.Column("checked_at", TS, nullable=False),
        sa.Column("result", sa.Text, nullable=False),
        sa.Column("reference", sa.Text, nullable=False),
        sa.Column("follow_up_date", sa.Date),
        sa.Column(
            "checked_by", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        created_at(),
        check_in("ck_rtw_checks_method", "method", RTW_METHODS),
        check_in("ck_rtw_checks_result", "result", RTW_RESULTS),
        sa.CheckConstraint(
            "result <> 'permitted_time_limited' OR follow_up_date IS NOT NULL",
            name="ck_rtw_checks_follow_up",
        ),
        comment="UK right-to-work checks recorded by a coordinator; Lanyard never performs them.",
    )
    op.create_index("ix_rtw_checks_case", "rtw_checks", ["case_id"])

    op.create_table(
        "field_corrections",
        uuid_pk(),
        tenant_id(),
        _case_fk(),
        sa.Column(
            "extraction_id",
            UUID,
            sa.ForeignKey("extractions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field_path", sa.Text, nullable=False),
        sa.Column("old_value", pg.JSONB),
        sa.Column("new_value", pg.JSONB),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column(
            "corrected_by", UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        created_at(),
        comment="Values a coordinator corrected, with the old and new value (REVIEW G22).",
    )
    op.create_index("ix_field_corrections_case", "field_corrections", ["case_id"])

    # ------------------------------------------------------------------------------ batches
    op.create_table(
        "batches",
        uuid_pk(),
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("upload_id", UUID, sa.ForeignKey("uploads.id", ondelete="RESTRICT")),
        sa.Column("file_id", UUID, sa.ForeignKey("upload_files.id", ondelete="RESTRICT")),
        sa.Column("row_count", sa.Integer, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="processing"),
        created_at(),
        sa.Column("completed_at", TS),
        client_fk(),
        check_in("ck_batches_status", "status", BATCH_STATUSES),
        sa.CheckConstraint("row_count >= 0", name="ck_batches_row_count"),
        comment="Roster imports (Act 3).",
    )

    op.create_table(
        "batch_rows",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "batch_id", UUID, sa.ForeignKey("batches.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("row_number", sa.Integer, nullable=False),
        sa.Column("status", sa.Text, nullable=False),
        sa.Column("errors", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="SET NULL")),
        sa.Column("merged_into_row", sa.Integer),
        created_at(),
        sa.UniqueConstraint("batch_id", "row_number", name="uq_batch_rows_row"),
        check_in("ck_batch_rows_status", "status", BATCH_ROW_STATUSES),
        sa.CheckConstraint("row_number >= 1", name="ck_batch_rows_row_number"),
        sa.CheckConstraint(
            "(status = 'merged_duplicate') = (merged_into_row IS NOT NULL)",
            name="ck_batch_rows_merged",
        ),
        comment="One row per roster row and what became of it (SPEC-19).",
    )


def downgrade() -> None:
    for table in (
        "batch_rows",
        "batches",
        "field_corrections",
        "rtw_checks",
        "reviews",
        "decisions",
        "agent_runs",
        "extractions",
        "documents",
        "upload_files",
        "uploads",
        "inbound_emails",
        "case_events",
        "cases",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION next_case_id(text, integer)")
    for table in ("case_counters", "placements", "candidates"):
        op.drop_table(table)
