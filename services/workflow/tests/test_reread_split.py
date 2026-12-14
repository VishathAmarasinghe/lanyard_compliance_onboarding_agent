"""SPEC-37 against a real Postgres, found on TB-2026-0003 after release f3375e0: reading a file
again replaces its earlier split (no stale "degree p. 7" beside "transcript pp. 7-8"), and the
second photo of a document across photos counts as read (no "1 file(s) not read")."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

import pytest
from lanyard_workflow.agent.persist import _retire_earlier_split
from lanyard_workflow.gate.inputs import files_with_readings
from review_kit import execute
from test_review_flows import kasun_in_review
from workflow_testkit import TENANT, rows

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration


def _document(env: Env, case_id: str) -> tuple[uuid.UUID, uuid.UUID]:
    found = rows(
        env.admin,
        "SELECT id, file_id FROM documents WHERE case_id = :c AND deleted_at IS NULL",
        c=case_id,
    )
    assert len(found) == 1
    return uuid.UUID(str(found[0].id)), uuid.UUID(str(found[0].file_id))


def _add_read_document(env: Env, case_id: str, file_id: uuid.UUID, pages: list[int]) -> uuid.UUID:
    """An earlier reading's document on the same file, with its (current) extraction."""
    document_id = uuid.uuid4()
    execute(
        env,
        "INSERT INTO documents (id, tenant_id, case_id, file_id, sha256, document_type, pages, "
        "clean_key) SELECT :d, tenant_id, case_id, file_id, sha256, 'unknown', :pages, clean_key "
        "FROM documents WHERE case_id = :c AND file_id = :f LIMIT 1",
        d=document_id,
        c=case_id,
        f=file_id,
        pages=pages,
    )
    data = {
        "document_id": str(document_id),
        "file_id": str(file_id),
        "pages": pages,
        "data": {"document_type": "unknown"},
    }
    execute(
        env,
        "INSERT INTO extractions (tenant_id, document_id, case_id, schema_version, data) "
        "VALUES (:t, :d, :c, 1, CAST(:data AS jsonb))",
        t=TENANT,
        d=document_id,
        c=case_id,
        data=json.dumps(data),
    )
    return document_id


async def test_a_new_reading_retires_the_files_earlier_split(env: Env) -> None:
    case_id, _runner = await kasun_in_review(env)
    placeholder, file_id = _document(env, case_id)
    stale = _add_read_document(env, case_id, file_id, [2])  # the earlier reading's split
    kept = _add_read_document(env, case_id, file_id, [1, 2])  # this reading's document

    async with env.db.transaction(TENANT) as conn:
        await _retire_earlier_split(conn, case_id, [file_id], [kept])

    state = {
        r.id: r
        for r in rows(
            env.admin,
            "SELECT d.id, d.deleted_at IS NOT NULL AS gone, "
            "COALESCE(bool_and(x.superseded_at IS NOT NULL), false) AS superseded "
            "FROM documents d LEFT JOIN extractions x ON x.document_id = d.id "
            "WHERE d.case_id = :c GROUP BY d.id",
            c=case_id,
        )
    }
    assert state[stale].gone and state[stale].superseded
    assert not state[kept].gone and not state[kept].superseded
    # A placeholder without a reading is the placeholder rule's to replace, not this one's.
    assert not state[placeholder].gone
    # The rows stay for the record; nothing else on the case changes.
    async with env.db.transaction(TENANT) as conn:
        assert await files_with_readings(conn, case_id) == {str(file_id)}


async def test_every_photo_of_a_set_counts_as_read(env: Env) -> None:
    case_id, _runner = await kasun_in_review(env)
    _placeholder, file_id = _document(env, case_id)
    document_id = _add_read_document(env, case_id, file_id, [1])
    second = uuid.uuid4()  # the set's second photo (only its ID is listed in `parts`)
    parts = [
        {"file_id": str(file_id), "pages": [1]},
        {"file_id": str(second), "pages": [1]},
    ]
    execute(
        env,
        "UPDATE documents SET parts = CAST(:parts AS jsonb) WHERE id = :d",
        d=document_id,
        parts=json.dumps(parts),
    )

    async with env.db.transaction(TENANT) as conn:
        assert await files_with_readings(conn, case_id) == {str(file_id), str(second)}
