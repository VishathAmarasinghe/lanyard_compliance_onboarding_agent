"""Rule drafts (migration 0022, SPEC-36): tenant row security, the API writes only its own
columns, a saved version records its draft, and a deleted client takes its drafts with it."""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"
DOC = str(uuid.uuid4())


def _as(connection: Connection, tenant: str = TENANT) -> None:
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


@pytest.fixture
def world(connect: Callable[..., Engine]) -> dict[str, str]:
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )
        for tenant, client in ((TENANT, "harbour"), ("rival", "rivalco")):
            db.execute(
                text(
                    "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                    "automation_enabled, settings, settings_version) "
                    "VALUES (:t, :c, :c, 'LK', false, true, '{}', 1)"
                ),
                {"t": tenant, "c": client},
            )
        lead = db.execute(
            text(
                "INSERT INTO users (tenant_id, email, display_name, role, password_hash) "
                "VALUES (:t, 'lead@example.test', 'Lead', 'compliance_lead', "
                "'$argon2id$v=19$m=65536,t=3,p=4$test') RETURNING id"
            ),
            {"t": TENANT},
        ).scalar_one()
        ours = db.execute(
            text(
                "INSERT INTO rule_drafts (tenant_id, client_id, document_ids, requested_by) "
                "VALUES (:t, 'harbour', ARRAY[CAST(:d AS uuid)], :u) RETURNING id"
            ),
            {"t": TENANT, "d": DOC, "u": lead},
        ).scalar_one()
        theirs = db.execute(
            text(
                "INSERT INTO rule_drafts (tenant_id, client_id, document_ids) "
                "VALUES ('rival', 'rivalco', ARRAY[CAST(:d AS uuid)]) RETURNING id"
            ),
            {"d": DOC},
        ).scalar_one()
        db.execute(
            text(
                "INSERT INTO rule_draft_steps (tenant_id, draft_id, seq, kind, label) "
                "VALUES (:t, :id, 0, 'rules', 'Looked up the rules')"
            ),
            {"t": TENANT, "id": ours},
        )
    return {"ours": str(ours), "theirs": str(theirs), "lead": str(lead)}


def test_each_tenant_sees_only_its_own_drafts(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    for role in ("lanyard_api", "lanyard_workflow"):
        with connect(role).begin() as db:
            _as(db)
            ids = {str(r) for r in db.execute(text("SELECT id FROM rule_drafts")).scalars()}
            assert ids == {world["ours"]}
            steps = db.execute(text("SELECT count(*) FROM rule_draft_steps")).scalar_one()
            assert steps == 1


def test_the_api_writes_only_its_own_columns(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(
            text(
                "UPDATE rule_drafts SET status = 'discarded', discarded_at = now() WHERE id = :id"
            ),
            {"id": world["ours"]},
        )
    for column, value in (("draft", "'{}'::jsonb"), ("backtest", "'{}'::jsonb"), ("error", "'x'")):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_api").begin() as db,
        ):
            _as(db)
            db.execute(
                text(f"UPDATE rule_drafts SET {column} = {value} WHERE id = :id"),  # noqa: S608
                {"id": world["ours"]},
            )
    with pytest.raises(DBAPIError, match="permission denied"), connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(
            text(
                "INSERT INTO rule_draft_steps (tenant_id, draft_id, seq, kind, label) "
                "VALUES ('talentbridge', :id, 1, 'model', 'x')"
            ),
            {"id": world["ours"]},
        )


def test_a_ready_draft_needs_its_draft_and_a_saved_one_its_version(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="ck_rule_drafts_ready"),
        connect("lanyard_workflow").begin() as db,
    ):
        _as(db)
        db.execute(
            text("UPDATE rule_drafts SET status = 'ready' WHERE id = :id"), {"id": world["ours"]}
        )
    with (
        pytest.raises(DBAPIError, match="ck_rule_drafts_saved"),
        connect("lanyard_workflow").begin() as db,
    ):
        _as(db)
        db.execute(
            text("UPDATE rule_drafts SET status = 'saved', draft = '{}' WHERE id = :id"),
            {"id": world["ours"]},
        )


def test_a_saved_version_records_its_draft_and_survives_the_draft(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(
            text(
                "INSERT INTO rule_sets (tenant_id, scope, layer, version, effective_date, "
                "content_sha256, source_draft_id) "
                "VALUES (:t, 'harbour', 'client', 1, '2026-12-04', 'sha', :d)"
            ),
            {"t": TENANT, "d": world["ours"]},
        )
    with connect("lanyard_workflow").begin() as db:
        _as(db)
        db.execute(text("DELETE FROM rule_drafts WHERE id = :id"), {"id": world["ours"]})
    with connect().connect() as db:
        source = db.execute(
            text("SELECT source_draft_id FROM rule_sets WHERE scope = 'harbour'")
        ).scalar_one()
        assert source is None


def test_deleting_a_client_deletes_its_drafts(
    connect: Callable[..., Engine], world: dict[str, str]
) -> None:
    with connect("lanyard_api").begin() as db:
        _as(db)
        db.execute(text("SELECT app.delete_client('harbour')"))
    with connect().connect() as db:
        left = db.execute(
            text("SELECT count(*) FROM rule_drafts WHERE client_id = 'harbour'")
        ).scalar_one()
        steps = db.execute(text("SELECT count(*) FROM rule_draft_steps")).scalar_one()
    assert (left, steps) == (0, 0)
