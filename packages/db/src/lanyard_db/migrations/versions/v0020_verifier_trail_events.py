"""The second check's lines in the run trail (SPEC-34, ADR-0053).

The verifier that reads a Ready proposal's evidence writes four kinds of trail event after the
agent's own `end`: `verifier_start`, `verifier_thought` (its masked reasoning), `verifier_item`
(one verdict per satisfied item) and `verifier_end` (the outcome). Only the kind check widens;
the table, its row security and the API view are unchanged.

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | None = None
depends_on: str | None = None

KINDS = (
    "start",
    "plan",
    "thought",
    "note",
    "tool",
    "checklist",
    "rejected",
    "repair",
    "proposal",
    "gate",
    "end",
    "truncated",
)
VERIFIER_KINDS = ("verifier_start", "verifier_thought", "verifier_item", "verifier_end")


def _kinds(values: tuple[str, ...]) -> None:
    quoted = ", ".join(f"'{v}'" for v in values)
    op.drop_constraint("ck_agent_run_events_kind", "agent_run_events", type_="check")
    op.create_check_constraint(
        "ck_agent_run_events_kind", "agent_run_events", f"kind IN ({quoted})"
    )


def upgrade() -> None:
    _kinds((*KINDS, *VERIFIER_KINDS))


def downgrade() -> None:
    # Fixed literals, not input: the four verifier kinds this migration added.
    op.execute(
        "DELETE FROM agent_run_events WHERE kind IN "
        "('verifier_start', 'verifier_thought', 'verifier_item', 'verifier_end')"
    )
    _kinds(KINDS)
