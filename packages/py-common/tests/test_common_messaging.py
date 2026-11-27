"""Messaging rules that need no broker: topology names, retry limits, failure classes."""

from __future__ import annotations

import importlib.util
from types import ModuleType

import pytest
from lanyard_contracts.events import EventType
from platform_testkit import REPO_ROOT
from py_common.db import MissingTenantError
from py_common.messaging.consumer import attempt_of
from py_common.messaging.errors import PermanentError, StaleMessage, is_permanent
from py_common.messaging.topology import (
    ATTEMPT_HEADER,
    EXCHANGE,
    RETRY_LIMIT,
    dead_letter_queue,
    retry_queue,
)
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError


def _definitions_module() -> ModuleType:
    path = REPO_ROOT / "deploy" / "rabbitmq" / "generate_definitions.py"
    spec = importlib.util.spec_from_file_location("generate_definitions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_constants_match_the_broker_definitions() -> None:
    definitions = _definitions_module()
    assert definitions.EXCHANGE == EXCHANGE
    assert len(definitions.RETRY_DELAYS_MS) == RETRY_LIMIT
    queues = {queue["name"] for queue in definitions.build()["queues"]}
    for queue in definitions.WORK_QUEUES:
        assert dead_letter_queue(queue) in queues
        for attempt in range(1, RETRY_LIMIT + 1):
            assert retry_queue(queue, attempt) in queues


def test_every_consumed_event_has_a_queue() -> None:
    work_queues = set(_definitions_module().WORK_QUEUES)
    # scan.passed and scan.failed are informational; nobody consumes them (they go to unrouted).
    consumed = {e.value for e in EventType} - {"scan.passed", "scan.failed"}
    assert consumed <= work_queues


def test_queue_names() -> None:
    assert retry_queue("case.files_ready", 1) == "case.files_ready.retry.1"
    assert dead_letter_queue("action.requested") == "action.requested.dlq"
    with pytest.raises(ValueError, match="1 to 3"):
        retry_queue("case.files_ready", RETRY_LIMIT + 1)


def test_attempts_are_read_from_headers() -> None:
    assert attempt_of(None) == 0
    assert attempt_of({}) == 0
    assert attempt_of({ATTEMPT_HEADER: 2}) == 2
    assert attempt_of({ATTEMPT_HEADER: "2"}) == 0
    assert attempt_of({ATTEMPT_HEADER: -1}) == 0


class _Model(BaseModel):
    number: int


def _validation_error() -> ValidationError:
    try:
        _Model.model_validate({"number": "not a number"})
    except ValidationError as error:
        return error
    raise AssertionError("expected a validation error")


@pytest.mark.parametrize(
    ("error", "permanent"),
    [
        (PermanentError("bad data"), True),
        (_validation_error(), True),
        (IntegrityError("INSERT", {}, Exception("duplicate key")), True),
        (MissingTenantError("no tenant"), True),
        (OperationalError("SELECT", {}, Exception("connection refused")), False),
        (TimeoutError("model timed out"), False),
        (RuntimeError("flaky"), False),
        (StaleMessage("old version"), False),
    ],
)
def test_permanent_failures_skip_the_retry_chain(error: BaseException, permanent: bool) -> None:
    assert is_permanent(error) is permanent
