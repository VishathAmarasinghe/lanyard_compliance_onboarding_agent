"""Fixtures for the scan worker tests; samples are built in `scan_samples` at test time."""

from __future__ import annotations

import pytest
from lanyard_scan.settings import ScanSettings
from scan_samples import FakeClamd


@pytest.fixture
def settings() -> ScanSettings:
    return ScanSettings(max_archive_members=10, max_uncompressed_bytes=40 * 1024 * 1024)


@pytest.fixture
def clamd() -> FakeClamd:
    return FakeClamd()
