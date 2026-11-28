"""Corrections and decisions kept as evaluation dataset candidates (SPEC-16 commit 5).

Every reviewer decision teaches something: a corrected value is a labelled extraction case, a
rejected or approved reason is a labelled routing case, an edited email is a drafting case.
Each is stored once per decision (unique on the review, kind and field), with identifiers masked,
for SPEC-23 to export into the evaluation dataset; SPEC-21 also sends them to Langfuse as
scores. No model sees them on the way.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from py_common.masking import mask
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


def _masked(value: Any) -> str:
    return json.dumps(json.loads(mask(json.dumps(value, default=str))), default=str)


async def add_candidate(
    conn: AsyncConnection,
    *,
    tenant_id: str,
    case_id: str,
    review_id: uuid.UUID | None,
    kind: str,
    original: Any,
    corrected: Any,
    reviewer_id: uuid.UUID | None,
    reason_codes: Sequence[str] = (),
    document_id: uuid.UUID | None = None,
    field_path: str | None = None,
) -> None:
    await conn.execute(
        text(
            """
            INSERT INTO dataset_candidates (tenant_id, case_id, review_id, kind, document_id,
                                            field_path, original, corrected, reason_codes,
                                            reviewer_id)
            VALUES (:tenant, :case, :review, :kind, :document, :path, CAST(:original AS jsonb),
                    CAST(:corrected AS jsonb), :codes, :reviewer)
            ON CONFLICT DO NOTHING
            """
        ),
        {
            "tenant": tenant_id,
            "case": case_id,
            "review": review_id,
            "kind": kind,
            "document": document_id,
            "path": field_path,
            "original": _masked(original),
            "corrected": _masked(corrected),
            "codes": list(reason_codes),
            "reviewer": reviewer_id,
        },
    )
