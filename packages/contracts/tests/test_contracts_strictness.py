"""Stricter only: a higher layer's requirement may not loosen the lower item with its ID
(architecture section 2, SPEC-36). The cases are shared with the API's `checkNotWeaker`, so the
Python and TypeScript checks give the same answer on every case."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from lanyard_contracts.settings import Requirement, weakened_fields

CASES = json.loads(
    (Path(__file__).parent / "rule_strictness_cases.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_weakened_fields_match_the_shared_cases(case: dict[str, Any]) -> None:
    lower = Requirement.model_validate(case["lower"])
    higher = Requirement.model_validate(case["higher"])
    found = [w.field for w in weakened_fields(lower, higher)]
    assert sorted(found) == sorted(case["weakened"])
    assert all(w.message for w in weakened_fields(lower, higher))


def test_cases_cover_every_field_both_ways() -> None:
    fields = {f for case in CASES for f in case["weakened"]}
    assert fields == {
        "conditions.max_age_days",
        "conditions.pending_allowed_until_day",
        "conditions.accepted_types",
        "contract_types",
        "required_checks",
        "coordinator_verification",
    }
    assert any(not case["weakened"] for case in CASES)
