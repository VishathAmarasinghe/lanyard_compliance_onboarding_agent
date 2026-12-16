"""Draft a client's rules from its policy, with a backtest (SPEC-36, ADR-0055).

- `rule_drafts`: one row per draft. The API inserts it (`drafting`) with the client and the
  policy versions to draft from, and publishes `rules.draft.requested`; the workflow's knowledge
  role runs the drafting agent, the code checks and both backtests, and writes the draft, its
  diff and backtest, the model calls, the cost and the trace (`ready` or `failed`). A person
  discards it (`discarded`) or opens it in the rules form and saves (`saved`, with the version
  and who saved it). Drafts are shared by the people who edit rules (admins and compliance
  leads), so only tenant row security applies; the API checks the role.
- `rule_draft_steps`: the drafting trail, streamed with `pg_notify` on `lanyard_rule_draft`.
- `rule_sets.source_draft_id`: a version saved from a draft records it, so the version history
  shows which policies it was drafted from and who approved it.
- The outbox carries `rules.draft.requested`.

A deleted client takes its drafts with it (`ON DELETE CASCADE`, run by `app.delete_client`'s
`DELETE FROM clients`); a deleted draft leaves the versions saved from it (`SET NULL`).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id, updated_at, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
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
)
DRAFT_EVENT = "rules.draft.requested"

DRAFT_STATUSES = ("drafting", "ready", "failed", "discarded", "saved")
STEP_KINDS = (
    "rules",
    "sections",
    "search",
    "read",
    "draft",
    "note",
    "refused",
    "propose",
    "check",
    "backtest",
    "model",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _replace_check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    _replace_check(
        "ck_outbox_event_type", "outbox", _in("event_type", (*OUTBOX_EVENT_TYPES, DRAFT_EVENT))
    )

    op.create_table(
        "rule_drafts",
        uuid_pk(),
        tenant_id(),
        sa.Column("client_id", sa.Text, nullable=False),
        sa.Column(
            "document_ids",
            pg.ARRAY(UUID),
            nullable=False,
            comment="The policy versions drafted from (knowledge_documents)",
        ),
        sa.Column(
            "documents",
            pg.JSONB,
            nullable=False,
            server_default="[]",
            comment="Their titles and versions when drafted, kept if a version is deleted",
        ),
        sa.Column("status", sa.Text, nullable=False, server_default="drafting"),
        sa.Column(
            "requested_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("draft", pg.JSONB, comment="RuleSetDraft (contracts)"),
        sa.Column("diff", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("backtest", pg.JSONB, comment="BacktestResult (contracts)"),
        sa.Column("model_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6)),
        sa.Column("trace_id", sa.Text),
        sa.Column("error", sa.Text, comment="Why a draft failed, in plain words"),
        sa.Column("saved_version", sa.Integer, comment="The client rule set version saved"),
        sa.Column("saved_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("saved_at", TS),
        sa.Column("discarded_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("discarded_at", TS),
        created_at(),
        updated_at(),
        sa.Column("finished_at", TS),
        sa.ForeignKeyConstraint(
            ["tenant_id", "client_id"],
            ["clients.tenant_id", "clients.id"],
            ondelete="CASCADE",
            name="fk_rule_drafts_client",
        ),
        check_in("ck_rule_drafts_status", "status", DRAFT_STATUSES),
        sa.CheckConstraint(
            "cardinality(document_ids) BETWEEN 1 AND 20", name="ck_rule_drafts_documents"
        ),
        sa.CheckConstraint(
            "error IS NULL OR char_length(error) <= 2000", name="ck_rule_drafts_error"
        ),
        sa.CheckConstraint(
            "(status = 'saved') = (saved_version IS NOT NULL)", name="ck_rule_drafts_saved"
        ),
        sa.CheckConstraint(
            "status NOT IN ('ready', 'saved') OR draft IS NOT NULL", name="ck_rule_drafts_ready"
        ),
        comment="Rule sets drafted from a client's policy (SPEC-36, ADR-0055); a person saves.",
    )
    op.create_index(
        "ix_rule_drafts_client", "rule_drafts", ["tenant_id", "client_id", "created_at"]
    )

    op.create_table(
        "rule_draft_steps",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "draft_id", UUID, sa.ForeignKey("rule_drafts.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("detail", sa.Text),
        created_at(),
        sa.UniqueConstraint("draft_id", "seq", name="uq_rule_draft_steps_seq"),
        check_in("ck_rule_draft_steps_kind", "kind", STEP_KINDS),
        sa.CheckConstraint(
            "char_length(label) BETWEEN 1 AND 300", name="ck_rule_draft_steps_label"
        ),
        sa.CheckConstraint(
            "detail IS NULL OR char_length(detail) <= 2000", name="ck_rule_draft_steps_detail"
        ),
        comment="The drafting trail of a rule draft, streamed as it happens.",
    )

    for table in ("rule_drafts", "rule_draft_steps"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {WORKFLOW}")
        op.execute(f"GRANT SELECT ON {table} TO {READER}")
        op.execute(f"GRANT SELECT ON {table} TO {API}")
    op.execute(f"GRANT INSERT ON rule_drafts TO {API}")
    op.execute(
        "GRANT UPDATE (status, saved_version, saved_by, saved_at, discarded_by, discarded_at, "
        f"updated_at) ON rule_drafts TO {API}"
    )

    op.add_column(
        "rule_sets",
        sa.Column(
            "source_draft_id",
            UUID,
            sa.ForeignKey("rule_drafts.id", ondelete="SET NULL"),
            comment="The rule draft this version was saved from (SPEC-36)",
        ),
    )


def downgrade() -> None:
    op.drop_column("rule_sets", "source_draft_id")
    op.drop_table("rule_draft_steps")
    op.drop_table("rule_drafts")
    op.execute(f"DELETE FROM outbox WHERE event_type = '{DRAFT_EVENT}'")  # noqa: S608
    _replace_check("ck_outbox_event_type", "outbox", _in("event_type", OUTBOX_EVENT_TYPES))
