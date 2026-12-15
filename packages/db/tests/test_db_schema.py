"""The schema built by the migrations (SPEC-03 acceptance; needs Docker)."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum

import pytest
from lanyard_contracts.activity import (
    ActivityKind,
    ActivityStage,
    ActivityStatus,
    ActivityStepStatus,
)
from lanyard_contracts.agent_run import AgentRunEventKind, ChecklistState, ToolOutcome
from lanyard_contracts.api import (
    ApprovalStatus,
    IngestionStatus,
    ToolRisk,
    UserRole,
)
from lanyard_contracts.case import CaseState, Lane, Priority, Route
from lanyard_contracts.common import ActionType, ContractType, Country, DocumentType, EmailPurpose
from lanyard_contracts.documents import PayPeriod
from lanyard_contracts.events import EventType, FailureReason, Recipient, TimerKind
from lanyard_contracts.intake import AuthResult, FileSource, UploadPurpose
from lanyard_contracts.mcp import (
    McpAuthKind,
    McpConnectionState,
    McpReviewStatus,
    McpToolGroup,
    McpToolKind,
    McpToolState,
    McpTransport,
)
from lanyard_contracts.review import RtwMethod, RtwResult
from lanyard_contracts.rule_drafts import RuleDraftStatus, RuleDraftStepKind
from lanyard_contracts.settings import ApprovalMode, RuleLayer
from lanyard_db.migrate import current_revision, head_revision, migrate_to
from lanyard_db.settings import DatabaseSettings
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

# Architecture section 16 and review addition R03-1.
EXPECTED_TABLES = {
    "tenants",
    "clients",
    "client_settings_versions",
    "client_contacts",
    "rule_sets",
    "requirements",
    "email_templates",
    "users",
    "sessions",
    "user_client_assignments",
    "candidates",
    "placements",
    "case_counters",
    "cases",
    "case_events",
    "inbound_emails",
    "uploads",
    "upload_files",
    "documents",
    "extractions",
    "agent_runs",
    "decisions",
    "reviews",
    "rtw_checks",
    "field_corrections",
    "batches",
    "batch_rows",
    "outbox",
    "inbox",
    "scheduled_jobs",
    "audit_log",
    "approvals",
    "signoff_tokens",
    "mailbox_connections",
    "mailbox_cursors",
    "knowledge_documents",
    "knowledge_file_purges",
    "index_versions",
    "tools",
    "tool_enablement",
    "mcp_connections",
    "mcp_tools",
    "mcp_oauth_flows",
    "mcp_calls",
    "mcp_client_tokens",
    "prompt_releases",
    "action_runs",
    "dataset_candidates",
    "audit_samples",
    "mcp_tool_descriptions",
    "activity",
    "activity_steps",
    "agent_run_events",
    "knowledge_chats",
    "knowledge_chat_turns",
    "knowledge_chat_steps",
    "knowledge_chat_actions",
    "rule_drafts",
    "rule_draft_steps",
}
NOT_TENANT_DATA = {"tools", "prompt_releases"}

# Values a contract enum has that a column must refuse: no requirement names a supporting
# document (SPEC-37), so `requirements.document_type` keeps the types before it.
REFUSED_VALUES: dict[tuple[str, str], set[str]] = {
    ("requirements", "document_type"): {DocumentType.SUPPORTING_DOCUMENT.value},
}

# CHECK constraints on enum-like columns, and the contract enum each must match exactly.
ENUM_COLUMNS: dict[tuple[str, str], type[StrEnum]] = {
    ("clients", "country"): Country,
    ("placements", "country"): Country,
    ("placements", "contract_type"): ContractType,
    ("placements", "pay_period"): PayPeriod,
    ("requirements", "document_type"): DocumentType,
    ("documents", "document_type"): DocumentType,
    ("rule_sets", "layer"): RuleLayer,
    ("email_templates", "purpose"): EmailPurpose,
    ("users", "role"): UserRole,
    ("cases", "state"): CaseState,
    ("case_events", "state"): CaseState,
    ("cases", "priority"): Priority,
    ("cases", "lane"): Lane,
    ("decisions", "final_route"): Route,
    ("decisions", "proposed_route"): Route,
    ("inbound_emails", "spf"): AuthResult,
    ("inbound_emails", "dkim"): AuthResult,
    ("uploads", "purpose"): UploadPurpose,
    ("upload_files", "source"): FileSource,
    ("upload_files", "scan_failure_reason"): FailureReason,
    ("upload_files", "intake_rejection_reason"): FailureReason,
    ("rtw_checks", "method"): RtwMethod,
    ("rtw_checks", "result"): RtwResult,
    ("outbox", "event_type"): EventType,
    ("scheduled_jobs", "kind"): TimerKind,
    ("approvals", "action_type"): ActionType,
    ("approvals", "email_purpose"): EmailPurpose,
    ("approvals", "recipient"): Recipient,
    ("approvals", "status"): ApprovalStatus,
    ("knowledge_documents", "status"): IngestionStatus,
    ("tools", "risk"): ToolRisk,
    ("tools", "approval"): ApprovalMode,
    ("mcp_connections", "status"): McpConnectionState,
    ("mcp_connections", "transport"): McpTransport,
    ("mcp_connections", "auth_kind"): McpAuthKind,
    ("mcp_tools", "state"): McpToolState,
    ("mcp_tools", "review_status"): McpReviewStatus,
    ("mcp_tools", "approved_kind"): McpToolKind,
    ("mcp_tools", "approved_group"): McpToolGroup,
    ("activity", "kind"): ActivityKind,
    ("activity", "status"): ActivityStatus,
    ("activity_steps", "stage"): ActivityStage,
    ("activity_steps", "status"): ActivityStepStatus,
    ("agent_run_events", "kind"): AgentRunEventKind,
    ("agent_run_events", "outcome"): ToolOutcome,
    ("agent_run_events", "state"): ChecklistState,
    ("rule_drafts", "status"): RuleDraftStatus,
    ("rule_draft_steps", "kind"): RuleDraftStepKind,
}


def _tables(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
        return {row[0] for row in rows} - {"alembic_version"}


def test_migrate_builds_the_schema_from_empty(empty_database: DatabaseSettings) -> None:
    engine = create_engine(empty_database.url())
    try:
        with engine.begin() as connection:
            assert current_revision(connection) is None
            migrate_to(connection, "head")
            assert current_revision(connection) == head_revision()
        assert _tables(engine) == EXPECTED_TABLES
    finally:
        engine.dispose()


def test_migrations_downgrade_to_empty_and_upgrade_again(empty_database: DatabaseSettings) -> None:
    engine = create_engine(empty_database.url())
    try:
        with engine.begin() as connection:
            migrate_to(connection, "head")
            migrate_to(connection, "base")
            assert current_revision(connection) is None
        assert _tables(engine) == set()
        with engine.begin() as connection:
            migrate_to(connection, "head")
        assert _tables(engine) == EXPECTED_TABLES
    finally:
        engine.dispose()


def test_each_revision_applies_on_its_own(empty_database: DatabaseSettings) -> None:
    engine = create_engine(empty_database.url())
    try:
        for revision in ("0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008", "0009"):
            with engine.begin() as connection:
                migrate_to(connection, revision)
                assert current_revision(connection) == revision
        with engine.begin() as connection:
            migrate_to(connection, "0003")
            assert current_revision(connection) == "0003"
    finally:
        engine.dispose()


def test_every_tenant_table_has_forced_row_level_security(connect: Callable[..., Engine]) -> None:
    with connect().connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                       EXISTS (SELECT 1 FROM pg_policies p
                                WHERE p.tablename = c.relname
                                  AND p.policyname = 'tenant_isolation') AS has_policy,
                       EXISTS (SELECT 1 FROM information_schema.columns col
                                WHERE col.table_name = c.relname
                                  AND col.column_name = 'tenant_id') AS has_tenant
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname <> 'alembic_version'
                """
            )
        ).all()
    for name, enabled, forced, has_policy, has_tenant in rows:
        if name in NOT_TENANT_DATA:
            assert not has_tenant, name
            continue
        assert has_tenant or name == "tenants", f"{name} has no tenant_id"
        assert enabled and forced and has_policy, f"{name} is missing row-level security"


