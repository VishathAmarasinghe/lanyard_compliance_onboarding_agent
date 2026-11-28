"""When ClamAV's signatures are trusted (ADR-0044): fresh ones always; older ones only while the
updater confirms nothing newer exists and clamd has loaded it; past the hard limit, never."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from lanyard_contracts.events import PassedVerdict
from lanyard_scan.errors import ScannerUnavailable
from lanyard_scan.freshness import UpdaterStatus, judge, read_status
from lanyard_scan.pipeline import Scanner
from lanyard_scan.settings import ScanSettings
from scan_samples import FakeClamd, item, pdf_bytes

NOW = datetime(2026, 11, 28, 8, 0, tzinfo=UTC)
HOUR = 3600.0
LOADED = 28194


def _settings(**overrides: object) -> ScanSettings:
    values: dict[str, object] = {
        "signature_max_age_hours": 24,
        "signature_hard_max_age_hours": 168,
        "updater_status_file": Path("/status.json"),
        "updater_max_silence_hours": 6,
    }
    values.update(overrides)
    return ScanSettings.model_validate(values)


def _status(hours_ago: float, version: int | None = LOADED) -> UpdaterStatus:
    return UpdaterStatus(checked_at=NOW - timedelta(hours=hours_ago), daily_version=version)


def _judge(age_h: float, status: UpdaterStatus | None, **overrides: object) -> str | None:
    return judge(
        _settings(**overrides),
        age_s=age_h * HOUR,
        loaded_version=LOADED,
        status=status,
        now=NOW,
    ).refusal


def test_fresh_signatures_are_trusted_without_the_updater() -> None:
    assert _judge(23, None) is None


def test_older_signatures_are_trusted_while_the_updater_confirms_they_are_the_newest() -> None:
    assert _judge(73.5, _status(1)) is None  # the 2026-11-28 case: ClamAV had published nothing


def test_older_signatures_with_no_updater_record_fail_closed() -> None:
    refusal = _judge(30, None)
    assert refusal is not None and "no successful check" in refusal


def test_older_signatures_with_a_silent_updater_fail_closed() -> None:
    refusal = _judge(30, _status(7))
    assert refusal is not None and "7.0 hours ago" in refusal


def test_older_signatures_fail_closed_until_clamd_loads_the_newer_ones() -> None:
    refusal = _judge(30, _status(1, version=LOADED + 1))
    assert refusal is not None and "not loaded" in refusal
    assert _judge(30, _status(1, version=None)) is None  # the updater could not read a version


def test_signatures_past_the_hard_limit_are_never_trusted() -> None:
    refusal = _judge(169, _status(0.1))
    assert refusal is not None and "never trusted" in refusal


def test_without_an_updater_file_only_the_soft_limit_applies() -> None:
    refusal = _judge(30, _status(0.1), updater_status_file=None)
    assert refusal is not None and "limit 24" in refusal


def test_the_hard_limit_cannot_be_below_the_soft_one() -> None:
    with pytest.raises(ValueError, match="hard signature age"):
        _settings(signature_max_age_hours=72, signature_hard_max_age_hours=48)


@pytest.mark.parametrize(
    "content",
    ["", "not json", "{}", '{"checked_at": "yesterday"}', '{"checked_at": "2026-11-28T08:00:00"}'],
)
def test_an_unusable_status_file_is_no_check_at_all(tmp_path: Path, content: str) -> None:
    path = tmp_path / "status.json"
    path.write_text(content, encoding="utf-8")
    assert read_status(path) is None


def test_the_status_file_is_read(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    path.write_text('{"checked_at": "2026-11-28T08:24:12Z", "daily_version": 28194}\n', "utf-8")
    status = read_status(path)
    assert status == UpdaterStatus(datetime(2026, 11, 28, 8, 24, 12, tzinfo=UTC), 28194)
    assert read_status(tmp_path / "missing.json") is None


async def test_the_scanner_reads_the_updater_file(tmp_path: Path) -> None:
    path = tmp_path / "status.json"
    clamd = FakeClamd(built_at=datetime.now(UTC) - timedelta(hours=73.5))
    settings = ScanSettings(updater_status_file=path, signature_check_interval_s=0)
    data = pdf_bytes()

    async def scan() -> list[object]:
        return list(
            await Scanner(settings, clamd).scan(
                item("degree.pdf", data), data, tenant_id="talentbridge", upload_id=uuid.uuid4()
            )
        )

    with pytest.raises(ScannerUnavailable, match="no successful check"):
        await scan()
    checked = datetime.now(UTC) - timedelta(minutes=30)
    path.write_text(json.dumps({"checked_at": checked.isoformat(), "daily_version": 28194}))
    (output,) = await scan()
    assert isinstance(output.verdict, PassedVerdict)  # type: ignore[attr-defined]
