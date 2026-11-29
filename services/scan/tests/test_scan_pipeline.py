"""Every check, in order, with fail-closed scanner errors (SPEC-07 acceptance)."""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from lanyard_contracts.events import FailedVerdict, FailureReason, PassedVerdict
from lanyard_contracts.intake import FileSource, UploadPurpose
from lanyard_scan.errors import ScannerUnavailable
from lanyard_scan.pipeline import Scanner, ScanOutput, member_id
from lanyard_scan.settings import ScanSettings
from PIL import Image
from scan_samples import (
    FakeClamd,
    archive_bomb,
    eicar,
    image_bytes,
    item,
    office_bytes,
    pdf_bytes,
    zip_bytes,
)

UPLOAD = uuid.uuid4()


async def scan(
    settings: ScanSettings,
    clamd: FakeClamd,
    name: str,
    data: bytes,
    *,
    purpose: UploadPurpose = UploadPurpose.CASE,
) -> list[ScanOutput]:
    return await Scanner(settings, clamd).scan(
        item(name, data), data, tenant_id="talentbridge", upload_id=UPLOAD, purpose=purpose
    )


def failed(outputs: list[ScanOutput]) -> FailedVerdict:
    (output,) = outputs
    assert isinstance(output.verdict, FailedVerdict)
    assert output.clean is None, "a refused file must never get a clean copy"
    return output.verdict


def passed(outputs: list[ScanOutput]) -> PassedVerdict:
    (output,) = outputs
    assert isinstance(output.verdict, PassedVerdict)
    assert output.clean is not None
    return output.verdict


async def test_eicar_fails_as_infected(settings: ScanSettings, clamd: FakeClamd) -> None:
    assert failed(await scan(settings, clamd, "nic.pdf", eicar())).reason is FailureReason.INFECTED


