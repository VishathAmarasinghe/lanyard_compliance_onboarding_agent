"""Scan worker settings (`SCAN_*`), with safe defaults (architecture section 20, scope P7)."""

from __future__ import annotations

from pydantic import Field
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
    """ClamAV signatures older than this count as a scanner outage: retry, then dead-letter."""

    signature_check_interval_s: float = Field(default=60.0, ge=0)
    """How long a signature-age reading is reused before asking clamd again."""
