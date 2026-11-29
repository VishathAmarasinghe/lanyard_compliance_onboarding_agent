"""Row-level security, coordinator visibility and per-service grants (R03-2, R03-3; Docker)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date

import pytest
from lanyard_db.migrate import set_readonly_tenant
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"


def _as(connection: Connection, tenant: str | None = TENANT, user: str | None = None) -> None:
    """Set the transaction's tenant and user, as every service does with SET LOCAL."""
    if tenant is not None:
        connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
    if user is not None:
        connection.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": user})


@pytest.fixture
def world(connect: Callable[..., Engine]) -> Iterator[dict[str, str]]:
    """Two tenants; TalentBridge with Lumio, Orbit and Northbank, one case each, and users."""
    users: dict[str, str] = {}
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )
        for tenant, client, country in (
            (TENANT, "lumio", "LK"),
            (TENANT, "orbit", "LK"),
            (TENANT, "northbank", "GB"),
            ("rival", "acme", "GB"),
        ):
            db.execute(
                text(
                    "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                    "automation_enabled, settings, settings_version) "
                    "VALUES (:t, :c, :c, :country, false, true, '{}', 1)"
                ),
                {"t": tenant, "c": client, "country": country},
            )
        for number, (tenant, client) in enumerate(
            ((TENANT, "lumio"), (TENANT, "orbit"), (TENANT, "northbank"), ("rival", "acme")),
            start=1,
        ):
            prefix = "TB" if tenant == TENANT else "RS"
            db.execute(
                text(
                    "INSERT INTO cases (id, tenant_id, client_id, start_date) "
                    "VALUES (:id, :t, :c, :start)"
                ),
                {
                    "id": f"{prefix}-2026-000{number}",
                    "t": tenant,
                    "c": client,
                    "start": date(2026, 12, number),
                },
            )
        db.execute(
            text(
                "INSERT INTO cases (id, tenant_id, triage) "
                "VALUES ('TB-2026-0009', 'talentbridge', true)"
            )
        )
        db.execute(
            text(
                "INSERT INTO approvals (tenant_id, case_id, action_type, payload, idempotency_key) "
                "VALUES ('talentbridge', 'TB-2026-0003', 'save_record', '{}', 'k-northbank')"
            )
        )
        for name, role, clients in (
            ("lumio_coordinator", "coordinator", ["lumio"]),
            ("dilini", "coordinator", ["lumio", "orbit"]),
            ("lead", "compliance_lead", []),
            ("admin", "admin", []),
        ):
            user_id = db.execute(
                text(
                    "INSERT INTO users (tenant_id, email, display_name, role, password_hash) "
                    "VALUES (:t, :e, :n, :r, '$argon2id$v=19$m=65536,t=3,p=4$test') RETURNING id"
                ),
                {"t": TENANT, "e": f"{name}@example.test", "n": name, "r": role},
            ).scalar_one()
            users[name] = str(user_id)
            for client in clients:
                db.execute(
                    text(
                        "INSERT INTO user_client_assignments (tenant_id, user_id, client_id) "
                        "VALUES (:t, :u, :c)"
                    ),
                    {"t": TENANT, "u": user_id, "c": client},
                )
    yield users


@pytest.mark.parametrize("role", ["lanyard_api", "lanyard_workflow", "lanyard_ingestion"])
def test_a_query_without_a_tenant_returns_no_rows(
    connect: Callable[..., Engine], world: dict[str, str], role: str
) -> None:
    readable = {
        "lanyard_api": "users",
        "lanyard_workflow": "cases",
        "lanyard_ingestion": "clients",
    }[role]
    with connect(role).begin() as db:
        assert db.execute(text(f"SELECT count(*) FROM {readable}")).scalar() == 0  # noqa: S608
        _as(db)
        assert db.execute(text(f"SELECT count(*) FROM {readable}")).scalar_one() > 0  # noqa: S608


