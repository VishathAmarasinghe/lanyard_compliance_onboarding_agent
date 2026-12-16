"""Open MCP: any server, AI-reviewed tools, per-client switches, mapped actions (SPEC-32,
ADR-0050, ADR-0051).

- `mcp_connections`: the sign-in kind and its non-secret settings (`auth_kind`,
  `auth_config`), the secret an admin pasted, sealed (`secret_sealed`, never returned), OAuth
  tokens sealed by the workflow, the server's name and protocol, and the states the screen shows
  (`registered`, `connected`, `needs_sign_in`, `unreachable`, `disabled`). SSE joins streamable
  HTTP as a transport.
- `mcp_tools`: one row per tool a server offers: its contract (description, schemas, hints) and
  `contract_sha256`, the AI review's suggestion, and the admin's approval pinned to a contract
  hash. A changed contract turns an approved tool `changed` (off) until approved again.
- `mcp_oauth_flows`: a started sign-in (the state's hash and the sealed PKCE verifier), used once.
- `mcp_calls`: every call (who called, for which case, the outcome): the rate limit, "last used"
  and the audit.
- `tool_enablement` now holds MCP tools too, keyed by `tool_ref` (`builtin:<name>` or
  `mcp:<tool id>`): one switch per client for every tool.
- `mcp_client_tokens`: tokens for Lanyard's own read-only MCP server, issued from the app, stored
  as SHA-256 hashes; `app.mcp_token_lookup` lets the server's role check one, and a revoke is
  announced on `lanyard_mcp_tokens`.
- The old per-client grants (`mcp_tool_grants`) become switches on unapproved tools: every tool
  comes back for review under the new pin. A client's `allowed_mcp_tools` with the `mcp_ticket`
  hand-off becomes one mapped action on Ready, saved as the client's next settings version.
- The outbox carries `mcp.review.requested`.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id, updated_at, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
MCP = "lanyard_mcp"
CLIENT_ADMIN = "lanyard_client_admin"
TS = sa.TIMESTAMP(timezone=True)
UUID = pg.UUID(as_uuid=True)

OUTBOX_EVENT_TYPES = (
    "scan.requested",
    "scan.passed",
    "scan.failed",
    "case.files_ready",
    "case.review_decided",
    "case.signoff_decided",
    "case.timer_fired",
    "action.requested",
    "ingest.requested",
    "knowledge.chat.requested",
    "case.chat.requested",
    "rules.draft.requested",
)
REVIEW_EVENT = "mcp.review.requested"

CONNECTION_STATES = ("registered", "connected", "needs_sign_in", "unreachable", "disabled")
OLD_CONNECTION_STATES = ("registered", "discovered", "disabled")
TRANSPORTS = ("streamable_http", "sse")
AUTH_KINDS = ("none", "bearer", "api_key", "headers", "oauth", "secret_ref")
TOOL_STATES = ("pending", "approved", "changed", "removed", "declined")
TOOL_KINDS = ("read", "write")
TOOL_GROUPS = ("reading_the_case", "checks", "rules_and_policy", "outcome")
REVIEW_STATUSES = ("none", "pending", "done", "failed")
CALLERS = ("agent", "copilot", "action", "admin")

DELETE_CLIENT = """
    CREATE OR REPLACE FUNCTION app.delete_client(p_client text) RETURNS void
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path = public, app, pg_temp
    AS $fn$
    DECLARE
        tenant text := app.tenant_id();
        in_use text;
    BEGIN
        IF tenant IS NULL THEN
            RAISE EXCEPTION 'no tenant in this transaction' USING ERRCODE = '42501';
        END IF;
        IF NOT EXISTS (SELECT FROM clients WHERE tenant_id = tenant AND id = p_client) THEN
            RAISE EXCEPTION 'no such client' USING ERRCODE = 'P0002';
        END IF;
        SELECT string_agg(what, ', ') INTO in_use FROM (
            SELECT 'placements' AS what WHERE EXISTS
                (SELECT FROM placements WHERE tenant_id = tenant AND client_id = p_client)
            UNION ALL SELECT 'cases' WHERE EXISTS
                (SELECT FROM cases WHERE tenant_id = tenant AND client_id = p_client)
            UNION ALL SELECT 'roster batches' WHERE EXISTS
                (SELECT FROM batches WHERE tenant_id = tenant AND client_id = p_client)
            UNION ALL SELECT 'audit samples' WHERE EXISTS
                (SELECT FROM audit_samples WHERE tenant_id = tenant AND client_id = p_client)
        ) uses;
        IF in_use IS NOT NULL THEN
            RAISE EXCEPTION 'the client has %', in_use USING ERRCODE = '23503';
        END IF;
        DELETE FROM client_settings_versions WHERE tenant_id = tenant AND client_id = p_client;
        DELETE FROM email_templates WHERE tenant_id = tenant AND client_id = p_client;
        DELETE FROM client_contacts WHERE tenant_id = tenant AND client_id = p_client;
        DELETE FROM user_client_assignments WHERE tenant_id = tenant AND client_id = p_client;
        DELETE FROM tool_enablement WHERE tenant_id = tenant AND client_id = p_client;
        DELETE FROM rule_sets WHERE tenant_id = tenant AND scope = p_client;
        DELETE FROM knowledge_documents WHERE tenant_id = tenant AND scope = p_client;
        DELETE FROM clients WHERE tenant_id = tenant AND id = p_client;
    END
    $fn$
