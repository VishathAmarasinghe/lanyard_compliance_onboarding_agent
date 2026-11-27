"""Outbox relay rules that need no database or broker."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lanyard_contracts.events import FilesReady, build_envelope
from py_common.db import Database
from py_common.outbox import relay as relay_module
from py_common.outbox.relay import OutboxRelay, backoff_seconds


class _Publisher:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[dict[str, Any]] = []

    async def publish_raw(
        self, body: bytes, *, routing_key: str, message_id: str, event_type: str
    ) -> None:
        if self.fail:
            raise ConnectionError("broker unavailable")
        self.sent.append({"routing_key": routing_key, "message_id": message_id, "type": event_type})


def _row(envelope: dict[str, Any], routing_key: str = "case.normal") -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), envelope=envelope, routing_key=routing_key, attempts=0)


def _envelope() -> dict[str, Any]:
    envelope = build_envelope(
        FilesReady(upload_id=uuid.uuid4()), tenant_id="talentbridge", idempotency_key="k-1"
    )
    return envelope.model_dump(mode="json")


def _relay(publisher: _Publisher) -> OutboxRelay:
    db = Database("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none")
    return OutboxRelay(db, publisher, ["talentbridge"])


def test_backoff_grows_and_is_capped() -> None:
    assert [backoff_seconds(n) for n in (0, 1, 2, 3, 8, 9, 20)] == [2, 2, 4, 8, 256, 300, 300]


def test_the_relay_needs_a_tenant() -> None:
    db = Database("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none")
    with pytest.raises(ValueError, match="at least one tenant"):
        OutboxRelay(db, _Publisher(), [])


def test_a_valid_row_is_published_on_its_lane() -> None:
    publisher = _Publisher()
    envelope = _envelope()
    assert asyncio.run(_relay(publisher)._publish(_row(envelope))) is None
    assert publisher.sent == [
        {
            "routing_key": "case.normal",
            "message_id": envelope["message_id"],
            "type": "case.files_ready",
        }
    ]


def test_an_invalid_envelope_is_poison_and_never_published() -> None:
    publisher = _Publisher()
    broken = {**_envelope(), "type": "case.unknown"}
    outcome = asyncio.run(_relay(publisher)._publish(_row(broken)))
    assert outcome is not None and outcome[0] == "poison"
    assert publisher.sent == []


def test_a_broker_failure_is_retried_later() -> None:
    outcome = asyncio.run(_relay(_Publisher(fail=True))._publish(_row(_envelope())))
    assert outcome == ("retry", "ConnectionError: broker unavailable")


def test_the_heartbeat_reports_a_live_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setattr(relay_module, "HEARTBEAT_FILE", heartbeat)
    assert not relay_module.heartbeat_is_fresh()
    heartbeat.touch()
    assert relay_module.heartbeat_is_fresh()
    old = time.time() - 120
    os.utime(heartbeat, (old, old))
    assert not relay_module.heartbeat_is_fresh()
