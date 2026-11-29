"""The ingestion worker records a policy file's outcome (migration 0016): only the scan-result
columns and `ingest_failure_reason`, and only on policy uploads of its own tenant."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"
SHA = "0" * 64


def _as(connection: Connection, tenant: str = TENANT) -> None:
    connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})


def _file(db: Connection, purpose: str, *, tenant: str = TENANT) -> str:
    upload = db.execute(
        text(
            "INSERT INTO uploads (tenant_id, purpose, knowledge_scope, expected_file_count) "
            "VALUES (:t, :p, :s, 1) RETURNING id"
        ),
        {"t": tenant, "p": purpose, "s": "lumio" if purpose == "policy" else None},
    ).scalar_one()
    return str(
        db.execute(
            text(
                "INSERT INTO upload_files (tenant_id, upload_id, sha256, filename, declared_type, "
                "size, source) VALUES (:t, :u, :sha, 'policy.md', 'text/markdown', 10, "
                "'manual_upload') RETURNING id"
            ),
            {"t": tenant, "u": upload, "sha": SHA},
        ).scalar_one()
    )


@pytest.fixture
def files(connect: Callable[..., Engine]) -> dict[str, str]:
    with connect().begin() as db:
        db.execute(
            text(
                "INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB'), "
                "('rival', 'Rival Staffing', 'RS')"
            )
        )
        db.execute(
            text(
                "INSERT INTO clients (tenant_id, id, name, country, auto_approval, "
                "automation_enabled, settings, settings_version) "
                "VALUES (:t, 'lumio', 'Lumio', 'LK', false, true, '{}', 1), "
                "('rival', 'lumio', 'Lumio', 'LK', false, true, '{}', 1)"
            ),
            {"t": TENANT},
        )
        return {
            "policy": _file(db, "policy"),
            "case": _file(db, "case"),
            "rival": _file(db, "policy", tenant="rival"),
        }


def _refuse(connect: Callable[..., Engine], file_id: str) -> int:
    with connect("lanyard_ingestion").begin() as db:
        _as(db)
        return db.execute(
            text(
                "UPDATE upload_files SET scan_status = 'failed', "
                "scan_failure_reason = 'unsupported', scanned_at = now() WHERE id = :id"
            ),
            {"id": file_id},
        ).rowcount


def _status(connect: Callable[..., Engine], file_id: str) -> tuple[str, str | None]:
    with connect().connect() as db:
        row = db.execute(
            text("SELECT scan_status, scan_failure_reason FROM upload_files WHERE id = :id"),
            {"id": file_id},
        ).one()
        return row[0], row[1]


def test_ingestion_records_a_refused_policy_file(
    connect: Callable[..., Engine], files: dict[str, str]
) -> None:
    assert _refuse(connect, files["policy"]) == 1
    assert _status(connect, files["policy"]) == ("failed", "unsupported")
    with connect("lanyard_ingestion").begin() as db:
        _as(db)
        db.execute(
            text("UPDATE upload_files SET ingest_failure_reason = :r WHERE id = :id"),
            {"r": "document control block has no version", "id": files["policy"]},
        )


def test_ingestion_cannot_touch_a_case_upload_or_another_tenant(
    connect: Callable[..., Engine], files: dict[str, str]
) -> None:
    assert _refuse(connect, files["case"]) == 0  # the restrictive policy hides the row
    assert _refuse(connect, files["rival"]) == 0  # tenant isolation
    assert _status(connect, files["case"]) == ("pending", None)
    assert _status(connect, files["rival"]) == ("pending", None)


def test_ingestion_cannot_change_a_file_s_identity(
    connect: Callable[..., Engine], files: dict[str, str]
) -> None:
    for column in ("filename", "sha256", "upload_id", "source"):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            connect("lanyard_ingestion").begin() as db,
        ):
            _as(db)
            db.execute(
                text(f"UPDATE upload_files SET {column} = {column} WHERE id = :id"),  # noqa: S608
                {"id": files["policy"]},
            )


def test_an_ingest_failure_reason_is_bounded(
    connect: Callable[..., Engine], files: dict[str, str]
) -> None:
    with (
        pytest.raises(DBAPIError, match="ck_upload_files_ingest_failure_length"),
        connect().begin() as db,
    ):
        db.execute(
            text("UPDATE upload_files SET ingest_failure_reason = :r WHERE id = :id"),
            {"r": "x" * 501, "id": files["policy"]},
        )
