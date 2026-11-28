"""Scan worker settings (`SCAN_*`), with safe defaults (architecture section 20, scope P7)."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ScanSettings(BaseSettings):
    """Limits and the ClamAV daemon. Every limit fails closed: over it, the file is refused."""

    model_config = SettingsConfigDict(env_prefix="SCAN_", extra="ignore")

    max_file_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    """Largest file accepted from quarantine (the API already refuses larger ones)."""

    max_archive_members: int = Field(default=50, ge=1, le=10_000)
    """Files in one archive, not counting system entries such as `__MACOSX/`."""

    max_archive_depth: int = Field(default=2, ge=1, le=3)
    """Archive levels: 2 allows a ZIP inside a ZIP; a third level fails as `archive_limit`."""

    max_expansion_ratio: float = Field(default=100.0, gt=1)
    """Uncompressed to compressed size, per member and for the whole archive."""

    max_uncompressed_bytes: int = Field(default=100 * 1024 * 1024, ge=1)
    """Total bytes an archive (or an Office file) may expand to."""

    max_image_pixels: int = Field(default=60_000_000, ge=1)
    """Largest image, in pixels; a decompression bomb fails as `too_large`."""

    jpeg_quality: int = Field(default=90, ge=50, le=100)

    clamav_host: str = "clamav"
    clamav_port: int = Field(default=3310, ge=1, le=65535)
    clamav_timeout_s: float = Field(default=60.0, gt=0)
    signature_max_age_hours: float = Field(default=24.0, ge=0)
    """Signatures up to this age are trusted on their own (ADR-0044)."""

    signature_hard_max_age_hours: float = Field(default=168.0, ge=0)
    """Signatures older than this are never trusted, whatever the updater says (ADR-0044)."""

    updater_status_file: Path | None = None
    """The updater's record of its last successful check (`deploy/clamav/updater.sh`). Between
    the two ages above, signatures are trusted only while this shows a recent check that found
    nothing newer than what clamd has loaded. Unset: only `signature_max_age_hours` applies."""

    updater_max_silence_hours: float = Field(default=6.0, gt=0)
    """How long ago the updater's last successful check may be (it checks every two hours)."""

    outage_hold_hours: float = Field(default=24.0, ge=0)
    """While the scanner is unavailable (down, or signatures not trusted), a file waits this
    long after its upload, re-tried every two minutes without counting failures; then it
    retries and dead-letters as before. 0 turns holding off."""

    signature_check_interval_s: float = Field(default=60.0, ge=0)
    """How long a signature-age reading is reused before asking clamd again."""

    @model_validator(mode="after")
    def _hard_limit_not_below_soft(self) -> ScanSettings:
        if self.signature_hard_max_age_hours < self.signature_max_age_hours:
            raise ValueError("the hard signature age limit is below the soft one")
        return self
