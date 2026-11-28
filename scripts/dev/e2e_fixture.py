"""Fixtures for the Playwright review flow (SPEC-17 commit 5), against the local stack.

`passport-extraction CASE_ID` gives the case's first document a passport reading from the
contract fixtures (Priya's specimen passport), with an evidence box on the given names, so the
review screen has a value to highlight and to correct. The stack runs the stub checker for this
flow (`WORKFLOW_AGENT=false`): no model is called, so no document is read. Runs as the admin
role, like `make seed`; prints the document ID.
Synthetic data only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lanyard_contracts.documents import Extraction
from lanyard_db.settings import DatabaseSettings
from sqlalchemy import create_engine, text

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "packages/contracts/tests/fixtures/Extraction/priya-passport.json"
)
TENANT = "talentbridge"


def passport_extraction(case_id: str) -> str:
    engine = create_engine(DatabaseSettings.from_env().url())
    try:
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
            document = conn.execute(
                text(
                    "SELECT id, file_id FROM documents WHERE case_id = :c AND deleted_at IS NULL "
                    "ORDER BY created_at, id LIMIT 1"
                ),
                {"c": case_id},
            ).first()
            if document is None:
                raise SystemExit(f"{case_id} has no document yet")
            existing = conn.execute(
                text("SELECT 1 FROM extractions WHERE document_id = :d LIMIT 1"),
                {"d": document.id},
            ).first()
            if existing is not None:  # already given a reading: run again, change nothing
                return str(document.id)
            data = json.loads(FIXTURE.read_text(encoding="utf-8"))
            data["document_id"], data["file_id"] = str(document.id), str(document.file_id)
            for field in data["data"].values():
                if isinstance(field, dict) and isinstance(field.get("evidence"), dict):
                    field["evidence"]["file_id"] = str(document.file_id)
            # An evidence box for the given names, so the viewer has one to draw.
            data["data"]["given_names"]["evidence"]["bbox"] = [0.30, 0.20, 0.70, 0.26]
            extraction = Extraction.model_validate(data)
            conn.execute(
                text("UPDATE documents SET document_type = 'passport' WHERE id = :d"),
                {"d": document.id},
            )
            conn.execute(
                text(
                    "INSERT INTO extractions (tenant_id, document_id, case_id, schema_version, "
                    "data) VALUES (:t, :d, :c, 1, CAST(:data AS jsonb))"
                ),
                {
                    "t": TENANT,
                    "d": document.id,
                    "c": case_id,
                    "data": extraction.model_dump_json(),
                },
            )
            return str(document.id)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/dev/e2e_fixture.py")
    sub = parser.add_subparsers(dest="command", required=True)
    passport = sub.add_parser("passport-extraction", help="add a passport reading to a case")
    passport.add_argument("case_id")
    args = parser.parse_args(argv)
    if args.command == "passport-extraction":
        print(passport_extraction(args.case_id))
    return 0


if __name__ == "__main__":
    sys.exit(main())