def test_a_tenant_never_sees_another_tenants_rows(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with connect("lanyard_workflow").begin() as db:
        _as(db, "rival")
        assert db.execute(text("SELECT id FROM cases")).scalars().all() == ["RS-2026-0004"]
        _as(db, TENANT)
        ids = set(db.execute(text("SELECT id FROM cases")).scalars())
        assert "RS-2026-0004" not in ids and len(ids) == 4


def test_a_service_cannot_write_rows_for_another_tenant(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        connect("lanyard_workflow").begin() as db,
    ):
        _as(db, TENANT)
        db.execute(
            text("INSERT INTO cases (id, tenant_id, triage) VALUES ('RS-2026-0099', 'rival', true)")
        )


def _case_list(connect: Callable[..., Engine], user: str | None) -> set[str]:
    with connect("lanyard_api").begin() as db:
        _as(db, TENANT, user)
        return set(db.execute(text("SELECT case_id FROM api_case_list")).scalars())


def test_a_coordinator_sees_only_assigned_clients(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    lumio_only = _case_list(connect, world["lumio_coordinator"])
    assert lumio_only == {"TB-2026-0001", "TB-2026-0009"}  # Lumio, plus the triage case
    with connect("lanyard_api").begin() as db:
        _as(db, TENANT, world["lumio_coordinator"])
        for view in ("api_case_detail", "api_approvals", "api_clients"):
            clients = set(db.execute(text(f"SELECT client_id FROM {view}")).scalars())  # noqa: S608
            assert not clients & {"orbit", "northbank"}, view
    assert _case_list(connect, world["dilini"]) == {"TB-2026-0001", "TB-2026-0002", "TB-2026-0009"}


@pytest.mark.parametrize("user", ["lead", "admin"])
def test_the_compliance_lead_and_admins_see_every_client(
    connect: Callable[..., Engine], world: dict[str, str], user: str
) -> None:
    assert _case_list(connect, world[user]) == {
        "TB-2026-0001",
        "TB-2026-0002",
        "TB-2026-0003",
        "TB-2026-0009",
    }


def test_no_user_means_no_cases(connect: Callable[..., Engine], world: dict[str, str]) -> None:
    assert _case_list(connect, None) == set()


def test_users_view_lists_each_users_clients(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db, TENANT)
        result = db.execute(text("SELECT display_name, client_ids FROM api_users")).all()
        rows: dict[str, list[str]] = {name: clients for name, clients in result}
    assert rows["dilini"] == ["lumio", "orbit"]
    assert rows["admin"] == ["lumio", "northbank", "orbit"]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE cases SET state = 'ready'",
        "SELECT * FROM cases",
        "SELECT * FROM decisions",
        "INSERT INTO case_events (tenant_id, case_id, seq, type, actor) "
        "VALUES ('talentbridge', 'TB-2026-0001', 1, 'x', 'api')",
    ],
)
def test_the_api_role_reads_views_and_cannot_touch_case_tables(
    connect: Callable[..., Engine], world: dict[str, str], statement: str
) -> None:
    with pytest.raises(DBAPIError, match="permission denied"), connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(text(statement))


def test_the_api_may_write_only_api_outbox_rows(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    insert = text(
        "INSERT INTO outbox (tenant_id, producer, message_id, event_type, routing_key, "
        "idempotency_key, envelope) VALUES ('talentbridge', :producer, gen_random_uuid(), "
        "'scan.requested', 'scan.requested', :key, '{}')"
    )
    with connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(insert, {"producer": "api", "key": "k-api"})
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db)
        db.execute(insert, {"producer": "workflow", "key": "k-workflow"})


@pytest.mark.parametrize("table", ["cases", "candidates", "decisions"])
def test_the_ingestion_role_never_touches_cases(
    connect: Callable[..., Engine], world: dict[str, str], table: str
) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        connect("lanyard_ingestion").begin() as db,
    ):
        _as(db)
        db.execute(text(f"SELECT 1 FROM {table}"))  # noqa: S608


def test_service_roles_cannot_bypass_row_level_security(connect: Callable[..., Engine]) -> None:
    with connect().connect() as db:
        rows = db.execute(
            text(
                "SELECT rolname, rolbypassrls, rolsuper, rolcanlogin FROM pg_roles "
                "WHERE rolname LIKE 'lanyard\\_%' AND rolname <> 'lanyard_admin'"
            )
        ).all()
    roles = {name: (bypass, superuser, login) for name, bypass, superuser, login in rows}
    assert set(roles) == {
        "lanyard_api",
        "lanyard_client_admin",
        "lanyard_workflow",
        "lanyard_ingestion",
        "lanyard_knowledge_admin",
        "lanyard_mcp",
        "lanyard_prompts",
        "lanyard_prompt_watchdog",
        "lanyard_reader",
        "lanyard_readonly",
        "lanyard_signoff",
    }
    assert all(not bypass and not superuser for bypass, superuser, _ in roles.values())
    assert roles["lanyard_reader"][2] is False  # the view owner cannot log in
    assert roles["lanyard_client_admin"][2] is False  # delete_client's owner cannot log in
    assert roles["lanyard_knowledge_admin"][2] is False  # same for delete_knowledge_document
    assert roles["lanyard_signoff"][2] is False  # the sign-off functions' owner cannot log in


