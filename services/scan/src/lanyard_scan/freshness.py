"""Whether ClamAV's signatures are fresh enough to trust (ADR-0044, R07-3).

Age alone cannot tell "our updater is broken" from "ClamAV has published nothing newer": both
leave old signatures. So there are two limits:

- up to `SCAN_SIGNATURE_MAX_AGE_HOURS` (24 by default) the signatures are trusted on their own;
- up to `SCAN_SIGNATURE_HARD_MAX_AGE_HOURS` (168) they are trusted only while the updater has
  checked with ClamAV in the last `SCAN_UPDATER_MAX_SILENCE_HOURS` (6), found nothing newer,
  and clamd has loaded what it found;
- past the hard limit they are never trusted.

The updater (`deploy/clamav/updater.sh`, its own container, the only one with internet access)
writes its last successful check to a small JSON file on a volume the scan worker mounts
read-only: `{"checked_at": "<UTC ISO time>", "daily_version": <int or null>}`. A missing,
unreadable or malformed file counts as no check at all (fail closed).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from lanyard_scan.settings import ScanSettings


@dataclass(frozen=True)
class UpdaterStatus:
    checked_at: datetime
    daily_version: int | None


def read_status(path: Path) -> UpdaterStatus | None:
    """The updater's last successful check, or None when there is no usable record."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        checked = datetime.fromisoformat(str(raw["checked_at"]).replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if checked.tzinfo is None:
        return None
    version = raw.get("daily_version")
    return UpdaterStatus(
        checked_at=checked.astimezone(UTC),
        daily_version=version if isinstance(version, int) and version > 0 else None,
    )


@dataclass(frozen=True)
class Freshness:
    """One reading: the signature age, the updater's silence, and why scanning must stop (if)."""

    age_s: float
    silence_s: float | None
    refusal: str | None

    @property
    def trusted(self) -> bool:
        return self.refusal is None


def judge(
    settings: ScanSettings,
    *,
    age_s: float,
    loaded_version: int,
    status: UpdaterStatus | None,
    now: datetime,
) -> Freshness:
    """Apply the two limits to one reading (pure, so every branch is tested)."""
    hours = age_s / 3600
    silence_s = max((now - status.checked_at).total_seconds(), 0.0) if status else None
    soft, hard = settings.signature_max_age_hours, settings.signature_hard_max_age_hours

    def refuse(reason: str) -> Freshness:
        return Freshness(age_s, silence_s, reason)

    if age_s <= soft * 3600:
        return Freshness(age_s, silence_s, None)
    if age_s > hard * 3600:
        return refuse(
            f"ClamAV signatures are {hours:.1f} hours old (hard limit {hard:g}, never trusted)"
        )
    prefix = f"ClamAV signatures are {hours:.1f} hours old (limit {soft:g})"
    if settings.updater_status_file is None:
        return refuse(prefix)
    if status is None or silence_s is None:
        return refuse(f"{prefix} and the updater has no successful check on record")
    if silence_s > settings.updater_max_silence_hours * 3600:
        return refuse(
            f"{prefix} and the updater's last successful check was {silence_s / 3600:.1f} hours "
            f"ago (limit {settings.updater_max_silence_hours:g})"
        )
    if status.daily_version is not None and loaded_version < status.daily_version:
        return refuse(
            f"{prefix} and clamd has not loaded the newest signatures yet (loaded "
            f"{loaded_version}, available {status.daily_version})"
        )
    return Freshness(age_s, silence_s, None)


__all__ = ["Freshness", "UpdaterStatus", "judge", "read_status"]
