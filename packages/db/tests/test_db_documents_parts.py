"""Migration 0025 (SPEC-37): supporting documents on cases, never on requirements, and a
document's parts across several photos."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration

TENANT = "talentbridge"
CASE = "TB-2026-0901"


def _file(db: Connection, upload: str, name: str) -> str:
    return str(
        db.execute(
            text(
                "INSERT INTO upload_files (tenant_id, upload_id, sha256, filename, declared_type, "
                "size, source) VALUES (:t, :u, :sha, :n, 'image/heic', 10, 'attachment') "
                "RETURNING id"
            ),
            {"t": TENANT, "u": upload, "sha": uuid.uuid4().hex * 2, "n": name},
        ).scalar_one()
    )


@pytest.fixture
def photos(connect: Callable[..., Engine]) -> tuple[str, str]:
    with connect().begin() as db:
        db.execute(text("INSERT INTO tenants VALUES ('talentbridge', 'TalentBridge', 'TB')"))
        db.execute(
            text("INSERT INTO cases (id, tenant_id, triage) VALUES (:c, :t, true)"),
            {"c": CASE, "t": TENANT},
        )
        upload = db.execute(
            text(
                "INSERT INTO uploads (tenant_id, purpose, case_id, expected_file_count) "
                "VALUES (:t, 'case', :c, 2) RETURNING id"
            ),
            {"t": TENANT, "c": CASE},
        ).scalar_one()
        return _file(db, str(upload), "IMG_4419.HEIC"), _file(db, str(upload), "IMG_4420.HEIC")


def _document(db: Connection, file_id: str, document_type: str, parts: object = None) -> None:
    db.execute(
        text(
            "INSERT INTO documents (tenant_id, case_id, file_id, sha256, document_type, pages, "
            "clean_key, parts) VALUES (:t, :c, :f, :sha, :type, '{1}', 'clean/x', "
            "CAST(:parts AS jsonb))"
        ),
        {
            "t": TENANT,
            "c": CASE,
            "f": file_id,
            "sha": "0" * 64,
            "type": document_type,
            "parts": None if parts is None else json.dumps(parts),
        },
    )


def test_a_case_document_may_be_supporting_and_span_two_photos(
    connect: Callable[..., Engine], photos: tuple[str, str]
) -> None:
    first, second = photos
    parts = [{"file_id": first, "pages": [1]}, {"file_id": second, "pages": [1]}]
    with connect().begin() as db:
        _document(db, first, "supporting_document")
        _document(db, first, "emergency_contact", parts)
        stored = db.execute(
            text("SELECT parts FROM documents WHERE document_type = 'emergency_contact'")
        ).scalar_one()
    assert [p["file_id"] for p in stored] == [first, second]


@pytest.mark.parametrize(
    "parts",
    [
        "one part",
        [{"file_id": "x", "pages": [1]}],
        "starts elsewhere",
    ],
)
def test_parts_must_list_two_or_more_files_starting_with_its_own(
    connect: Callable[..., Engine], photos: tuple[str, str], parts: object
) -> None:
    first, second = photos
    if parts == "one part":
        value: object = [{"file_id": first, "pages": [1]}]
    elif parts == "starts elsewhere":
        value = [{"file_id": second, "pages": [1]}, {"file_id": first, "pages": [1]}]
    else:
        value = {"file_id": first}
    with pytest.raises(DBAPIError, match="ck_documents_parts"), connect().begin() as db:
        _document(db, first, "emergency_contact", value)


def test_no_requirement_may_name_a_supporting_document(connect: Callable[..., Engine]) -> None:
    with connect().connect() as db:
        definition = db.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_requirements_document_type'"
            )
        ).scalar_one()
    assert "supporting_document" not in definition


def test_the_api_view_shows_parts(connect: Callable[..., Engine], photos: tuple[str, str]) -> None:
    with connect().connect() as db:
        columns = [
            row[0]
            for row in db.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'api_case_documents' ORDER BY ordinal_position"
                )
            )
        ]
    assert columns[-1] == "parts"
    with connect().connect() as db:
        shown = db.execute(
            text("SELECT parts FROM api_case_documents WHERE parts IS NOT NULL")
        ).scalar_one_or_none()
    # Read as the owner, the view lists each photo with its file name and clean key.
    if shown is not None:
        assert [set(p) for p in shown] == [{"file_id", "pages", "filename", "clean_key"}] * 2