def _as_mcp(connection: Connection, client: str | None, tenant: str = TENANT) -> None:
    _as(connection, tenant)
    if client is not None:
        connection.execute(text("SELECT set_config('app.mcp_client_id', :c, true)"), {"c": client})


def test_the_mcp_role_sees_only_its_clients_cases_and_nothing_else(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """SPEC-19 R19-5: the MCP server's role reads one view, scoped to the caller's client."""
    with connect("lanyard_mcp").begin() as db:
        _as_mcp(db, None)
        assert db.execute(text("SELECT count(*) FROM mcp_cases")).scalar_one() == 0
        _as_mcp(db, "northbank")
        rows = db.execute(text("SELECT case_id, pending_approvals FROM mcp_cases")).all()
        assert [(r.case_id, r.pending_approvals) for r in rows] == [("TB-2026-0003", 1)]
        _as_mcp(db, "acme")  # another tenant's client, under this tenant
        assert db.execute(text("SELECT count(*) FROM mcp_cases")).scalar_one() == 0
    for table in ("cases", "candidates", "users", "approvals"):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_mcp").begin() as db,
        ):
            _as_mcp(db, "northbank")
            db.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))  # noqa: S608


def test_the_prompts_role_only_records_releases(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """SPEC-22: CI's promotion role adds prompt_releases and audit rows and reads nothing else."""
    with connect("lanyard_prompts").begin() as db:
        _as(db, TENANT)
        db.execute(
            text(
                "INSERT INTO prompt_releases (name, version, label, eval_run_id, released_by) "
                "VALUES ('lanyard/agent/system', 3, 'production', 'eval-1', 'ci')"
            )
        )
        db.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, target) "
                "VALUES (:t, 'ci', 'prompt.promote', 'lanyard/agent/system@3')"
            ),
            {"t": TENANT},
        )
        assert db.execute(text("SELECT count(*) FROM prompt_releases")).scalar_one() == 1
    for statement in (
        "SELECT 1 FROM cases LIMIT 1",
        "SELECT 1 FROM audit_log LIMIT 1",
        "DELETE FROM prompt_releases",
        "UPDATE prompt_releases SET version = 9",
    ):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_prompts").begin() as db,
        ):
            _as(db, TENANT)
            db.execute(text(statement))


def test_the_watchdog_role_reads_releases_and_writes_audit_rows_only(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """SPEC-22 R22-3: the watchdog can restore an approved version but never approve one."""
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO prompt_releases (name, version, label, eval_run_id, released_by) "
                "VALUES ('lanyard/read/nic', 2, 'production', 'eval-2', 'ci')"
            )
        )
    with connect("lanyard_prompt_watchdog").begin() as db:
        _as(db, TENANT)
        rows = db.execute(text("SELECT name, version FROM prompt_releases")).all()
        assert [(r.name, r.version) for r in rows] == [("lanyard/read/nic", 2)]
        db.execute(
            text(
                "INSERT INTO audit_log (tenant_id, actor, action, target) "
                "VALUES (:t, 'prompt-watchdog', 'prompt.label_reverted', 'lanyard/read/nic@2')"
            ),
            {"t": TENANT},
        )
    for statement in (
        "INSERT INTO prompt_releases (name, version, label, eval_run_id, released_by) "
        "VALUES ('lanyard/read/nic', 3, 'production', 'x', 'watchdog')",
        "UPDATE prompt_releases SET version = 9",
        "DELETE FROM prompt_releases",
        "SELECT 1 FROM audit_log LIMIT 1",
        "SELECT 1 FROM cases LIMIT 1",
    ):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_prompt_watchdog").begin() as db,
        ):
            _as(db, TENANT)
            db.execute(text(statement))


def test_the_case_view_links_the_latest_runs_trace_or_the_intakes(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """SPEC-21 R21-2: the case page's trace link is the latest agent run's trace, or the
    intake's trace (stored on the case) while the case has no run yet."""
    intake, run = "a" * 32, "b" * 32

    def link() -> str | None:
        with connect("lanyard_api").begin() as db:
            _as(db, TENANT, world["lead"])
            value: str | None = db.execute(
                text("SELECT trace_id FROM api_case_detail WHERE case_id = 'TB-2026-0001'")
            ).scalar_one()
            return value

    assert link() is None
    with connect().begin() as db:
        db.execute(text("UPDATE cases SET trace_id = :t WHERE id = 'TB-2026-0001'"), {"t": intake})
    assert link() == intake
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO agent_runs (id, tenant_id, case_id, case_version, started_at, "
                "trace_id, observation_id) VALUES (gen_random_uuid(), :tenant, 'TB-2026-0001', "
                "1, now(), :t, 'c0ffee0123456789')"
            ),
            {"tenant": TENANT, "t": run},
        )
    assert link() == run
    with pytest.raises(DBAPIError, match="ck_cases_trace_id"), connect().begin() as db:
        db.execute(text("UPDATE cases SET trace_id = 'not-a-trace' WHERE id = 'TB-2026-0001'"))


