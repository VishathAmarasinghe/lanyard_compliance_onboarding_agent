"""The connected mailbox's table: grants, one live row per tenant, the token rule (SPEC-28)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from lanyard_db.migrate import set_readonly_tenant
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"
SEALED = "v1.c3BlY2ltZW4tc3ludGhldGlj"  # not a real token: tests never hold one


def _as(connection: Connection, tenant: str = TENANT) -> None:
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


def _connect_mailbox(db: Connection, address: str = "compliance@talentbridge.example") -> str:
    return str(
        db.execute(
            text(
                "INSERT INTO mailbox_connections "
                "(tenant_id, email_address, status, scopes, refresh_token_sealed) "
                "VALUES (:t, :a, 'connected', ARRAY['gmail.readonly'], :s) RETURNING id"
            ),
            {"t": TENANT, "a": address, "s": SEALED},
        ).scalar_one()
    )


@pytest.fixture
def tenants(connect: Callable[..., Engine]) -> None:
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )


@pytest.mark.usefixtures("tenants")
def test_the_api_connects_a_mailbox_and_one_is_live_per_tenant(
    connect: Callable[..., Engine],
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db)
        first = _connect_mailbox(db)
    with (
        pytest.raises(DBAPIError, match="uq_mailbox_connections_live"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db)
        _connect_mailbox(db, "other@talentbridge.example")
    # Disconnecting frees the slot, and must drop the token in the same statement.
    with (
        pytest.raises(DBAPIError, match="ck_mailbox_connections_token"),
        connect("lanyard_api").begin() as db,
    ):
        _as(db)
        db.execute(
            text(
                "UPDATE mailbox_connections SET status = 'disconnected', "
                "disconnected_at = now() WHERE id = :id"
            ),
            {"id": first},
        )
    with connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(
            text(
                "UPDATE mailbox_connections SET status = 'disconnected', disconnected_at = now(), "
                "refresh_token_sealed = NULL WHERE id = :id"
            ),
            {"id": first},
        )
        _connect_mailbox(db, "other@talentbridge.example")
    with connect("lanyard_api").begin() as db:
        _as(db, "rival")
        assert db.execute(text("SELECT count(*) FROM mailbox_connections")).scalar_one() == 0


@pytest.mark.usefixtures("tenants")
def test_the_action_runner_reads_and_may_only_mark_the_status(
    connect: Callable[..., Engine],
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db)
        mailbox = _connect_mailbox(db)
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        assert (
            db.execute(text("SELECT refresh_token_sealed FROM mailbox_connections")).scalar_one()
            == SEALED
        )
        db.execute(
            text(
                "UPDATE mailbox_connections SET status = 'needs_reconnect', "
                "last_error = 'Google refused the stored sign-in', updated_at = now() "
                "WHERE id = :id"
            ),
            {"id": mailbox},
        )
    for statement in (
        "UPDATE mailbox_connections SET refresh_token_sealed = 'v1.x'",
        "UPDATE mailbox_connections SET email_address = 'attacker@example.test'",
        "INSERT INTO mailbox_connections (tenant_id, email_address, status, refresh_token_sealed) "
        "VALUES ('talentbridge', 'x@example.test', 'connected', 'v1.x')",
        "DELETE FROM mailbox_connections",
    ):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_workflow").begin() as db,
        ):
            _as(db)
            db.execute(text(statement))


@pytest.mark.usefixtures("tenants")
def test_the_database_ui_never_sees_the_sealed_token(connect: Callable[..., Engine]) -> None:
    with connect().begin() as db:
        assert set_readonly_tenant(db, TENANT)
    with connect("lanyard_api").begin() as db:
        _as(db)
        _connect_mailbox(db)
    with connect("lanyard_readonly").connect() as db:
        assert db.execute(text("SELECT email_address, status FROM mailbox_connections")).one()
    with (
        pytest.raises(DBAPIError, match="permission denied"),
        connect("lanyard_readonly").connect() as db,
    ):
        db.execute(text("SELECT refresh_token_sealed FROM mailbox_connections"))