def _is_enum_check(definition: str, column: str) -> bool:
    """True for a `check_in` constraint on `column`: `column IN (...)`, optionally after
    `column IS NULL OR`. A rule that only mentions the column's values among other conditions
    (`ck_approvals_decided_by`: `status IN (...) OR approver_id IS NOT NULL`) is not one."""
    body = definition.replace(f"({column} IS NULL) OR ", "")
    combined = " OR " in body or " AND " in body
    return bool(re.search(rf"\b{column}\b = ANY", body)) and not combined


def test_enum_checks_match_the_contract_enums(connect: Callable[..., Engine]) -> None:
    with connect().connect() as connection:
        definitions = connection.execute(
            text(
                """
                SELECT rel.relname, pg_get_constraintdef(con.oid)
                  FROM pg_constraint con JOIN pg_class rel ON rel.oid = con.conrelid
                 WHERE con.contype = 'c'
                """
            )
        ).all()
    for (table, column), enum in ENUM_COLUMNS.items():
        matching = [
            definition
            for name, definition in definitions
            if name == table and _is_enum_check(definition, column)
        ]
        assert len(matching) == 1, f"no single enum CHECK on {table}.{column}"
        allowed = set(re.findall(r"'([^']*)'::text", matching[0]))
        expected = {member.value for member in enum} - REFUSED_VALUES.get((table, column), set())
        assert allowed == expected, f"{table}.{column} drifted"


