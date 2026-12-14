"""Supporting documents, and documents that span several photos (SPEC-37).

- `documents.document_type` may be `supporting_document`: a cover letter, CV, transcript,
  reference or service letter, professional certificate, or a page a person filed as "other".
  `requirements.document_type` is unchanged: no requirement may name or accept a supporting
  document, so its constraint keeps refusing the value.
- `documents.parts`: for a document made of several photos of one upload (a form photographed
  page by page), each file and its pages, in page order. `file_id` and `pages` stay the first
  part, so every existing reader of those columns still works. NULL for a one-file document.
- `api_case_documents` gains `parts` as its last column (CREATE OR REPLACE keeps the grants):
  each part with its file's name and clean key, so the viewer can open every photo (the
  photos after the first have no document row of their own).
- `api_case_document_suggestions`: the agent's suggestions for unknown documents from each
  case's latest Checking pass, for the review screen.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | None = None
depends_on: str | None = None

READER = "lanyard_reader"
API = "lanyard_api"

DOCUMENT_TYPES_0002 = (
    "passport",
    "nic",
    "brp",
    "share_code_result",
    "right_to_work_evidence",
    "degree_certificate",
    "police_clearance",
    "signed_nda",
    "background_check_consent",
    "bank_details",
    "offer_contract",
    "emergency_contact",
    "joiner_roster",
    "unknown",
)
DOCUMENT_TYPES = (*DOCUMENT_TYPES_0002, "supporting_document")

_VIEW_0005 = """
        SELECT d.tenant_id, d.case_id, d.id AS document_id, d.file_id, f.filename,
               d.document_type, d.pages, d.quality_notes, f.name_mismatch, d.clean_key,
               d.created_at
          FROM documents d
          JOIN upload_files f ON f.id = d.file_id
          JOIN cases c ON c.id = d.case_id
         WHERE d.deleted_at IS NULL AND app.can_see_client(c.client_id)
"""

_VIEW = """
        SELECT d.tenant_id, d.case_id, d.id AS document_id, d.file_id, f.filename,
               d.document_type, d.pages, d.quality_notes, f.name_mismatch, d.clean_key,
               d.created_at,
               (SELECT jsonb_agg(
                         jsonb_build_object('file_id', pf.id, 'pages', p.part -> 'pages',
                                            'filename', pf.filename, 'clean_key', pf.clean_key)
                         ORDER BY p.n)
                  FROM jsonb_array_elements(d.parts) WITH ORDINALITY AS p(part, n)
                  JOIN upload_files pf ON pf.id = (p.part ->> 'file_id')::uuid) AS parts
          FROM documents d
          JOIN upload_files f ON f.id = d.file_id
          JOIN cases c ON c.id = d.case_id
         WHERE d.deleted_at IS NULL AND app.can_see_client(c.client_id)
"""

_SUGGESTIONS = """
        SELECT DISTINCT ON (e.case_id)
               e.tenant_id, e.case_id, e.seq,
               COALESCE(e.payload -> 'pass_summary' -> 'proposal' -> 'document_suggestions',
                        '[]'::jsonb)
                   AS suggestions
          FROM case_events e
          JOIN cases c ON c.id = e.case_id
         WHERE e.type = 'checking_finished' AND app.can_see_client(c.client_id)
         ORDER BY e.case_id, e.seq DESC
"""

_PARTS_CHECK = """
    parts IS NULL OR (
        jsonb_typeof(parts) = 'array'
        AND jsonb_array_length(parts) >= 2
        AND parts -> 0 ->> 'file_id' = file_id::text
    )
"""


def _in(values: tuple[str, ...]) -> str:
    return "document_type IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _view(body: str, *, replace: bool) -> None:
    if replace:
        op.execute(f"CREATE OR REPLACE VIEW api_case_documents WITH (security_barrier) AS {body}")
    else:
        op.execute("DROP VIEW api_case_documents")
        op.execute(f"CREATE VIEW api_case_documents WITH (security_barrier) AS {body}")
    op.execute(f"ALTER VIEW api_case_documents OWNER TO {READER}")
    op.execute(f"GRANT SELECT ON api_case_documents TO {API}")


def upgrade() -> None:
    op.drop_constraint("ck_documents_type", "documents", type_="check")
    op.create_check_constraint("ck_documents_type", "documents", _in(DOCUMENT_TYPES))
    op.add_column(
        "documents",
        sa.Column(
            "parts",
            postgresql.JSONB,
            nullable=True,
            comment="Each file and its pages when the document spans several photos (SPEC-37)",
        ),
    )
    op.create_check_constraint("ck_documents_parts", "documents", _PARTS_CHECK)
    _view(_VIEW, replace=True)
    op.execute(
        "CREATE VIEW api_case_document_suggestions WITH (security_barrier) AS " + _SUGGESTIONS
    )
    op.execute(f"ALTER VIEW api_case_document_suggestions OWNER TO {READER}")
    op.execute(f"GRANT SELECT ON api_case_document_suggestions TO {API}")


def downgrade() -> None:
    op.execute("DROP VIEW api_case_document_suggestions")
    _view(_VIEW_0005, replace=False)
    op.drop_constraint("ck_documents_parts", "documents", type_="check")
    op.drop_column("documents", "parts")
    op.execute(
        "UPDATE documents SET document_type = 'unknown' WHERE document_type = 'supporting_document'"
    )
    op.drop_constraint("ck_documents_type", "documents", type_="check")
    op.create_check_constraint("ck_documents_type", "documents", _in(DOCUMENT_TYPES_0002))
