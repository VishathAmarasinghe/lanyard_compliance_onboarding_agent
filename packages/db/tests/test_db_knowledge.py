"""Deleting a policy version (migration 0015): only an unused, switched-off, finished version
goes; its original file is queued for the retention sweep; nobody else may delete directly."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"


def _as(connection: Connection, tenant: str = TENANT) -> None:
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


def _policy(
    db: Connection,
    title: str,
    *,
    version: str = "1.0",
    status: str = "ready",
    active: bool = False,
    clean_key: str | None = None,
    tenant: str = TENANT,
) -> str:
    return str(
        db.execute(
            text(
                "INSERT INTO knowledge_documents "
                "(tenant_id, scope, title, version, effective_date, status, active, clean_key) "
                "VALUES (:t, 'shared', :title, :v, '2026-01-01', :s, :a, :k) RETURNING id"
            ),
            {
                "t": tenant,
                "title": title,
                "v": version,
                "s": status,
                "a": active,
                "k": clean_key,
            },
        ).scalar_one()
    )


@pytest.fixture
def world(connect: Callable[..., Engine]) -> dict[str, str]:
    """Policy versions in several states, and one agent run that used one of them."""
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )
        db.execute(
            text("INSERT INTO cases (id, tenant_id, triage) VALUES ('TB-2026-0001', :t, true)"),
            {"t": TENANT},
        )
        db.execute(
            text(
                "INSERT INTO agent_runs (tenant_id, case_id, case_version, versions) "
                "VALUES (:t, 'TB-2026-0001', 1, "
                '\'{"policy_versions": {"Agency standard": "2.0"}}\')'
            ),
            {"t": TENANT},
        )
        return {
            "unused": _policy(db, "Agency standard", clean_key="talentbridge/p/agency-1.pdf"),
            "used": _policy(db, "Agency standard", version="2.0"),
            "active": _policy(db, "UK guidance", active=True),
            "ingesting": _policy(db, "LK summary", status="ingesting"),
            "failed": _policy(db, "Broken upload", status="failed"),
            "rival": _policy(db, "Rival policy", tenant="rival"),
        }


def _delete(connect: Callable[..., Engine], document_id: str) -> None:
    with connect("lanyard_ingestion").begin() as db:
        _as(db)
        db.execute(text("SELECT app.delete_knowledge_document(:id, 'user-1')"), {"id": document_id})


def _left(connect: Callable[..., Engine], document_id: str) -> int:
    with connect().connect() as db:
        return int(
            db.execute(
                text("SELECT count(*) FROM knowledge_documents WHERE id = :id"),
                {"id": document_id},
            ).scalar_one()
        )


def test_an_unused_switched_off_version_is_deleted_and_its_file_queued(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    _delete(connect, world["unused"])
    _delete(connect, world["failed"])
    assert _left(connect, world["unused"]) == 0
    assert _left(connect, world["failed"]) == 0
    assert _left(connect, world["used"]) == 1  # the other version of the same title stays
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        keys = db.execute(text("SELECT clean_key FROM knowledge_file_purges")).scalars().all()
        assert keys == ["talentbridge/p/agency-1.pdf"]  # the failed one had no file
        db.execute(text("DELETE FROM knowledge_file_purges"))  # what retention does
    # Each delete is audited in its own transaction, with who asked and what went.
    with connect().connect() as db:
        audit = db.execute(
            text(
                "SELECT actor, target, details FROM audit_log "
                "WHERE action = 'knowledge.deleted' ORDER BY id"
            )
        ).all()
    assert [(a.actor, a.target) for a in audit] == [
        ("user-1", f"knowledge:{world['unused']}"),
        ("user-1", f"knowledge:{world['failed']}"),
    ]
    assert audit[0].details == {"scope": "shared", "title": "Agency standard", "version": "1.0"}


@pytest.mark.parametrize(
    ("which", "message"),
    [
        ("used", "case decisions relied on this version"),
        ("active", "switch it off before deleting it"),
        ("ingesting", "still being processed"),
        ("rival", "no such policy version"),  # another tenant's row is invisible
    ],
)
def test_a_used_live_unfinished_or_foreign_version_is_refused(
    connect: Callable[..., Engine], world: dict[str, str], which: str, message: str
) -> None:
    with pytest.raises(DBAPIError, match=message):
        _delete(connect, world[which])
    assert _left(connect, world[which]) == 1
    with connect().connect() as db:
        audited = db.execute(
            text("SELECT count(*) FROM audit_log WHERE action = 'knowledge.deleted'")
        ).scalar_one()
    assert audited == 0  # a refusal writes nothing


def test_only_the_ingestion_worker_may_call_it_and_nobody_deletes_directly(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    for role in ("lanyard_api", "lanyard_workflow"):
        with pytest.raises(DBAPIError, match="permission denied"), connect(role).begin() as db:
            _as(db)
            db.execute(
                text("SELECT app.delete_knowledge_document(:id, 'user-1')"),
                {"id": world["unused"]},
            )
    for role in ("lanyard_api", "lanyard_ingestion"):
        with pytest.raises(DBAPIError, match="permission denied"), connect(role).begin() as db:
            _as(db)
            db.execute(text("DELETE FROM knowledge_documents"))
    with (
        pytest.raises(DBAPIError, match="no tenant"),
        connect("lanyard_ingestion").begin() as db,
    ):
        db.execute(
            text("SELECT app.delete_knowledge_document(:id, 'user-1')"), {"id": world["unused"]}
        )
    # Only retention reads and clears the purge queue.
    with pytest.raises(DBAPIError, match="permission denied"), connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(text("SELECT 1 FROM knowledge_file_purges"))