def test_case_history_and_audit_log_are_append_only(connect: Callable[..., Engine]) -> None:
    engine = connect()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB')")
        )
        connection.execute(
            text(
                "INSERT INTO cases (id, tenant_id, triage) "
                "VALUES ('TB-2026-0001', 'talentbridge', true)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO case_events (tenant_id, case_id, seq, type, actor) "
                "VALUES ('talentbridge', 'TB-2026-0001', 1, 'email_received', 'candidate')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, target) "
                "VALUES ('talentbridge', 'system', 'seed', 'clients')"
            )
        )
    for statement in (
        "UPDATE case_events SET type = 'edited'",
        "DELETE FROM case_events",
        "UPDATE audit_log SET action = 'edited'",
        "DELETE FROM audit_log",
    ):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as connection:
            connection.execute(text(statement))
    # Retention may mask a case event's payload, and nothing else (SPEC-18 R18-1).
    for statement in (
        "UPDATE case_events SET type = 'edited'",
        "DELETE FROM case_events",
        "UPDATE audit_log SET action = 'edited'",
    ):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as connection:
            connection.execute(text("SELECT set_config('app.retention', 'on', true)"))
            connection.execute(text(statement))
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.retention', 'on', true)"))
        connection.execute(text("""UPDATE case_events SET payload = '{"masked": true}'"""))


def test_case_references_are_allocated_per_tenant_and_year(connect: Callable[..., Engine]) -> None:
    with connect().begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants VALUES "
                "('talentbridge', 'TalentBridge', 'TB'), ('other', 'Other', 'OT')"
            )
        )
        ids = [
            connection.execute(text(sql)).scalar()
            for sql in (
                "SELECT next_case_id('talentbridge', 2026)",
                "SELECT next_case_id('talentbridge', 2026)",
                "SELECT next_case_id('talentbridge', 2027)",
                "SELECT next_case_id('other', 2026)",
            )
        ]
    assert ids == ["TB-2026-0001", "TB-2026-0002", "TB-2027-0001", "OT-2026-0001"]


def test_constraints_reject_inconsistent_rows(connect: Callable[..., Engine]) -> None:
    engine = connect()
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB')")
        )
    for statement, constraint in (
        (
            "INSERT INTO cases (id, tenant_id) VALUES ('TB-2026-0002', 'talentbridge')",
            "ck_cases_client_unless_triage",
        ),
        (
            "INSERT INTO cases (id, tenant_id, triage) VALUES ('bad-id', 'talentbridge', true)",
            "ck_cases_id",
        ),
        (
            "INSERT INTO cases (id, tenant_id, triage, state) "
            "VALUES ('TB-2026-0003', 'talentbridge', true, 'closed')",
            "ck_cases_closed_at",
        ),
        (
            "INSERT INTO cases (id, tenant_id, triage, state) "
            "VALUES ('TB-2026-0004', 'talentbridge', true, 'approved')",
            "ck_cases_state",
        ),
    ):
        with pytest.raises(DBAPIError, match=constraint), engine.begin() as connection:
            connection.execute(text(statement))
