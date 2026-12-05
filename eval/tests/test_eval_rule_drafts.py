"""The rule drafting evaluation's scoring (SPEC-36): matching, fields, roles and the gate."""

from __future__ import annotations

from typing import Any

from lanyard_eval.rule_drafts import DraftItem, DraftOutcome, load_items, score


def req(rid: str, kind: str, **conditions: Any) -> dict[str, Any]:
    contract = conditions.pop("contract_types", [])
    return {
        "requirement_id": rid,
        "document_type": kind,
        "contract_types": contract,
        "conditions": conditions,
    }


def items() -> dict[str, DraftItem]:
    return {i.id: i for i in load_items().items}


def test_the_dataset_loads_with_demo_expectations_from_the_configs() -> None:
    found = items()
    assert {i.role for i in found.values()} == {"regression", "accuracy"}
    assert found["lumio"].expectations() == []
    orbit = {e.document_type: e for e in found["orbit"].expectations()}
    assert orbit["police_clearance"].max_age_days == 183
    assert orbit["signed_nda"].pending_allowed_until_day == 14
    assert len(found["harbour-heldout"].expectations()) == 4


def test_a_perfect_held_out_draft_passes_the_gate() -> None:
    heldout = items()["harbour-heldout"]
    drafted = [
        req("harbour.police_clearance", "police_clearance", max_age_days=90),
        req("agency.photo_id", "passport", accepted_types=["passport"]),
        req("harbour.background_consent", "background_check_consent"),
        req(
            "harbour.nda", "signed_nda", contract_types=["contractor"], pending_allowed_until_day=14
        ),
    ]
    outcome = DraftOutcome(
        item=heldout.id,
        client="harbour",
        role="accuracy",
        status="ready",
        drafted=drafted,
        conflicts=2,
    )
    scores = score([heldout], [outcome], {"recall": 0.9, "precision": 0.8})
    accuracy = scores.roles["accuracy"]
    assert (accuracy.recall, accuracy.precision, accuracy.field_accuracy) == (1.0, 1.0, 1.0)
    assert scores.passed
    assert scores.misses == []


def test_misses_extras_and_wrong_fields_are_listed_and_fail_the_gate() -> None:
    heldout = items()["harbour-heldout"]
    drafted = [
        req("harbour.police_clearance", "police_clearance", max_age_days=9),
        req("harbour.passport", "passport"),  # a new ID instead of tightening agency.photo_id
        req("harbour.medical", "degree_certificate"),
    ]
    outcome = DraftOutcome(
        item=heldout.id, client="harbour", role="accuracy", status="ready", drafted=drafted
    )
    scores = score([heldout], [outcome], {"recall": 0.9, "precision": 0.8})
    accuracy = scores.roles["accuracy"]
    assert accuracy.matched == 1
    assert accuracy.recall == 0.25
    assert not scores.passed
    text = "\n".join(scores.misses)
    assert "max_age_days 9 ≠ 90" in text
    assert "missed agency.photo_id" in text
    assert "extra harbour.medical" in text
    assert "0 conflict(s), expected at least 2" in text


def test_regression_items_never_decide_the_gate() -> None:
    orbit = items()["orbit"]
    outcome = DraftOutcome(
        item="orbit", client="orbit", role="regression", status="failed", error="model down"
    )
    scores = score([orbit], [outcome], {"recall": 0.9, "precision": 0.8})
    assert scores.passed
    assert scores.roles["regression"].recall == 0.0
    assert "no draft (model down)" in scores.misses[0]
