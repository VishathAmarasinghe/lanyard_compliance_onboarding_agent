"""The activity board's tables and views: who sees which card, and who may write (SPEC-29)."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"


def _as(db: Connection, user: str | None = None, tenant: str = TENANT) -> None:
    db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
    if user:
        db.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": user})


def _card(db: Connection, title: str, *, case: str | None, client: str | None) -> str:
    return str(
        db.execute(
            text(
                "INSERT INTO activity (tenant_id, kind, title, case_id, client_id) "
                "VALUES (:t, 'email', :title, :case, :client) RETURNING id"
            ),
            {"t": TENANT, "title": title, "case": case, "client": client},
        ).scalar_one()
    )


@pytest.fixture
def board(connect: Callable[..., Engine]) -> Iterator[dict[str, str]]:
    """Cards for Lumio and Orbit, a triage card, and a card with no case; four users."""
    users: dict[str, str] = {}
    with connect().begin() as db:
        db.execute(text("INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB')"))
        db.execute(text("INSERT INTO tenants VALUES ('rival', 'Rival Staffing', 'RS')"))
        for client in ("lumio", "orbit"):
            db.execute(
                text(
                    "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                    "automation_enabled, settings, settings_version) "
                    "VALUES (:t, :c, :c, 'LK', false, true, '{}', 1)"
                ),
                {"t": TENANT, "c": client},
            )
        for name, role, clients in (
            ("lumio_coordinator", "coordinator", ["lumio"]),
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
                        "INSERT INTO user_client_assignments (user_id, client_id, tenant_id) "
                        "VALUES (:u, :c, :t)"
                    ),
                    {"u": user_id, "c": client, "t": TENANT},
                )
    with connect("lanyard_api").begin() as db:
        _as(db)
        users["lumio_card"] = _card(db, "Lumio email", case="TB-2026-0001", client="lumio")
        users["orbit_card"] = _card(db, "Orbit email", case="TB-2026-0002", client="orbit")
        users["triage_card"] = _card(db, "Triage email", case="TB-2026-0009", client=None)
        users["refused_card"] = _card(db, "Refused email", case=None, client=None)
    yield users


def _titles(connect: Callable[..., Engine], user: str) -> set[str]:
    with connect("lanyard_api").begin() as db:
        _as(db, user)
        return set(db.execute(text("SELECT title FROM api_activity")).scalars())


def test_a_coordinator_sees_their_clients_and_triage_but_not_refused_emails(
    connect: Callable[..., Engine], board: dict[str, str]
) -> None:
    assert _titles(connect, board["lumio_coordinator"]) == {"Lumio email", "Triage email"}


@pytest.mark.parametrize("role", ["lead", "admin"])
def test_leads_and_admins_see_every_card(
    connect: Callable[..., Engine], board: dict[str, str], role: str
) -> None:
    assert _titles(connect, board[role]) == {
        "Lumio email",
        "Orbit email",
        "Triage email",
        "Refused email",
    }


def test_no_user_means_no_cards_and_steps_follow_their_card(
    connect: Callable[..., Engine], board: dict[str, str]
) -> None:
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        for card in (board["lumio_card"], board["orbit_card"]):
            db.execute(
                text(
                    "INSERT INTO activity_steps (tenant_id, activity_id, stage, status, label, "
                    "finished_at) VALUES (:t, :a, 'received', 'done', 'Email received', now())"
                ),
                {"t": TENANT, "a": card},
            )
    with connect("lanyard_api").begin() as db:
        _as(db)
        assert db.execute(text("SELECT count(*) FROM api_activity")).scalar_one() == 0
        _as(db, board["lumio_coordinator"])
        steps = db.execute(text("SELECT activity_id FROM api_activity_steps")).scalars().all()
        assert [str(step) for step in steps] == [board["lumio_card"]]


def test_another_tenant_sees_nothing_and_cannot_write_here(
    connect: Callable[..., Engine], board: dict[str, str]
) -> None:
    with connect("lanyard_workflow").begin() as db:
        _as(db, tenant="rival")
        assert db.execute(text("SELECT count(*) FROM activity")).scalar_one() == 0
    with (
        pytest.raises(DBAPIError, match="row-level security"),
        connect("lanyard_workflow").begin() as db,
    ):
        _as(db, tenant="rival")
        db.execute(
            text("INSERT INTO activity (tenant_id, kind, title) VALUES (:t, 'email', 'x')"),
            {"t": TENANT},
        )


def test_the_api_cannot_delete_and_the_workflow_can(
    connect: Callable[..., Engine], board: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db)
        db.execute(text("DELETE FROM activity WHERE id = :id"), {"id": board["orbit_card"]})
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        db.execute(
            text(
                "INSERT INTO activity_steps (tenant_id, activity_id, stage, status, label) "
                "VALUES (:t, :a, 'agent', 'running', 'Agent checking')"
            ),
            {"t": TENANT, "a": board["orbit_card"]},
        )
        db.execute(text("DELETE FROM activity WHERE id = :id"), {"id": board["orbit_card"]})
        left = db.execute(
            text("SELECT count(*) FROM activity_steps WHERE activity_id = :a"),
            {"a": board["orbit_card"]},
        ).scalar_one()
        assert left == 0


def test_a_card_is_finished_exactly_when_it_stops_running(
    connect: Callable[..., Engine], board: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="ck_activity_finished"),
        connect("lanyard_workflow").begin() as db,
    ):
        _as(db)
        db.execute(
            text("UPDATE activity SET status = 'done' WHERE id = :id"), {"id": board["lumio_card"]}
        )
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        db.execute(
            text(
                "UPDATE activity SET status = 'done', finished_at = now(), "
                "outcome = 'Needs review' WHERE id = :id"
            ),
            {"id": board["lumio_card"]},
        )
