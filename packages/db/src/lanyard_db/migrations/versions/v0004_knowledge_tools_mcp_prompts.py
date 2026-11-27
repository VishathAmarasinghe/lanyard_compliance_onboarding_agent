"""Knowledge registry, index versions, tool registry and enablement, MCP connections and
their per-client tool grants, and prompt releases.

Revision ID: 0004
Revises: 0003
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

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None

UUID = pg.UUID(as_uuid=True)
TS = sa.TIMESTAMP(timezone=True)

INGESTION_STATUSES = ("scanning", "ingesting", "ready", "failed")
INDEX_STATUSES = ("building", "active", "retired")
TOOL_RISKS = ("read", "code_check", "draft", "signal", "terminal", "write")
APPROVAL_MODES = ("automatic", "approval_required")
MCP_STATUSES = ("registered", "discovered", "disabled")
PROMPT_LABELS = ("staging", "production")


def upgrade() -> None:
    op.create_table(
        "index_versions",
        uuid_pk(),
        tenant_id(),
        sa.Column("scope", sa.Text, nullable=False, comment="Client ID, or 'shared'"),
        sa.Column("alias", sa.Text, nullable=False, comment="e.g. policies__lumio"),
        sa.Column("collection", sa.Text, nullable=False, unique=True),
        sa.Column("embedding_model", sa.Text, nullable=False),
        sa.Column("embedding_dimensions", sa.Integer, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="building"),
        created_at(),
        sa.Column("activated_at", TS),
        check_in("ck_index_versions_status", "status", INDEX_STATUSES),
        sa.CheckConstraint("embedding_dimensions > 0", name="ck_index_versions_dimensions"),
        comment="Versioned Qdrant collections; the alias moves to a new one in one step.",
    )
    op.create_index(
        "uq_index_versions_active_alias",
        "index_versions",
        ["tenant_id", "alias"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "knowledge_documents",
        uuid_pk(),
        tenant_id(),
        sa.Column("scope", sa.Text, nullable=False, comment="Client ID, or 'shared'"),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("version", sa.Text, nullable=False),
        sa.Column("effective_date", sa.Date, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("status", sa.Text, nullable=False, server_default="scanning"),
        sa.Column("upload_id", UUID, sa.ForeignKey("uploads.id", ondelete="SET NULL")),
        sa.Column("file_id", UUID, sa.ForeignKey("upload_files.id", ondelete="SET NULL")),
        sa.Column("clean_key", sa.Text),
        sa.Column("collection", sa.Text, comment="Collection the chunks were written to"),
        sa.Column(
            "index_version_id", UUID, sa.ForeignKey("index_versions.id", ondelete="SET NULL")
        ),
        sa.Column("chunk_count", sa.Integer),
        sa.Column("uploaded_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        created_at(),
        updated_at(),
        sa.UniqueConstraint(
            "tenant_id", "scope", "title", "version", name="uq_knowledge_documents_version"
        ),
        check_in("ck_knowledge_documents_status", "status", INGESTION_STATUSES),
        sa.CheckConstraint(
            "NOT active OR status = 'ready'", name="ck_knowledge_documents_active_ready"
        ),
        comment="Policy document versions for retrieval; only active versions are searched.",
    )

    op.create_table(
        "tools",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("version", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("risk", sa.Text, nullable=False),
        sa.Column("approval", sa.Text, nullable=False),
        sa.Column("timeout_s", sa.Numeric(6, 2), nullable=False),
        updated_at(),
        sa.CheckConstraint("name ~ '^[a-z][a-z0-9_]{0,63}$'", name="ck_tools_name"),
        check_in("ck_tools_risk", "risk", TOOL_RISKS),
        check_in("ck_tools_approval", "approval", APPROVAL_MODES),
        sa.CheckConstraint("timeout_s > 0", name="ck_tools_timeout"),
        comment="Mirror of the code tool registry (not tenant data); synced by the workers.",
    )

    op.create_table(
        "tool_enablement",
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column(
            "tool_name", sa.Text, sa.ForeignKey("tools.name", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("enabled", sa.Boolean, nullable=False),
        sa.Column("updated_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        updated_at(),
        sa.PrimaryKeyConstraint("tenant_id", "client_id", "tool_name"),
        client_fk(),
        comment="Per-client tool switches.",
    )

    op.create_table(
        "mcp_connections",
        uuid_pk(),
        tenant_id(),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("url", sa.Text, nullable=False),
        sa.Column("transport", sa.Text, nullable=False, server_default="streamable_http"),
        sa.Column("credential_ref", sa.Text, comment="Name in the secret store, never a secret"),
        sa.Column("status", sa.Text, nullable=False, server_default="registered"),
        created_at(),
        sa.Column("discovered_at", TS),
        sa.UniqueConstraint("tenant_id", "name", name="uq_mcp_connections_name"),
        check_in("ck_mcp_connections_transport", "transport", ("streamable_http",)),
        check_in("ck_mcp_connections_status", "status", MCP_STATUSES),
        sa.CheckConstraint("url ~ '^https?://'", name="ck_mcp_connections_url"),
        comment="Registered MCP servers (architecture section 19).",
    )

    op.create_table(
        "mcp_tool_grants",
        tenant_id(),
        sa.Column(
            "connection_id",
            UUID,
            sa.ForeignKey("mcp_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("tool_name", sa.Text, nullable=False),
        sa.Column("description_sha256", sa.Text, nullable=False, comment="Pinned at review"),
        sa.Column("approval", sa.Text, nullable=False, server_default="approval_required"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("reviewed_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", TS, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("connection_id", "client_id", "tool_name"),
        client_fk(),
        check_in("ck_mcp_tool_grants_approval", "approval", APPROVAL_MODES),
        sa.CheckConstraint(
            "description_sha256 ~ '^[0-9a-f]{64}$'", name="ck_mcp_tool_grants_sha256"
        ),
        comment="Allow-listed MCP tools per client; a changed description disables the tool.",
    )

    op.create_table(
        "prompt_releases",
        uuid_pk(),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("eval_run_id", sa.Text, nullable=False),
        sa.Column("released_by", sa.Text, nullable=False, comment="CI job or person"),
        sa.Column("released_at", TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("name", "version", "label", name="uq_prompt_releases_version"),
        check_in("ck_prompt_releases_label", "label", PROMPT_LABELS),
        sa.CheckConstraint("version >= 1", name="ck_prompt_releases_version"),
        comment="Prompt versions that passed the evaluation gate (not tenant data).",
    )


def downgrade() -> None:
    for table in (
        "prompt_releases",
        "mcp_tool_grants",
        "mcp_connections",
        "tool_enablement",
        "tools",
        "knowledge_documents",
        "index_versions",
    ):
        op.drop_table(table)