"""

LOOKUP_FUNCTION = """
    CREATE FUNCTION app.mcp_token_lookup(p_tenant text, p_hash text)
    RETURNS TABLE (token_id uuid, client_id text)
    LANGUAGE plpgsql VOLATILE SECURITY DEFINER
    SET search_path = public, app, pg_temp
    AS $fn$
    BEGIN
        -- The caller's tenant must be the server's own (MCP_SERVER_TENANT); the hash is of a
        -- token the caller sent. A revoked token never matches. Last use is recorded at most
        -- once a minute, so a busy assistant does not write on every call.
        RETURN QUERY
        UPDATE mcp_client_tokens t
           SET last_used_at = CASE
                   WHEN t.last_used_at IS NULL OR t.last_used_at < now() - interval '1 minute'
                   THEN now() ELSE t.last_used_at END
         WHERE t.tenant_id = p_tenant AND t.token_sha256 = p_hash AND t.revoked_at IS NULL
        RETURNING t.id, t.client_id;
    END
    $fn$
"""

NOTIFY_FUNCTION = """
    CREATE FUNCTION app.mcp_token_changed() RETURNS trigger
    LANGUAGE plpgsql
    AS $fn$
    BEGIN
        -- Lanyard's MCP server drops its cached token at once (SPEC-32 section 9).
        PERFORM pg_notify('lanyard_mcp_tokens', NEW.token_sha256);
        RETURN NEW;
    END
    $fn$
"""

# allowed_mcp_tools + the `mcp_ticket` hand-off -> one mapped action on Ready (the inputs the
# old planner hard-coded), saved as the client's next settings version.
CONVERT_SETTINGS = """
    WITH old AS (
        SELECT c.tenant_id, c.id, c.settings, c.settings_version,
               COALESCE(c.settings -> 'handoff_destinations', '[]'::jsonb) AS destinations,
               COALESCE(c.settings -> 'allowed_mcp_tools', '[]'::jsonb) AS grants
          FROM clients c
         WHERE c.settings ? 'allowed_mcp_tools'
            OR COALESCE(c.settings -> 'handoff_destinations', '[]'::jsonb) ? 'mcp_ticket'
    ), converted AS (
        SELECT o.tenant_id, o.id, o.settings_version + 1 AS version,
               (o.settings - 'allowed_mcp_tools')
               || jsonb_build_object(
                    'handoff_destinations',
                    COALESCE((SELECT jsonb_agg(d) FROM jsonb_array_elements(o.destinations) d
                               WHERE d <> '"mcp_ticket"'::jsonb), '[]'::jsonb),
                    'mcp_actions',
                    CASE WHEN o.destinations ? 'mcp_ticket' AND jsonb_array_length(o.grants) > 0
                         THEN jsonb_build_array(jsonb_build_object(
                              'action_id', 'starter-ticket',
                              'label', 'Open a ticket in the client''s system',
                              'connection', o.grants -> 0 ->> 'connection',
                              'tool', o.grants -> 0 ->> 'tool',
                              'trigger', 'ready',
                              'approval', COALESCE(o.grants -> 0 ->> 'approval',
                                                   'approval_required'),
                              'inputs', jsonb_build_object(
                                  'case_id', jsonb_build_object(
                                      'source', 'case_field', 'field', 'case_id'),
                                  'candidate_name', jsonb_build_object(
                                      'source', 'case_field', 'field', 'candidate_name'),
                                  'role', jsonb_build_object(
                                      'source', 'case_field', 'field', 'role'),
                                  'start_date', jsonb_build_object(
                                      'source', 'case_field', 'field', 'start_date'))))
                         ELSE '[]'::jsonb END
               ) AS settings
          FROM old o
    ), versions AS (
        INSERT INTO client_settings_versions (tenant_id, client_id, version, settings,
                                              effective_from, source)
        SELECT tenant_id, id, version, settings, now(), 'migration:0023' FROM converted
        RETURNING tenant_id, client_id
    )
    UPDATE clients c SET settings = v.settings, settings_version = v.version, updated_at = now()
      FROM converted v
     WHERE c.tenant_id = v.tenant_id AND c.id = v.id
