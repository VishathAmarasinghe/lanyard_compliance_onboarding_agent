"""True type by content against the allow-list (R07-1)."""

from __future__ import annotations

import pytest
from lanyard_scan.filetypes import Kind, detect, name_mismatch
from scan_samples import image_bytes, office_bytes, pdf_bytes, zip_bytes


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (pdf_bytes(), Kind.PDF),
        (image_bytes("JPEG"), Kind.JPEG),
        (image_bytes("PNG"), Kind.PNG),
        (image_bytes("HEIF"), Kind.HEIF),
        (office_bytes("docx"), Kind.DOCX),
        (office_bytes("docm", vba=True), Kind.OFFICE_MACRO),
        (zip_bytes({"a.pdf": pdf_bytes()}), Kind.ZIP),
        (b"name,email\nKasun,kasun@example.test\n", Kind.CSV),
    ],
)
def test_allowed_and_macro_types_are_recognised(data: bytes, kind: Kind) -> None:
    assert detect(data).kind is kind


@pytest.mark.parametrize(
    "data",
    [
        b"Rar!\x1a\x07\x01\x00" + bytes(64),
        b"7z\xbc\xaf\x27\x1c" + bytes(64),
        b"MZ\x90\x00" + bytes(200),
        b"\x7fELF" + bytes(64),
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + bytes(64),
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(512),
        zip_bytes({"Index/Document.iwa": b"pages", "Metadata/Properties.plist": b"x"}),
        "name,city\nJosé,Kandy\n".encode("latin-1"),
        b"",
    ],
)
def test_everything_else_is_unsupported(data: bytes) -> None:
    assert detect(data).kind is Kind.UNSUPPORTED


def test_other_utf8_text_is_text_and_not_accepted_on_its_own() -> None:
    # Markdown has no signature: the pipeline accepts text only as a named Markdown policy.
    for data in (b"plain words with no delimiter", b"# Policy\n\nVersion: 1.0\n"):
        detection = detect(data)
        assert detection.kind is Kind.TEXT
        assert detection.mime == "text/plain"
        assert detection.allowed is False
    assert name_mismatch("policy.md", detect(b"# Policy")) is False
    assert name_mismatch("passport.pdf", detect(b"# Policy")) is True


def test_the_name_is_compared_but_never_trusted() -> None:
    png = detect(image_bytes("PNG"))
    assert name_mismatch("passport.pdf", png) is True
    assert name_mismatch("passport.PNG", png) is False
    assert name_mismatch("passport", png) is False
    exe = detect(b"MZ" + bytes(100))
    assert exe.kind is Kind.UNSUPPORTED
    assert name_mismatch("passport.pdf", exe) is True
