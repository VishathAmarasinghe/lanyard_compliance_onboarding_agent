"""Example fixtures validate against every model (SPEC-01 acceptance, R01-1 to R01-3).

`fixtures/<Model>/<name>.json` must validate as `<Model>`. Together the fixtures must
instantiate every exported model at least once, directly or nested, so a new model without an
example fails here. `fixtures/invalid/*.json` hold data that must be refused, with the message.
The same files are parsed by the generated Zod schemas in packages/ts-common.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from lanyard_contracts.case import CaseRecord, CaseState, Priority, Route
from lanyard_contracts.codegen.registry import exported_models
from lanyard_contracts.events import FailureReason, FilesReadyEnvelope
from lanyard_contracts.settings import describe_errors, load_client_settings
from pydantic import BaseModel, RootModel, ValidationError

FIXTURES = Path(__file__).parent / "fixtures"
MODELS: dict[str, type[BaseModel]] = {model.__name__: model for model in exported_models()}
VALID = sorted(p for p in FIXTURES.glob("*/*.json") if p.parent.name != "invalid")
INVALID = sorted((FIXTURES / "invalid").glob("*.json"))


def _load(path: Path) -> BaseModel:
    model = MODELS[path.parent.name]
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def _collect(value: Any, seen: set[type[BaseModel]]) -> None:
    if isinstance(value, BaseModel):
        seen.add(type(value))
        if isinstance(value, RootModel):
            _collect(value.root, seen)
            return
        for name in type(value).model_fields:
            _collect(getattr(value, name), seen)
    elif isinstance(value, list | tuple):
        for item in value:
            _collect(item, seen)
    elif isinstance(value, dict):
        for item in value.values():
            _collect(item, seen)


def test_fixture_folders_name_exported_models() -> None:
    unknown = sorted({p.parent.name for p in VALID} - set(MODELS))
    assert not unknown, f"fixture folders that are not exported models: {unknown}"


@pytest.mark.parametrize("path", VALID, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_fixture_validates_and_round_trips(path: Path) -> None:
    instance = _load(path)
    again = type(instance).model_validate_json(instance.model_dump_json())
    assert again == instance


def test_fixtures_cover_every_exported_model() -> None:
    seen: set[type[BaseModel]] = set()
    for path in VALID:
        _collect(_load(path), seen)
    expected = {model for model in MODELS.values() if not issubclass(model, RootModel)}
    missing = sorted(model.__name__ for model in expected - seen)
    assert not missing, f"models with no example in tests/fixtures: {missing}"


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_fixture_fails_with_a_readable_message(path: Path) -> None:
    spec = json.loads(path.read_text(encoding="utf-8"))
    with pytest.raises(ValidationError) as caught:
        MODELS[spec["model"]].model_validate(spec["data"])
    assert spec["error"] in describe_errors(caught.value)


def test_prd_example_case_record_validates() -> None:
    record = _load(FIXTURES / "CaseRecord" / "priya-TB-2026-0142.json")
    assert isinstance(record, CaseRecord)
    assert record.case_id == "TB-2026-0142"
    assert record.client == "northbank"
    assert record.route is Route.NEEDS_REVIEW
    assert record.state is CaseState.NEEDS_REVIEW
    assert record.priority is Priority.URGENT
    assert record.candidate.full_name is not None
    assert record.candidate.full_name.value == "Priya Suresh Nair"
    assert [check.result.value for check in record.checks] == ["pass", "fail", "missing"]
    assert record.next_actions[0].needs_approval is True


def test_files_ready_fixtures_cover_zero_files_and_every_failure_reason() -> None:
    empty = _load(FIXTURES / "FilesReadyEnvelope" / "no-attachment.json")
    assert isinstance(empty, FilesReadyEnvelope)
    assert empty.payload.verdicts == []
    failures = _load(FIXTURES / "FilesReadyEnvelope" / "every-failure-reason.json")
    assert isinstance(failures, FilesReadyEnvelope)
    reasons = {v.reason for v in failures.payload.verdicts if v.status == "failed"}
    assert reasons == set(FailureReason)


@pytest.mark.parametrize("client", ["lumio", "orbit", "northbank"])
def test_each_demo_client_has_valid_settings(client: str) -> None:
    path = FIXTURES / "ClientSettings" / f"{client}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    settings = load_client_settings(data, source=str(path))
    assert settings.client_id == client