"""


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _replace_check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def _tenant_table(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT ON {table} TO {READER}")


def upgrade() -> None:
    _replace_check(
        "ck_outbox_event_type", "outbox", _in("event_type", (*OUTBOX_EVENT_TYPES, REVIEW_EVENT))
    )

    # ------------------------------------------------------------------- connections
    op.drop_constraint("ck_mcp_connections_status", "mcp_connections", type_="check")
    op.execute("UPDATE mcp_connections SET status = 'connected' WHERE status = 'discovered'")
    op.create_check_constraint(
        "ck_mcp_connections_status", "mcp_connections", _in("status", CONNECTION_STATES)
    )
    _replace_check("ck_mcp_connections_transport", "mcp_connections", _in("transport", TRANSPORTS))
    for column in (
        sa.Column("auth_kind", sa.Text, nullable=False, server_default="none"),
        sa.Column(
            "auth_config",
            pg.JSONB,
            nullable=False,
            server_default="{}",
            comment="Non-secret sign-in settings: header names, prefix, OAuth client and server",
        ),
        sa.Column(
            "secret_sealed",
            sa.Text,
            comment="The pasted token, key, header values or OAuth client secret, sealed",
        ),
        sa.Column("secret_set_at", TS),
        sa.Column("oauth_tokens_sealed", sa.Text, comment="OAuth tokens, sealed by the workflow"),
        sa.Column("oauth_expires_at", TS),
        sa.Column("oauth_signed_in_at", TS),
        sa.Column("server_name", sa.Text),
        sa.Column("server_version", sa.Text),
        sa.Column("protocol_version", sa.Text),
        sa.Column("last_checked_at", TS),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        updated_at(),
    ):
        op.add_column("mcp_connections", column)
    op.execute(
        "UPDATE mcp_connections SET auth_kind = 'secret_ref' WHERE credential_ref IS NOT NULL"
    )
    op.create_check_constraint(
        "ck_mcp_connections_auth_kind", "mcp_connections", _in("auth_kind", AUTH_KINDS)
    )
    op.create_check_constraint(
        "ck_mcp_connections_secret_ref",
        "mcp_connections",
        "(auth_kind = 'secret_ref') = (credential_ref IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_mcp_connections_last_error",
        "mcp_connections",
        "last_error IS NULL OR char_length(last_error) <= 500",
    )

    # ------------------------------------------------------------------------- tools
    op.create_table(
        "mcp_tools",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "connection_id",
            UUID,
            sa.ForeignKey("mcp_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("title", sa.Text),
        sa.Column("description", sa.Text, nullable=False, comment="Untrusted data; never a prompt"),
        sa.Column("input_schema", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("output_schema", pg.JSONB),
        sa.Column("annotations", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("contract_sha256", sa.Text, nullable=False, comment="Of what the pin covers"),
        sa.Column("state", sa.Text, nullable=False, server_default="pending"),
        sa.Column("review_status", sa.Text, nullable=False, server_default="pending"),
        sa.Column("review", pg.JSONB, comment="McpToolSuggestion (contracts): a suggestion only"),
        sa.Column("review_error", sa.Text),
        sa.Column("approved_kind", sa.Text),
        sa.Column("approved_group", sa.Text),
        sa.Column("approved_sha256", sa.Text, comment="The pin"),
        sa.Column(
            "approved_contract",
            pg.JSONB,
            comment="The contract as approved, shown beside a changed one",
        ),
        sa.Column("context_inputs", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("timeout_s", sa.Numeric(6, 2), nullable=False, server_default="15"),
        sa.Column("rate_per_minute", sa.Integer, nullable=False, server_default="30"),
        sa.Column("approved_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("approved_at", TS),
        sa.Column("first_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", TS, nullable=False, server_default=sa.func.now()),
        sa.Column("removed_at", TS),
        updated_at(),
        sa.UniqueConstraint("connection_id", "name", name="uq_mcp_tools_name"),
        check_in("ck_mcp_tools_state", "state", TOOL_STATES),
        check_in("ck_mcp_tools_review_status", "review_status", REVIEW_STATUSES),
        check_in("ck_mcp_tools_kind", "approved_kind", TOOL_KINDS, nullable=True),
        check_in("ck_mcp_tools_group", "approved_group", TOOL_GROUPS, nullable=True),
        sa.CheckConstraint("contract_sha256 ~ '^[0-9a-f]{64}$'", name="ck_mcp_tools_sha256"),
        sa.CheckConstraint(
            "approved_sha256 IS NULL OR approved_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_mcp_tools_pin",
        ),
        sa.CheckConstraint(
            "state <> 'approved' OR (approved_kind IS NOT NULL AND approved_sha256 IS NOT NULL "
            "AND approved_sha256 = contract_sha256)",
            name="ck_mcp_tools_approved",
        ),
        sa.CheckConstraint("name ~ '^[A-Za-z0-9_.-]{1,128}$'", name="ck_mcp_tools_name"),
        sa.CheckConstraint("timeout_s > 0 AND timeout_s <= 120", name="ck_mcp_tools_timeout"),
        sa.CheckConstraint(
            "rate_per_minute BETWEEN 1 AND 600", name="ck_mcp_tools_rate_per_minute"
        ),
        comment="Tools an MCP server offers, reviewed by AI and approved by an admin (SPEC-32).",
    )
    op.create_index("ix_mcp_tools_connection", "mcp_tools", ["connection_id", "state"])

    op.create_table(
        "mcp_oauth_flows",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "connection_id",
            UUID,
            sa.ForeignKey("mcp_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state_sha256", sa.Text, nullable=False, unique=True),
        sa.Column("verifier_sealed", sa.Text, nullable=False),
        sa.Column("redirect_uri", sa.Text, nullable=False),
        sa.Column("started_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        created_at(),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS),
        comment="A started OAuth sign-in for an MCP connection; used once (SPEC-32).",
    )

    op.create_table(
        "mcp_calls",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "connection_id",
            UUID,
            sa.ForeignKey("mcp_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_id", UUID, sa.ForeignKey("mcp_tools.id", ondelete="CASCADE")),
        sa.Column("tool_name", sa.Text, nullable=False),
        sa.Column("client_id", sa.Text),
        sa.Column("case_id", sa.Text),
        sa.Column("caller", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text, nullable=False, comment="ok, refused, failed, timeout, …"),
        sa.Column("detail", sa.Text, comment="Short and masked"),
        sa.Column("duration_ms", sa.Integer),
        created_at(),
        check_in("ck_mcp_calls_caller", "caller", CALLERS),
        sa.CheckConstraint(
            "detail IS NULL OR char_length(detail) <= 500", name="ck_mcp_calls_detail"
        ),
        comment="Every MCP call: rate limits, last use and the audit (SPEC-32).",
    )
    op.create_index("ix_mcp_calls_tool", "mcp_calls", ["tool_id", "created_at"])
    op.create_index("ix_mcp_calls_case", "mcp_calls", ["case_id", "created_at"])

    for table in ("mcp_tools", "mcp_oauth_flows", "mcp_calls"):
        _tenant_table(table)

    # Every description seen before becomes a tool to review again under the new pin.
    op.execute(
        """
        INSERT INTO mcp_tools (tenant_id, connection_id, name, description, input_schema,
                               annotations, contract_sha256, state, review_status,
                               first_seen_at, last_seen_at)
        SELECT DISTINCT ON (d.connection_id, d.tool_name)
               d.tenant_id, d.connection_id, d.tool_name, d.description, d.input_schema,
               CASE WHEN d.read_only IS NULL THEN '{}'::jsonb
                    ELSE jsonb_build_object('read_only_hint', d.read_only) END,
               encode(sha256(convert_to(d.description, 'UTF8')), 'hex'),
               'pending', 'pending', d.first_seen_at, d.last_seen_at
          FROM mcp_tool_descriptions d
         WHERE d.current
         ORDER BY d.connection_id, d.tool_name, d.last_seen_at DESC
        """
    )

    # --------------------------------------------------------------- one switch table
    op.add_column(
        "tool_enablement",
        sa.Column("mcp_tool_id", UUID, sa.ForeignKey("mcp_tools.id", ondelete="CASCADE")),
    )
    op.execute("ALTER TABLE tool_enablement DROP CONSTRAINT tool_enablement_pkey")
    op.alter_column("tool_enablement", "tool_name", nullable=True)
    op.execute(
        "ALTER TABLE tool_enablement ADD COLUMN tool_ref text GENERATED ALWAYS AS "
        "(CASE WHEN tool_name IS NOT NULL THEN 'builtin:' || tool_name "
        "ELSE 'mcp:' || mcp_tool_id::text END) STORED"
    )
    op.execute(
        "ALTER TABLE tool_enablement ADD CONSTRAINT tool_enablement_pkey "
        "PRIMARY KEY (tenant_id, client_id, tool_ref)"
    )
    op.create_check_constraint(
        "ck_tool_enablement_one_tool",
        "tool_enablement",
        "num_nonnulls(tool_name, mcp_tool_id) = 1",
    )
    op.execute(
        """
        INSERT INTO tool_enablement (tenant_id, client_id, mcp_tool_id, enabled, updated_by)
        SELECT DISTINCT g.tenant_id, g.client_id, t.id, true, g.reviewed_by
          FROM mcp_tool_grants g
          JOIN mcp_tools t ON t.connection_id = g.connection_id AND t.name = g.tool_name
         WHERE g.enabled
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(DELETE_CLIENT)
    op.drop_table("mcp_tool_grants")
    op.execute(CONVERT_SETTINGS)

    # ------------------------------------------------- Lanyard's own MCP server tokens
    op.create_table(
        "mcp_client_tokens",
        uuid_pk(),
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("token_sha256", sa.Text, nullable=False, unique=True),
        sa.Column("created_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        created_at(),
        sa.Column("last_used_at", TS),
        sa.Column("revoked_at", TS),
        sa.Column("revoked_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_mcp_client_tokens_client",
        ),
        sa.CheckConstraint("token_sha256 ~ '^[0-9a-f]{64}$'", name="ck_mcp_client_tokens_sha256"),
        sa.CheckConstraint(
            "char_length(label) BETWEEN 1 AND 200", name="ck_mcp_client_tokens_label"
        ),
        comment="Tokens for Lanyard's read-only MCP server, as hashes (SPEC-32 section 9).",
    )
    _tenant_table("mcp_client_tokens")
    op.execute(LOOKUP_FUNCTION)
    op.execute("REVOKE ALL ON FUNCTION app.mcp_token_lookup(text, text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION app.mcp_token_lookup(text, text) TO {MCP}")
    op.execute(NOTIFY_FUNCTION)
    op.execute(
        "CREATE TRIGGER mcp_client_tokens_changed AFTER UPDATE OF revoked_at "
        "ON mcp_client_tokens FOR EACH ROW EXECUTE FUNCTION app.mcp_token_changed()"
    )

    # --------------------------------------------------------------------------- grants
    op.execute(f"GRANT SELECT, INSERT, DELETE ON mcp_connections TO {API}")
    op.execute(
        "GRANT UPDATE (url, transport, credential_ref, status, auth_kind, auth_config, "
        "secret_sealed, secret_set_at, oauth_tokens_sealed, oauth_expires_at, "
        "oauth_signed_in_at, last_error, last_checked_at, updated_at) "
        f"ON mcp_connections TO {API}"
    )
    op.execute(f"GRANT SELECT ON mcp_tools, mcp_calls TO {API}")
    op.execute(
        "GRANT UPDATE (state, approved_kind, approved_group, approved_sha256, approved_contract, "
        "context_inputs, timeout_s, rate_per_minute, approved_by, approved_at, review_status, "
        f"review_error, updated_at) ON mcp_tools TO {API}"
    )
    op.execute(f"GRANT DELETE ON tool_enablement TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON mcp_client_tokens TO {API}")
    op.execute(f"GRANT UPDATE (revoked_at, revoked_by) ON mcp_client_tokens TO {API}")

    op.execute(f"GRANT SELECT, UPDATE ON mcp_connections TO {WORKFLOW}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON mcp_tools TO {WORKFLOW}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_oauth_flows TO {WORKFLOW}")
    op.execute(f"GRANT SELECT, INSERT ON mcp_calls TO {WORKFLOW}")
    op.execute(f"GRANT SELECT ON tool_enablement TO {WORKFLOW}")


def downgrade() -> None:
    op.execute("DROP TRIGGER mcp_client_tokens_changed ON mcp_client_tokens")
    op.execute("DROP FUNCTION app.mcp_token_changed()")
    op.execute("DROP FUNCTION app.mcp_token_lookup(text, text)")
    op.drop_table("mcp_client_tokens")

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
        sa.Column("description_sha256", sa.Text, nullable=False),
        sa.Column("approval", sa.Text, nullable=False, server_default="approval_required"),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("reviewed_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("reviewed_at", TS, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("connection_id", "client_id", "tool_name"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"], ["clients.tenant_id", "clients.id"], ondelete="RESTRICT"
        ),
    )
    op.execute("ALTER TABLE mcp_tool_grants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp_tool_grants FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON mcp_tool_grants "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON mcp_tool_grants TO {API}")
    op.execute(f"GRANT SELECT, UPDATE ON mcp_tool_grants TO {WORKFLOW}")
    op.execute(f"GRANT SELECT ON mcp_tool_grants TO {READER}")
    op.execute(f"GRANT DELETE ON mcp_tool_grants TO {CLIENT_ADMIN}")

    op.execute("DELETE FROM tool_enablement WHERE mcp_tool_id IS NOT NULL")
    op.drop_constraint("ck_tool_enablement_one_tool", "tool_enablement", type_="check")
    op.execute("ALTER TABLE tool_enablement DROP CONSTRAINT tool_enablement_pkey")
    op.execute("ALTER TABLE tool_enablement DROP COLUMN tool_ref")
    op.drop_column("tool_enablement", "mcp_tool_id")
    op.alter_column("tool_enablement", "tool_name", nullable=False)
    op.execute(
        "ALTER TABLE tool_enablement ADD CONSTRAINT tool_enablement_pkey "
        "PRIMARY KEY (tenant_id, client_id, tool_name)"
    )

    op.drop_table("mcp_calls")
    op.drop_table("mcp_oauth_flows")
    op.drop_table("mcp_tools")
    for name in (
        "ck_mcp_connections_auth_kind",
        "ck_mcp_connections_secret_ref",
        "ck_mcp_connections_last_error",
    ):
        op.drop_constraint(name, "mcp_connections", type_="check")
    for column in (
        "auth_kind",
        "auth_config",
        "secret_sealed",
        "secret_set_at",
        "oauth_tokens_sealed",
        "oauth_expires_at",
        "oauth_signed_in_at",
        "server_name",
        "server_version",
        "protocol_version",
        "last_checked_at",
        "created_by",
        "updated_at",
    ):
        op.drop_column("mcp_connections", column)
    op.execute("DELETE FROM mcp_connections WHERE transport = 'sse'")
    _replace_check(
        "ck_mcp_connections_transport", "mcp_connections", _in("transport", ("streamable_http",))
    )
    op.drop_constraint("ck_mcp_connections_status", "mcp_connections", type_="check")
    op.execute(
        "UPDATE mcp_connections SET status = CASE WHEN status = 'connected' THEN 'discovered' "
        "WHEN status = 'disabled' THEN 'disabled' ELSE 'registered' END"
    )
    op.create_check_constraint(
        "ck_mcp_connections_status", "mcp_connections", _in("status", OLD_CONNECTION_STATES)
    )
    _replace_check("ck_outbox_event_type", "outbox", _in("event_type", OUTBOX_EVENT_TYPES))
    # The delete_client function and converted client settings stay as they are: a settings
    # version is history, and mcp_tool_grants starts empty.
