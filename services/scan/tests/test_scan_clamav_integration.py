"""Against the real ClamAV daemon (SPEC-07 acceptance). ClamAV lives on the internal `scan`
network, so these run where clamd is reachable: set SCAN_CLAMAV_HOST and SCAN_CLAMAV_PORT
(inside the scan network, or through a local forward). Skipped when clamd does not answer."""

from __future__ import annotations

import os
import uuid

import pytest
from lanyard_contracts.events import FailedVerdict, FailureReason, PassedVerdict
from lanyard_scan.clamav import ClamdClient
from lanyard_scan.pipeline import Scanner
from lanyard_scan.settings import ScanSettings
from scan_samples import eicar, item, pdf_bytes, zip_bytes

pytestmark = pytest.mark.integration

# Local laptops and CI caches may hold signatures a few days old; the age limits have their own
# tests (test_scan_freshness.py). Both limits are raised: the hard one may not be below the soft
# one (ADR-0044), which made these tests fail once clamd was reachable (SPEC-24 CI).
AGE_HOURS = 24 * 30

HOST = os.environ.get("SCAN_CLAMAV_HOST", "127.0.0.1")
PORT = int(os.environ.get("SCAN_CLAMAV_PORT", "3310"))


@pytest.fixture
async def clamd() -> ClamdClient:
    client = ClamdClient(HOST, PORT, timeout_s=30)
    try:
        await client.ping()
    except Exception:
        pytest.skip(f"clamd is not reachable at {HOST}:{PORT}")
    return client


async def test_real_clamav_finds_eicar_alone_and_inside_a_zip(clamd: ClamdClient) -> None:
    # Local laptops may hold signatures a few days old; the age check has its own tests.
    scanner = Scanner(
        ScanSettings(signature_max_age_hours=AGE_HOURS, signature_hard_max_age_hours=AGE_HOURS),
        clamd,
    )
    for name, data in (("nic.pdf", eicar()), ("docs.zip", zip_bytes({"nic.pdf": eicar()}))):
        (output,) = await scanner.scan(
            item(name, data), data, tenant_id="t", upload_id=uuid.uuid4()
        )
        assert isinstance(output.verdict, FailedVerdict)
        assert output.verdict.reason is FailureReason.INFECTED
        assert output.clean is None


async def test_real_clamav_passes_a_clean_pdf(clamd: ClamdClient) -> None:
    scanner = Scanner(
        ScanSettings(signature_max_age_hours=AGE_HOURS, signature_hard_max_age_hours=AGE_HOURS),
        clamd,
    )
    data = pdf_bytes()
    (output,) = await scanner.scan(
        item("degree.pdf", data), data, tenant_id="t", upload_id=uuid.uuid4()
    )
    assert isinstance(output.verdict, PassedVerdict)


async def test_real_signature_age_is_reported(clamd: ClamdClient) -> None:
    age = await Scanner(
        ScanSettings(signature_max_age_hours=AGE_HOURS, signature_hard_max_age_hours=AGE_HOURS),
        clamd,
    ).ensure_fresh_signatures()
    assert age >= 0