async def test_eicar_inside_a_zip_fails_as_infected(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = failed(await scan(settings, clamd, "docs.zip", zip_bytes({"nic.pdf": eicar()})))
    assert verdict.reason is FailureReason.INFECTED


async def test_a_password_protected_pdf_fails_as_encrypted(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    locked = pdf_bytes(password="specimen-pw")  # noqa: S106 - the test file's own lock
    verdict = failed(await scan(settings, clamd, "payslip.pdf", locked))
    assert verdict.reason is FailureReason.ENCRYPTED


async def test_pdf_javascript_fails_as_active_content(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = failed(await scan(settings, clamd, "form.pdf", pdf_bytes(javascript=True)))
    assert verdict.reason is FailureReason.ACTIVE_CONTENT


async def test_a_clean_pdf_passes_with_its_page_count(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = passed(await scan(settings, clamd, "degree.pdf", pdf_bytes(pages=3)))
    assert verdict.true_type == "application/pdf"
    assert verdict.page_count == 3
    assert verdict.clean_key.startswith(f"talentbridge/{UPLOAD}/")


async def test_a_generated_archive_bomb_fails(settings: ScanSettings, clamd: FakeClamd) -> None:
    verdict = failed(await scan(settings, clamd, "bomb.zip", archive_bomb()))
    assert verdict.reason is FailureReason.ARCHIVE_LIMIT
    assert clamd.scanned == 0, "a bomb must stop before it reaches ClamAV"


async def test_an_encrypted_archive_fails_as_encrypted(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    data = zip_bytes({"a.pdf": pdf_bytes()}, encrypted=True)
    assert failed(await scan(settings, clamd, "locked.zip", data)).reason is FailureReason.ENCRYPTED


async def test_a_zip_yields_one_scanned_verdict_per_document(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    data = zip_bytes(
        {
            "docs/degree.pdf": pdf_bytes(),
            "docs/photo.jpg": image_bytes("JPEG"),
            "__MACOSX/docs/._degree.pdf": b"\x00\x05\x16\x07",
            "docs/.DS_Store": b"\x00\x00\x00\x01Bud1",
        }
    )
    upload_item = item("docs.zip", data)
    outputs = await Scanner(settings, clamd).scan(
        upload_item, data, tenant_id="talentbridge", upload_id=UPLOAD
    )
    verdicts = [output.verdict for output in outputs]
    assert [v.filename for v in verdicts] == ["docs/degree.pdf", "docs/photo.jpg"]
    assert all(isinstance(v, PassedVerdict) for v in verdicts)
    assert all(
        v.source is FileSource.ARCHIVE_MEMBER and v.parent_file_id == upload_item.file_id
        for v in verdicts
    )
    assert verdicts[0].file_id == member_id(upload_item.file_id, "docs/degree.pdf")
    assert clamd.scanned == 3, "the container and each member go through ClamAV"


async def test_nesting_allows_two_levels_and_refuses_a_third(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    two = zip_bytes({"outer.pdf": pdf_bytes(), "inner.zip": zip_bytes({"inner.pdf": pdf_bytes()})})
    outputs = await scan(settings, clamd, "two.zip", two)
    assert sorted(o.verdict.filename for o in outputs) == ["inner.pdf", "outer.pdf"]

    three = zip_bytes(
        {"level2.zip": zip_bytes({"level3.zip": zip_bytes({"deep.pdf": pdf_bytes()})})}
    )
    verdict = failed(await scan(settings, clamd, "three.zip", three))
    assert verdict.reason is FailureReason.ARCHIVE_LIMIT


async def test_too_many_archive_members_fail(settings: ScanSettings, clamd: FakeClamd) -> None:
    data = zip_bytes({f"f{i}.csv": f"a,b\n{i},{i}\n".encode() for i in range(11)})
    assert (
        failed(await scan(settings, clamd, "many.zip", data)).reason is FailureReason.ARCHIVE_LIMIT
    )


async def test_macros_fail_as_macro(settings: ScanSettings, clamd: FakeClamd) -> None:
    by_type = failed(await scan(settings, clamd, "offer.docm", office_bytes("docm", vba=True)))
    hidden = failed(await scan(settings, clamd, "offer.docx", office_bytes("docx", vba=True)))
    assert by_type.reason is FailureReason.MACRO
    assert hidden.reason is FailureReason.MACRO


async def test_a_plain_docx_passes(settings: ScanSettings, clamd: FakeClamd) -> None:
    verdict = passed(await scan(settings, clamd, "contract.docx", office_bytes("docx")))
    assert verdict.page_count == 2


async def test_a_png_named_pdf_passes_as_png_with_a_mismatch(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = passed(await scan(settings, clamd, "passport.pdf", image_bytes("PNG")))
    assert verdict.true_type == "image/png"
    assert verdict.name_mismatch is True


async def test_an_executable_named_pdf_fails_as_unsupported(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = failed(await scan(settings, clamd, "passport.pdf", b"MZ\x90\x00" + bytes(1024)))
    assert verdict.reason is FailureReason.UNSUPPORTED
    assert verdict.name_mismatch is True


# ------------------------------------------------------------- what each upload purpose accepts

POLICY = UploadPurpose.POLICY
MARKDOWN = b"# Lumio onboarding policy\n\nVersion: 1.0  \nEffective date: 2026-01-01\n"


async def test_a_markdown_policy_passes_as_markdown(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    outputs = await scan(settings, clamd, "onboarding-policy.md", MARKDOWN, purpose=POLICY)
    verdict = passed(outputs)
    assert verdict.true_type == "text/markdown"
    assert verdict.name_mismatch is False
    assert verdict.clean_key.endswith(".md")
    assert outputs[0].clean is not None and outputs[0].clean.data == MARKDOWN
    assert clamd.scanned, "text is virus-scanned like any file"


async def test_a_markdown_policy_whose_first_line_has_a_comma_still_passes(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    data = b"Name,Version\nLumio policy,1.0\n"  # sniffs as CSV; the policy name says Markdown
    verdict = passed(await scan(settings, clamd, "policy.markdown", data, purpose=POLICY))
    assert verdict.true_type == "text/markdown"


async def test_a_policy_must_be_pdf_docx_or_markdown(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    for name, data in (
        ("notes.txt", b"plain words"),  # text without a Markdown name
        ("rules.csv", b"a,b\n1,2\n"),
        ("scan.png", image_bytes("PNG")),
    ):
        verdict = failed(await scan(settings, clamd, name, data, purpose=POLICY))
        assert verdict.reason is FailureReason.UNSUPPORTED
        assert "PDF, DOCX or Markdown" in (verdict.detail or "")
    assert passed(await scan(settings, clamd, "policy.pdf", pdf_bytes(), purpose=POLICY))


async def test_infected_markdown_is_still_infected(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = failed(await scan(settings, clamd, "policy.md", eicar(), purpose=POLICY))
    assert verdict.reason is FailureReason.INFECTED


async def test_markdown_on_a_case_upload_is_refused(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    verdict = failed(await scan(settings, clamd, "notes.md", MARKDOWN))
    assert verdict.reason is FailureReason.UNSUPPORTED
    assert verdict.detail == "plain text file"
    assert verdict.name_mismatch is False


async def test_heic_becomes_jpeg_with_no_metadata(settings: ScanSettings, clamd: FakeClamd) -> None:
    (output,) = await scan(settings, clamd, "IMG_2041.HEIC", image_bytes("HEIF", orientation=1))
    assert isinstance(output.verdict, PassedVerdict) and output.clean is not None
    assert output.verdict.true_type == "image/jpeg"
    assert output.clean.key.endswith(".jpg")
    with Image.open(io.BytesIO(output.clean.data)) as image:
        assert image.format == "JPEG"
        assert len(image.getexif()) == 0
        assert "icc_profile" not in image.info


async def test_a_rotated_jpeg_comes_out_upright_with_no_exif(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    (output,) = await scan(
        settings, clamd, "nic.jpg", image_bytes("JPEG", (200, 100), orientation=6)
    )
    assert isinstance(output.verdict, PassedVerdict) and output.clean is not None
    with Image.open(io.BytesIO(output.clean.data)) as image:
        assert image.size == (100, 200)
        assert len(image.getexif()) == 0
    quality = output.verdict.image_quality
    assert quality is not None
    assert (quality.width_px, quality.height_px) == (100, 200)
    assert quality.blur_score > 0 and 0 <= quality.mean_brightness <= 255


async def test_a_truncated_image_fails_as_corrupt(settings: ScanSettings, clamd: FakeClamd) -> None:
    data = image_bytes("JPEG", (400, 400))
    assert (
        failed(await scan(settings, clamd, "half.jpg", data[: len(data) // 3])).reason
        is FailureReason.CORRUPT
    )


async def test_a_file_over_the_size_limit_fails_as_too_large(clamd: FakeClamd) -> None:
    small = ScanSettings(max_file_bytes=100)
    assert (
        failed(await scan(small, clamd, "big.pdf", pdf_bytes())).reason is FailureReason.TOO_LARGE
    )


async def test_a_clamav_outage_raises_and_never_passes(
    settings: ScanSettings, clamd: FakeClamd
) -> None:
    clamd.down = True
    with pytest.raises(ScannerUnavailable):
        await scan(settings, clamd, "degree.pdf", pdf_bytes())


async def test_stale_signatures_fail_closed() -> None:
    clamd = FakeClamd(built_at=datetime.now(UTC) - timedelta(minutes=5))
    with pytest.raises(ScannerUnavailable, match="hours old"):
        await scan(ScanSettings(signature_max_age_hours=0), clamd, "degree.pdf", pdf_bytes())
    fresh = await scan(ScanSettings(signature_max_age_hours=1), clamd, "degree.pdf", pdf_bytes())
    assert isinstance(fresh[0].verdict, PassedVerdict)
