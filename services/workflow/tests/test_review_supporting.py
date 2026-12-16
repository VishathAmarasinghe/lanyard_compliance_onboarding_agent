"""SPEC-37 against a real Postgres: a person files an unknown page as a supporting document (the
UNKNOWN_DOCUMENT citation clears and the answer is recorded with the agent's suggestion), or
leaves it unknown (recorded, nothing changes)."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_contracts.documents import Extraction
from review_kit import decide, events, execute, packet, version_of
from test_review_flows import kasun_in_review
from workflow_testkit import TENANT, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration


def _unknown_page(env: Env, case_id: str) -> uuid.UUID:
    """The case's document becomes one unknown page, with a suggestion in the latest pass."""
    document = rows(env.admin, "SELECT id, file_id FROM documents WHERE case_id = :c", c=case_id)[0]
    execute(env, "UPDATE documents SET document_type = 'unknown' WHERE id = :d", d=document.id)
    execute(
        env,
        "UPDATE extractions SET superseded_at = now() WHERE document_id = :d "
        "AND superseded_at IS NULL",
        d=document.id,
    )
    data = Extraction.model_validate(
        {
            "document_id": str(document.id),
            "file_id": str(document.file_id),
            "pages": [1],
            "data": {"document_type": "unknown"},
        }
    ).model_dump_json()
    execute(
        env,
        "INSERT INTO extractions (tenant_id, document_id, case_id, schema_version, data) "
        "VALUES (:t, :d, :c, 1, CAST(:data AS jsonb))",
        t=TENANT,
        d=document.id,
        c=case_id,
        data=data,
    )
    suggestion = {
        "document_id": str(document.id),
        "label": "Utility bill, likely proof of address",
        "kind": None,
        "sensitive": False,
        "reason": "The page shows a meter reading and an amount due.",
        "citations": [f"document:{document.id}"],
    }
    execute(
        env,
        # The history is append-only: a later pass summary carries the suggestion.
        "INSERT INTO case_events (tenant_id, case_id, seq, type, payload, actor, state) "
        "SELECT e.tenant_id, e.case_id, (SELECT max(seq) + 1 FROM case_events WHERE case_id = :c), "
        "e.type, jsonb_set(e.payload, '{pass_summary,proposal,document_suggestions}', "
        "CAST(:items AS jsonb)), "
        "e.actor, e.state FROM case_events e WHERE e.case_id = :c AND e.type = 'checking_finished' "
        "ORDER BY e.seq DESC LIMIT 1",
        c=case_id,
        items=json.dumps([suggestion]),
    )
    return uuid.UUID(str(document.id))


def _filed(env: Env, case_id: str) -> list[Any]:
    return rows(
        env.admin,
        "SELECT actor, payload FROM case_events WHERE case_id = :c AND type = 'document_filed' "
        "ORDER BY seq",
        c=case_id,
    )


async def test_filing_the_only_unknown_page_as_other_lets_the_case_continue(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    document_id = _unknown_page(env, case_id)
    # A gate pass on the unknown page cites it.
    await decide(
        env, runner, case_id, {"kind": "leave_document_unknown", "document_id": str(document_id)}
    )
    filed = _filed(env, case_id)
    assert filed[-1].payload["answer"] == "leave_document_unknown"
    assert filed[-1].payload["suggestion"]["label"] == "Utility bill, likely proof of address"
    assert str(env.seed.dilini) in str(filed[-1].actor)

    before = version_of(env, case_id)
    await decide(
        env,
        runner,
        case_id,
        {
            "kind": "file_as_supporting",
            "document_id": str(document_id),
            "supporting_kind": "other",
            "label": "Proof of address",
        },
    )
    # The case continues: a gate pass runs after the filing (the version moves only when the
    # state does, and this case keeps its other reasons).
    after = events(env, case_id)
    assert after[-3:] == ["document_filed", "review_applied", "actions_planned"]
    assert version_of(env, case_id) >= before
    assert not any(
        f"document:{document_id}" in r["citations"]
        for r in packet(env, case_id)
        if r["code"] == "UNKNOWN_DOCUMENT"
    )
    current = scalar(
        env.admin,
        "SELECT data FROM extractions WHERE document_id = :d AND superseded_at IS NULL",
        d=document_id,
    )
    assert current["data"] == {
        "document_type": "supporting_document",
        "holder_name": current["data"]["holder_name"],
        "kind": "other",
        "label": "Proof of address",
    }
    assert current["data"]["holder_name"]["status"] == "not_found"
    assert (
        scalar(env.admin, "SELECT document_type FROM documents WHERE id = :d", d=document_id)
        == "supporting_document"
    )
    answer = _filed(env, case_id)[-1].payload
    assert (answer["supporting_kind"], answer["label"]) == ("other", "Proof of address")
    assert answer["suggestion"]["label"] == "Utility bill, likely proof of address"
    assert "document_filed" in events(env, case_id)


async def test_a_known_document_is_never_filed(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    document = rows(env.admin, "SELECT id FROM documents WHERE case_id = :c", c=case_id)[0]
    execute(env, "UPDATE documents SET document_type = 'nic' WHERE id = :d", d=document.id)
    await decide(
        env,
        runner,
        case_id,
        {"kind": "file_as_supporting", "document_id": str(document.id), "supporting_kind": "cv"},
    )
    assert "document_filing_refused" in events(env, case_id)
    assert _filed(env, case_id) == []
