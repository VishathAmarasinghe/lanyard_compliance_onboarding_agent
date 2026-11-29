"""Run any client: contacts, wording, people and the knowledge agent (SPEC-31, ADR-0048).

- Agency defaults for a new client (`tenants.client_defaults`, `ClientDefaults` in the
  contracts), written by the bootstrap seed from `config/shared/client-defaults.yaml` and read by
  `POST /admin/clients` (build 1). The API holds no config files.
- The API may manage a client's contacts (`client_contacts`) and custom email wording
  (`email_templates`: update and delete, insert was granted in 0012).
- People: the API reads candidates and their placements and cases through three views that
  apply the client rule (`app.can_see_client`); a person with no visible placement is shown to
  compliance leads and admins only. Identity numbers never leave the table: the view says only
  whether one is on file. Writes go through the workflow (`rpc.people`), which encrypts and
  keyed-hashes identity numbers exactly as the roster importer does.
- The knowledge agent's conversations: `knowledge_chats` (context and selected document
  versions), `knowledge_chat_turns` (question, answer, citations, retrieval details, cost,
  feedback) and `knowledge_chat_steps` (the "What I did" trail). Tenant row-level security,
  plus a restrictive policy so the API sees only the signed-in user's own conversations. The
  workflow writes turns and steps and deletes conversations older than 30 days.
- A People CSV import (`uploads.roster_client_id`): the upload is scanned like any file, then the
  workflow imports it through the roster importer for that client (build 3).
- `dataset_candidates` may hold a knowledge question (kind `knowledge_question`, no case): a
  *Not helpful* answer saved as an evaluation question (SPEC-23).

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from lanyard_db.migrations.helpers import check_in, created_at, tenant_id, updated_at, uuid_pk
from sqlalchemy.dialects import postgresql as pg

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | None = None
depends_on: str | None = None

API = "lanyard_api"
WORKFLOW = "lanyard_workflow"
READER = "lanyard_reader"
TS = sa.TIMESTAMP(timezone=True)
UUID = pg.UUID(as_uuid=True)

OLD_CANDIDATE_KINDS = ("correction", "reason_decision", "approval_edit", "signoff_reject")
NEW_CANDIDATE_KINDS = (*OLD_CANDIDATE_KINDS, "knowledge_question")
TURN_STATUSES = ("queued", "running", "answered", "no_answer", "failed")
STEP_KINDS = ("rules", "search", "read", "model", "check")
FEEDBACK = ("helpful", "not_helpful")
CONTRACT_TYPES = ("contractor", "fixed_term", "permanent")

LEAD_OR_ADMIN = """EXISTS (SELECT 1 FROM users u
                     WHERE u.id = app.user_id()
                       AND u.tenant_id = app.tenant_id()
                       AND u.active
                       AND u.role IN ('admin', 'compliance_lead'))"""

VIEWS: dict[str, str] = {
    "api_people": f"""
        SELECT c.tenant_id, c.id AS person_id, c.external_ref, c.full_name, c.email, c.phone,
               (c.nic_hmac IS NOT NULL) AS has_nic,
               (c.passport_hmac IS NOT NULL) AS has_passport,
               c.created_at, c.updated_at
          FROM candidates c
         WHERE EXISTS (SELECT 1 FROM placements p
                        WHERE p.candidate_id = c.id AND app.can_see_client(p.client_id))
            OR {LEAD_OR_ADMIN}
    """,  # noqa: S608 - constants only
    "api_people_placements": """
        SELECT p.tenant_id, p.id AS placement_id, p.external_ref, p.candidate_id, p.client_id,
               cl.name AS client_name, p.role, p.contract_type, p.country, p.start_date,
               p.end_date, p.status, p.previous_placement_id, p.created_at
          FROM placements p
          JOIN clients cl ON cl.tenant_id = p.tenant_id AND cl.id = p.client_id
         WHERE app.can_see_client(p.client_id)
    """,
    "api_people_cases": """
        SELECT k.tenant_id, k.id AS case_id, k.state, k.client_id, k.placement_id,
               k.candidate_id, k.updated_at
          FROM cases k
         WHERE k.candidate_id IS NOT NULL AND app.can_see_client(k.client_id)
    """,
}


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


# The outbox carries the knowledge test agent's questions and feedback (SPEC-31, ADR-0048).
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
)
KNOWLEDGE_EVENT = "knowledge.chat.requested"


def _outbox_event_types(values: tuple[str, ...]) -> None:
    quoted = ", ".join(f"'{v}'" for v in values)
    op.drop_constraint("ck_outbox_event_type", "outbox", type_="check")
    op.create_check_constraint("ck_outbox_event_type", "outbox", f"event_type IN ({quoted})")


def upgrade() -> None:
    _outbox_event_types((*OUTBOX_EVENT_TYPES, KNOWLEDGE_EVENT))
    # --------------------------------------------------------------- agency defaults (build 1)
    op.add_column(
        "tenants",
        sa.Column(
            "client_defaults",
            pg.JSONB,
            comment="ClientDefaults (contracts): what a new client starts from (SPEC-31)",
        ),
    )
    op.execute(f"GRANT SELECT ON tenants TO {API}")
    op.add_column(
        "uploads",
        sa.Column(
            "roster_client_id",
            sa.Text,
            comment="A People CSV import: the client whose placements the file lists (SPEC-31)",
        ),
    )
    op.create_check_constraint(
        "ck_uploads_roster", "uploads", "roster_client_id IS NULL OR purpose = 'case'"
    )
    # A policy upload may state its version and effective date in the form, used when the
    # document has no control block of its own (SPEC-31: an admin uploads ordinary policies).
    op.add_column(
        "uploads",
        sa.Column(
            "knowledge_version",
            sa.Text,
            comment="Policy upload: the version to use when the document states none",
        ),
    )
    op.add_column(
        "uploads",
        sa.Column(
            "knowledge_effective_date",
            sa.Date,
            comment="Policy upload: the effective date to use when the document states none",
        ),
    )
    op.create_check_constraint(
        "ck_uploads_knowledge_meta",
        "uploads",
        "(knowledge_version IS NULL AND knowledge_effective_date IS NULL) OR purpose = 'policy'",
    )
    op.create_check_constraint(
        "ck_uploads_knowledge_version", "uploads", "char_length(knowledge_version) <= 50"
    )

    # ------------------------------------------------------- contacts and wording (builds 2)
    op.execute(f"GRANT SELECT, INSERT, DELETE ON client_contacts TO {API}")
    op.execute(f"GRANT UPDATE (name, kind) ON client_contacts TO {API}")
    op.execute(
        f"GRANT UPDATE (subject, body, content_sha256, updated_at) ON email_templates TO {API}"
    )
    op.execute(f"GRANT DELETE ON email_templates TO {API}")

    # ---------------------------------------------------------------------- people (build 3)
    for name, body in VIEWS.items():
        op.execute(f"CREATE VIEW {name} WITH (security_barrier) AS {body}")
        op.execute(f"ALTER VIEW {name} OWNER TO {READER}")
        op.execute(f"GRANT SELECT ON {name} TO {API}")

    # ------------------------------------------------------------- knowledge agent (build 5)
    op.create_table(
        "knowledge_chats",
        uuid_pk(),
        tenant_id(),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_id", sa.Text, comment="Null: shared policies only"),
        sa.Column("country", sa.Text),
        sa.Column("contract_type", sa.Text),
        sa.Column("as_of", sa.Date, nullable=False),
        sa.Column("document_ids", pg.ARRAY(UUID), nullable=False),
        created_at(),
        updated_at(),
        check_in(
            "ck_knowledge_chats_contract_type", "contract_type", CONTRACT_TYPES, nullable=True
        ),
        sa.CheckConstraint(
            "cardinality(document_ids) BETWEEN 1 AND 200", name="ck_knowledge_chats_documents"
        ),
        comment="Knowledge test conversations (SPEC-31, ADR-0048); purged after 30 days.",
    )
    op.create_index("ix_knowledge_chats_user", "knowledge_chats", ["tenant_id", "user_id"])
    op.create_index("ix_knowledge_chats_updated", "knowledge_chats", ["tenant_id", "updated_at"])

    op.create_table(
        "knowledge_chat_turns",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "conversation_id",
            UUID,
            sa.ForeignKey("knowledge_chats.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question", sa.Text, nullable=False),
        sa.Column("status", sa.Text, nullable=False, server_default="queued"),
        sa.Column("answer", sa.Text),
        sa.Column("citations", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("retrieval", pg.JSONB, nullable=False, server_default="[]"),
        sa.Column("model_calls", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6)),
        sa.Column("error", sa.Text, comment="Why a turn failed, in plain words"),
        sa.Column("trace_id", sa.Text),
        sa.Column("feedback", sa.Text),
        sa.Column("feedback_note", sa.Text),
        created_at(),
        sa.Column("finished_at", TS),
        check_in("ck_knowledge_chat_turns_status", "status", TURN_STATUSES),
        check_in("ck_knowledge_chat_turns_feedback", "feedback", FEEDBACK, nullable=True),
        sa.CheckConstraint(
            "char_length(question) BETWEEN 1 AND 2000", name="ck_knowledge_chat_turns_question"
        ),
        sa.CheckConstraint(
            "feedback_note IS NULL OR char_length(feedback_note) <= 2000",
            name="ck_knowledge_chat_turns_note",
        ),
        comment="One question and its answer in a knowledge test conversation.",
    )
    op.create_index(
        "ix_knowledge_chat_turns_conversation",
        "knowledge_chat_turns",
        ["conversation_id", "created_at"],
    )

    op.create_table(
        "knowledge_chat_steps",
        uuid_pk(),
        tenant_id(),
        sa.Column(
            "turn_id",
            UUID,
            sa.ForeignKey("knowledge_chat_turns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("detail", sa.Text),
        sa.Column("created_at", TS, nullable=False, server_default=sa.func.clock_timestamp()),
        sa.UniqueConstraint("turn_id", "seq", name="uq_knowledge_chat_steps_seq"),
        check_in("ck_knowledge_chat_steps_kind", "kind", STEP_KINDS),
        sa.CheckConstraint(
            "char_length(label) BETWEEN 1 AND 300", name="ck_knowledge_chat_steps_label"
        ),
        comment="The 'What I did' trail of a knowledge test turn.",
    )

    for table in ("knowledge_chats", "knowledge_chat_turns", "knowledge_chat_steps"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = app.tenant_id()) WITH CHECK (tenant_id = app.tenant_id())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {WORKFLOW}")
        op.execute(f"GRANT SELECT ON {table} TO {READER}")
    # The API sees and writes only the signed-in user's own conversations.
    for table in ("knowledge_chats", "knowledge_chat_turns"):
        op.execute(
            f"CREATE POLICY own_conversations ON {table} AS RESTRICTIVE TO {API} "
            "USING (user_id = app.user_id()) WITH CHECK (user_id = app.user_id())"
        )
    steps_policy = (
        "CREATE POLICY own_conversations ON knowledge_chat_steps AS RESTRICTIVE "  # noqa: S608
        f"TO {API} USING (EXISTS (SELECT 1 FROM knowledge_chat_turns t "
        "WHERE t.id = turn_id AND t.user_id = app.user_id()))"
    )
    op.execute(steps_policy)
    op.execute(f"GRANT SELECT, INSERT ON knowledge_chats TO {API}")
    op.execute(f"GRANT UPDATE (updated_at) ON knowledge_chats TO {API}")
    op.execute(f"GRANT SELECT, INSERT ON knowledge_chat_turns TO {API}")
    op.execute(f"GRANT UPDATE (feedback, feedback_note) ON knowledge_chat_turns TO {API}")
    op.execute(f"GRANT SELECT ON knowledge_chat_steps TO {API}")

    # -------------------------------------------------- evaluation questions (SPEC-23 link)
    op.alter_column("dataset_candidates", "case_id", nullable=True)
    op.drop_constraint("ck_dataset_candidates_kind", "dataset_candidates", type_="check")
    op.create_check_constraint(
        "ck_dataset_candidates_kind", "dataset_candidates", _in("kind", NEW_CANDIDATE_KINDS)
    )
    op.create_check_constraint(
        "ck_dataset_candidates_case",
        "dataset_candidates",
        "case_id IS NOT NULL OR kind = 'knowledge_question'",
    )
    op.execute(f"GRANT INSERT ON dataset_candidates TO {API}")


def downgrade() -> None:
    op.execute(f"DELETE FROM outbox WHERE event_type = '{KNOWLEDGE_EVENT}'")  # noqa: S608
    _outbox_event_types(OUTBOX_EVENT_TYPES)
    op.execute(f"REVOKE INSERT ON dataset_candidates FROM {API}")
    op.execute("DELETE FROM dataset_candidates WHERE kind = 'knowledge_question'")
    op.drop_constraint("ck_dataset_candidates_case", "dataset_candidates", type_="check")
    op.drop_constraint("ck_dataset_candidates_kind", "dataset_candidates", type_="check")
    op.create_check_constraint(
        "ck_dataset_candidates_kind", "dataset_candidates", _in("kind", OLD_CANDIDATE_KINDS)
    )
    op.alter_column("dataset_candidates", "case_id", nullable=False)
    op.drop_table("knowledge_chat_steps")
    op.drop_table("knowledge_chat_turns")
    op.drop_table("knowledge_chats")
    for name in reversed(list(VIEWS)):
        op.execute(f"DROP VIEW {name}")
    op.execute(f"REVOKE DELETE ON email_templates FROM {API}")
    op.execute(
        f"REVOKE UPDATE (subject, body, content_sha256, updated_at) ON email_templates FROM {API}"
    )
    op.execute(f"REVOKE UPDATE (name, kind) ON client_contacts FROM {API}")
    op.execute(f"REVOKE SELECT, INSERT, DELETE ON client_contacts FROM {API}")
    op.drop_constraint("ck_uploads_knowledge_version", "uploads", type_="check")
    op.drop_constraint("ck_uploads_knowledge_meta", "uploads", type_="check")
    op.drop_column("uploads", "knowledge_effective_date")
    op.drop_column("uploads", "knowledge_version")
    op.drop_constraint("ck_uploads_roster", "uploads", type_="check")
    op.drop_column("uploads", "roster_client_id")
    op.execute(f"REVOKE SELECT ON tenants FROM {API}")  # noqa: S608 - constants only
    op.drop_column("tenants", "client_defaults")