def test_the_readonly_role_reads_one_tenant_and_writes_nothing(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """SPEC-25 R25-5: the database UI's role reads under row-level security and changes nothing."""
    with connect().begin() as db:
        assert set_readonly_tenant(db, TENANT)
    with connect("lanyard_readonly").connect() as db:
        # Its sessions start scoped to the default tenant: no SET needed to browse.
        assert db.execute(text("SELECT app.tenant_id()")).scalar_one() == TENANT
        assert db.execute(text("SELECT count(*) FROM cases")).scalar_one() > 0
        db.execute(text("SELECT email, role FROM users"))  # every column but the password hash
        db.execute(text("SET app.tenant_id = 'acme'"))
        assert db.execute(text("SELECT count(*) FROM cases")).scalar_one() == 0
    for statement, error in (
        ("UPDATE cases SET state = state", "read-only transaction"),
        ("DELETE FROM audit_log", "read-only transaction"),
        ("SELECT password_hash FROM users", "permission denied"),
        ("SELECT 1 FROM sessions", "permission denied"),
    ):
        with (
            pytest.raises(DBAPIError, match=error),
            connect("lanyard_readonly").begin() as db,
        ):
            db.execute(text(statement))
    # Even with read-only switched off for the transaction, it holds no write privilege.
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        connect("lanyard_readonly").begin() as db,
    ):
        db.execute(text("SET TRANSACTION READ WRITE"))
        db.execute(text("UPDATE cases SET state = state"))


def _add_client(db: Connection, client: str) -> None:
    db.execute(
        text(
            "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
            "automation_enabled, settings, settings_version) "
            "VALUES (:t, :c, :c, 'LK', false, false, '{}', 1)"
        ),
        {"t": TENANT, "c": client},
    )
    db.execute(
        text(
            "INSERT INTO client_settings_versions "
            "(tenant_id, client_id, version, settings, effective_from, source) "
            "VALUES (:t, :c, 1, '{}', now(), 'admin')"
        ),
        {"t": TENANT, "c": client},
    )
    db.execute(
        text(
            "INSERT INTO email_templates (tenant_id, client_id, purpose, subject, body, "
            "content_sha256) VALUES (:t, :c, 'reminder', 's', 'b', 'x')"
        ),
        {"t": TENANT, "c": client},
    )
    db.execute(
        text(
            "INSERT INTO rule_sets (tenant_id, scope, layer, country, version, effective_date, "
            "content_sha256) VALUES (:t, :c, 'client', NULL, 1, '2026-01-01', 'x')"
        ),
        {"t": TENANT, "c": client},
    )


def test_the_api_adds_a_client_and_removes_one_without_history(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    """Adding and removing clients (admin screen): only a client with no history may go."""
    with connect("lanyard_api").begin() as db:
        _as(db, TENANT)
        _add_client(db, "fresh")
    with connect("lanyard_api").begin() as db:
        _as(db, TENANT)
        db.execute(text("SELECT app.delete_client('fresh')"))
    with connect().connect() as db:
        for table, column in (
            ("clients", "id"),
            ("client_settings_versions", "client_id"),
            ("email_templates", "client_id"),
            ("rule_sets", "scope"),
        ):
            left = db.execute(
                text(f"SELECT count(*) FROM {table} WHERE {column} = 'fresh'")  # noqa: S608
            ).scalar_one()
            assert left == 0, table


def test_delete_client_refuses_a_client_with_history_or_another_tenants(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="the client has cases"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db, TENANT)
        db.execute(text("SELECT app.delete_client('lumio')"))
    # Another tenant's client is invisible under row-level security: "no such client".
    with (
        pytest.raises(DBAPIError, match="no such client"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db, TENANT)
        db.execute(text("SELECT app.delete_client('acme')"))
    with pytest.raises(DBAPIError, match="no tenant"), connect("lanyard_api").begin() as db:
        db.execute(text("SELECT app.delete_client('lumio')"))
    # The API itself still cannot delete clients or rule sets directly.
    for statement in ("DELETE FROM clients", "DELETE FROM rule_sets"):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_api").begin() as db,
        ):
            _as(db, TENANT)
            db.execute(text(statement))
