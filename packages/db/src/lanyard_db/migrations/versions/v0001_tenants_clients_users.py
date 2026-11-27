"""Tenants, clients and their settings, rule sets, email templates, users and sessions.

Revision ID: 0001
Revises:
Create Date: 2026-11-27
"""

from __future__ import annotations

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

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None

SLUG = "^[a-z][a-z0-9_-]{0,62}$"
COUNTRIES = ("LK", "GB")
CONTRACT_TYPES = ("contractor", "fixed_term", "permanent")
RULE_LAYERS = ("country", "agency", "client")
USER_ROLES = ("coordinator", "compliance_lead", "admin")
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
EMAIL_PURPOSES = (
    "candidate_request",
    "reminder",
    "resend_request",
    "welcome",
    "signoff_request",
    "client_handoff",
)


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("case_prefix", sa.Text, nullable=False, unique=True),
        created_at(),
        sa.CheckConstraint(f"id ~ '{SLUG}'", name="ck_tenants_id_slug"),
        sa.CheckConstraint("case_prefix ~ '^[A-Z]{2,6}$'", name="ck_tenants_case_prefix"),
        comment="Agencies. TalentBridge is the only one in the demo; ready for more.",
    )

    op.create_table(
        "clients",
        tenant_id(),
        sa.Column("id", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("country", sa.Text, nullable=False),
        sa.Column("auto_approval", sa.Boolean, nullable=False),
        sa.Column("automation_enabled", sa.Boolean, nullable=False),
        sa.Column("settings", pg.JSONB, nullable=False, comment="ClientSettings (contracts)"),
        sa.Column("settings_version", sa.Integer, nullable=False),
        created_at(),
        updated_at(),
        sa.PrimaryKeyConstraint("tenant_id", "id"),
        sa.CheckConstraint(f"id ~ '{SLUG}' AND id <> 'shared'", name="ck_clients_id_slug"),
        check_in("ck_clients_country", "country", COUNTRIES),
        sa.CheckConstraint("settings_version >= 1", name="ck_clients_settings_version"),
        comment="Clients and their current settings. 'shared' is reserved for shared rules.",
    )

    op.create_table(
        "client_settings_versions",
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("settings", pg.JSONB, nullable=False),
        sa.Column("effective_from", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("source", sa.Text, nullable=False, comment="File path or 'admin:<user id>'"),
        created_at(),
        sa.PrimaryKeyConstraint("tenant_id", "client_id", "version"),
        client_fk(),
        comment="Every saved version of a client's settings; cases record the one they used.",
    )

    op.create_table(
        "rule_sets",
        uuid_pk(),
        tenant_id(),
        sa.Column("scope", sa.Text, nullable=False, comment="Client ID, or 'shared'"),
        sa.Column("layer", sa.Text, nullable=False),
        sa.Column("country", sa.Text),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("effective_date", sa.Date, nullable=False),
        sa.Column("content_sha256", sa.Text, nullable=False),
        created_at(),
        sa.UniqueConstraint(
            "tenant_id",
            "scope",
            "layer",
            "country",
            "version",
            name="uq_rule_sets_version",
            postgresql_nulls_not_distinct=True,
        ),
        check_in("ck_rule_sets_layer", "layer", RULE_LAYERS),
        check_in("ck_rule_sets_country", "country", COUNTRIES, nullable=True),
        sa.CheckConstraint(
            "(layer = 'client') = (scope <> 'shared')", name="ck_rule_sets_layer_scope"
        ),
        sa.CheckConstraint(
            "(layer = 'country') = (country IS NOT NULL)", name="ck_rule_sets_country_layer"
        ),
        sa.CheckConstraint("version >= 1", name="ck_rule_sets_version"),
        comment="Versioned required items for one layer: a country, the agency or a client.",
    )

    op.create_table(
        "requirements",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "rule_set_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("rule_sets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("requirement_id", sa.Text, nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("document_type", sa.Text, nullable=False),
        sa.Column("contract_types", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("conditions", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("required_checks", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("coordinator_verification", sa.Boolean, nullable=False, server_default="false"),
        sa.UniqueConstraint("rule_set_id", "requirement_id", name="uq_requirements_id"),
        check_in("ck_requirements_document_type", "document_type", DOCUMENT_TYPES),
        sa.CheckConstraint(
            "contract_types <@ ARRAY['contractor', 'fixed_term', 'permanent']",
            name="ck_requirements_contract_types",
        ),
    )

    op.create_table(
        "email_templates",
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("purpose", sa.Text, nullable=False),
        sa.Column("subject", sa.Text, nullable=False),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("content_sha256", sa.Text, nullable=False),
        updated_at(),
        sa.PrimaryKeyConstraint("tenant_id", "client_id", "purpose"),
        client_fk(),
        check_in("ck_email_templates_purpose", "purpose", EMAIL_PURPOSES),
        comment="Candidate and client email templates from config/clients/<id>/templates.",
    )

    op.create_table(
        "client_contacts",
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("email", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        created_at(),
        client_fk(),
        check_in("ck_client_contacts_kind", "kind", ("hiring_manager", "delivery_manager", "hr")),
        comment="People at a client who email the agency; used to match a sender to a client.",
    )
    op.create_index(
        "uq_client_contacts_email",
        "client_contacts",
        ["tenant_id", "client_id", sa.text("lower(email)")],
        unique=True,
    )

    op.create_table(
        "users",
        uuid_pk(),
        tenant_id(),
        sa.Column("email", sa.Text, nullable=False),
        sa.Column("display_name", sa.Text, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False, comment="Argon2id"),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        created_at(),
        sa.Column("last_login_at", sa.TIMESTAMP(timezone=True)),
        check_in("ck_users_role", "role", USER_ROLES),
        sa.CheckConstraint("password_hash LIKE '$argon2id$%'", name="ck_users_password_argon2id"),
        comment="Staff accounts. Client HR has no account; it uses signed links (REVIEW C09).",
    )
    op.create_index("uq_users_email", "users", ["tenant_id", sa.text("lower(email)")], unique=True)

    op.create_table(
        "sessions",
        sa.Column("id", sa.Text, primary_key=True, comment="SHA-256 of the session token"),
        tenant_id(),
        sa.Column(
            "user_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("csrf_token_hash", sa.Text, nullable=False),
        created_at(),
        sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.TIMESTAMP(timezone=True)),
        comment="Login sessions. Only token hashes are stored.",
    )
    op.create_index("ix_sessions_user", "sessions", ["user_id"])

    op.create_table(
        "user_client_assignments",
        tenant_id(),
        sa.Column(
            "user_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.Text, nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("user_id", "client_id"),
        client_fk(),
        comment="Which clients each coordinator may see (REVIEW G03, scope P1).",
    )


def downgrade() -> None:
    for table in (
        "user_client_assignments",
        "sessions",
        "users",
        "client_contacts",
        "email_templates",
        "requirements",
        "rule_sets",
        "client_settings_versions",
        "clients",
        "tenants",
    ):
        op.drop_table(table)
