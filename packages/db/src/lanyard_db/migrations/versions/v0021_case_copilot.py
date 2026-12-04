"""Ask the case: the reviewer copilot's conversations and action cards (SPEC-35, ADR-0054).

- Copilot conversations reuse the knowledge agent's tables (ADR-0048), extended rather than
  copied: `knowledge_chats.kind` (`knowledge` | `case`) and a nullable `case_id`, deleted with
  the case. A case conversation selects no policy versions (its scope is the case), so the
  document check applies to knowledge conversations only. The step kinds widen for the
  copilot's trail.
- `knowledge_chat_actions`: one row per action card the copilot proposed. A card changes
  nothing; the person's Confirm runs the action through the API's own handler, and the API
  records the outcome here (status, who, when, the decision it became). Tenant row security,
  plus the restrictive own-conversation policy for the API, like the conversations.
- The outbox carries `case.chat.requested` (questions, feedback and card events).
- `dataset_candidates` may hold `copilot_disagreement` (a reviewer decided a reason against
  the copilot's suggestion) and `copilot_action_cancelled` (a person cancelled a card).

Reason decisions record the suggestion a reviewer saw inside the decision itself
(`ReasonDecision.copilot` in `reviews.decision`), so `reviews` needs no new column.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0021"
down_revision: str | None = "0020"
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
)
CASE_CHAT_EVENT = "case.chat.requested"

OLD_STEP_KINDS = ("rules", "search", "read", "model", "check")
NEW_STEP_KINDS = (*OLD_STEP_KINDS, "case", "trail", "values", "what_if", "propose")

OLD_CANDIDATE_KINDS = (
    "correction",
    "reason_decision",
    "approval_edit",
    "signoff_reject",
    "knowledge_question",
)
NEW_CANDIDATE_KINDS = (*OLD_CANDIDATE_KINDS, "copilot_disagreement", "copilot_action_cancelled")

ACTION_KINDS = (
    "rescan_case",
    "rescan_document",
    "set_document_type",
    "correct_field",
    "decide_reason",
    "ask_for_more",
    "withdraw",
    "reject",
    "assign_placement",
    "decide_message",
    "rtw_check",
    "reopen",
)
ACTION_STATUSES = ("proposed", "confirmed", "applied", "cancelled", "stale", "failed")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _replace_check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    _replace_check(
        "ck_outbox_event_type", "outbox", _in("event_type", (*OUTBOX_EVENT_TYPES, CASE_CHAT_EVENT))
    )

    # ------------------------------------------------------------------- case conversations
    op.add_column(
        "knowledge_chats",
        sa.Column(
            "kind",
            sa.Text,
            nullable=False,
            server_default="knowledge",
            comment="knowledge: the policy test drawer; case: the case copilot (SPEC-35)",
        ),
    )
    op.add_column(
        "knowledge_chats",
        sa.Column(
            "case_id",
            sa.Text,
            sa.ForeignKey("cases.id", ondelete="CASCADE"),
            comment="The case a copilot conversation is about; deleted with it",
        ),
    )
    op.create_check_constraint(
        "ck_knowledge_chats_kind", "knowledge_chats", _in("kind", ("knowledge", "case"))
    )
    op.create_check_constraint(
        "ck_knowledge_chats_case",
        "knowledge_chats",
        "(kind = 'case') = (case_id IS NOT NULL)",
    )
    _replace_check(
        "ck_knowledge_chats_documents",
        "knowledge_chats",
        "kind = 'case' OR cardinality(document_ids) BETWEEN 1 AND 200",
    )
    op.create_index(
        "ix_knowledge_chats_case",
        "knowledge_chats",
        ["tenant_id", "case_id", "user_id"],
        postgresql_where=sa.text("case_id IS NOT NULL"),
    )
    _replace_check(
        "ck_knowledge_chat_steps_kind", "knowledge_chat_steps", _in("kind", NEW_STEP_KINDS)
    )

    # ------------------------------------------------------------------------- action cards
    op.create_table(
        "knowledge_chat_actions",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("knowledge_chats.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "turn_id",
            UUID,
            sa.ForeignKey("knowledge_chat_turns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "case_id", sa.Text, sa.ForeignKey("cases.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("action", pg.JSONB, nullable=False, comment="CaseAction (contracts)"),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("effects", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("citations", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("status", sa.Text, nullable=False, server_default="proposed"),
        sa.Column(
            "case_version",
            sa.Integer,
            nullable=False,
            comment="The case version the card was proposed on; a newer case makes it stale",
        ),
        sa.Column("expires_at", TS, nullable=False),
        created_at(),
        sa.Column("decided_at", TS),
        sa.Column("decided_by", UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("review_id", UUID, comment="The decision a confirmed card became"),
        sa.Column("outcome", sa.Text, comment="What happened, in plain words"),
        check_in("ck_knowledge_chat_actions_kind", "kind", ACTION_KINDS),
        check_in("ck_knowledge_chat_actions_status", "status", ACTION_STATUSES),
        sa.CheckConstraint(
            "char_length(summary) BETWEEN 1 AND 200", name="ck_knowledge_chat_actions_summary"
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR char_length(outcome) <= 2000",
            name="ck_knowledge_chat_actions_outcome",
        ),
        comment="Action cards the case copilot proposed (SPEC-35, ADR-0054); a person confirms.",
    )
    op.create_index(
        "ix_knowledge_chat_actions_turn", "knowledge_chat_actions", ["turn_id", "created_at"]
    )
    op.create_index(
        "ix_knowledge_chat_actions_case",
        "knowledge_chat_actions",
        ["tenant_id", "case_id", "status"],
    )
    op.execute("ALTER TABLE knowledge_chat_actions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE knowledge_chat_actions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON knowledge_chat_actions "
        "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
    )
    op.execute(
        f"CREATE POLICY own_conversations ON knowledge_chat_actions AS RESTRICTIVE TO {API} "
        "USING (user_id = app.user_id()) WITH CHECK (user_id = app.user_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_chat_actions TO {WORKFLOW}")
    op.execute(f"GRANT SELECT ON knowledge_chat_actions TO {READER}")
    op.execute(f"GRANT SELECT ON knowledge_chat_actions TO {API}")
    op.execute(
        "GRANT UPDATE (status, decided_at, decided_by, review_id, outcome) "
        f"ON knowledge_chat_actions TO {API}"
    )

    # ------------------------------------------------------------- evaluation candidates
    _replace_check(
        "ck_dataset_candidates_kind", "dataset_candidates", _in("kind", NEW_CANDIDATE_KINDS)
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM dataset_candidates "
        "WHERE kind IN ('copilot_disagreement', 'copilot_action_cancelled')"
    )
    _replace_check(
        "ck_dataset_candidates_kind", "dataset_candidates", _in("kind", OLD_CANDIDATE_KINDS)
    )
    op.drop_table("knowledge_chat_actions")
    op.execute("DELETE FROM knowledge_chats WHERE kind = 'case'")
    op.execute(
        "DELETE FROM knowledge_chat_steps "
        "WHERE kind IN ('case', 'trail', 'values', 'what_if', 'propose')"
    )
    _replace_check(
        "ck_knowledge_chat_steps_kind", "knowledge_chat_steps", _in("kind", OLD_STEP_KINDS)
    )
    op.drop_index("ix_knowledge_chats_case", table_name="knowledge_chats")
    _replace_check(
        "ck_knowledge_chats_documents",
        "knowledge_chats",
        "cardinality(document_ids) BETWEEN 1 AND 200",
    )
    op.drop_constraint("ck_knowledge_chats_case", "knowledge_chats", type_="check")
    op.drop_constraint("ck_knowledge_chats_kind", "knowledge_chats", type_="check")
    op.drop_column("knowledge_chats", "case_id")
    op.drop_column("knowledge_chats", "kind")
    op.execute(f"DELETE FROM outbox WHERE event_type = '{CASE_CHAT_EVENT}'")  # noqa: S608
    _replace_check("ck_outbox_event_type", "outbox", _in("event_type", OUTBOX_EVENT_TYPES))
