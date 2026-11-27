"""Samples and fakes for the scan worker tests.

Every sample is built at test time (RULES rule 13): the EICAR string is assembled from two
halves, archive bombs are compressed in memory, and documents carry a "SPECIMEN - SYNTHETIC"
mark. None of them is ever written to the repository.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pymupdf
from lanyard_contracts.intake import FileSource
from lanyard_scan.clamav import ClamVersion, ScanResult
from lanyard_scan.errors import ScannerUnavailable
from lanyard_scan.pipeline import Item
from PIL import Image
from py_common.storage import Buckets, ObjectNotFoundError, ObjectStore

WATERMARK = "SPECIMEN - SYNTHETIC"


def eicar() -> bytes:
    """The standard antivirus test string, assembled so the repository never holds it."""
    return (r"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*").encode()


def pdf_bytes(*, password: str | None = None, javascript: bool = False, pages: int = 1) -> bytes:
    document = pymupdf.open()
    for _ in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"{WATERMARK} - Kasun Perera, NIC copy")
    if javascript:
        document.xref_set_key(
            document.pdf_catalog(), "OpenAction", "<</S/JavaScript/JS(app.alert(1))>>"
        )
    if password:
        data = document.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw="owner-" + password
        )
    else:
        data = document.tobytes()
    document.close()
    return bytes(data)


def image_bytes(
    fmt: str, size: tuple[int, int] = (200, 100), *, orientation: int | None = None
) -> bytes:
    image = Image.new("RGB", size, (200, 180, 160))
    for x in range(0, size[0], 10):
        for y in range(size[1]):
            image.putpixel((x, y), (20, 20, 20))
    out = io.BytesIO()
    if orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = orientation
        exif[0x010F] = "SyntheticPhone"  # Make
        image.save(out, format=fmt, exif=exif.tobytes())
    else:
        image.save(out, format=fmt)
    return out.getvalue()


def _set_encrypted_flag(data: bytes) -> bytes:
    """Mark every entry as encrypted (general-purpose flag bit 0), as a password-protected
    archive's headers are; `zipfile` cannot write real encryption."""
    out = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = 0
        while (index := out.find(signature, start)) != -1:
            flags = int.from_bytes(out[index + offset : index + offset + 2], "little") | 0x1
            out[index + offset : index + offset + 2] = flags.to_bytes(2, "little")
            start = index + 4
    return bytes(out)


def zip_bytes(entries: Mapping[str, bytes], *, encrypted: bool = False) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 27, 9, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return _set_encrypted_flag(out.getvalue()) if encrypted else out.getvalue()


def archive_bomb(megabytes: int = 60) -> bytes:
    """Compresses to well under 1 MB and expands to `megabytes` of zeros."""
    return zip_bytes({"bomb.pdf": bytes(megabytes * 1024 * 1024)})


_CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "docm": "application/vnd.ms-word.document.macroEnabled.main+xml",
}


def office_bytes(kind: str = "docx", *, vba: bool = False) -> bytes:
    content_type = _CONTENT_TYPES[kind]
    entries = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{content_type}"/></Types>'
        ).encode(),
        "word/document.xml": (
            f"<w:document><w:body><w:p><w:r><w:t>{WATERMARK}</w:t></w:r></w:p></w:body></w:document>"
        ).encode(),
        "docProps/app.xml": b"<Properties><Pages>2</Pages></Properties>",
    }
    if vba:
        entries["word/vbaProject.bin"] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(512)
    return zip_bytes(entries)


def item(filename: str, data: bytes) -> Item:
    import hashlib

    return Item(
        file_id=uuid.uuid4(),
        filename=filename,
        sha256=hashlib.sha256(data).hexdigest(),
        source=FileSource.ATTACHMENT,
        parent_file_id=None,
    )


class FakeClamd:
    """Flags the EICAR string, like clamd; can be switched off to simulate an outage."""

    def __init__(self, *, built_at: datetime | None = None) -> None:
        self.down = False
        self.scanned = 0
        self.built_at = built_at or datetime.now(UTC) - timedelta(hours=2)

    async def scan(self, data: bytes) -> ScanResult:
        if self.down:
            raise ScannerUnavailable("clamd unreachable: ConnectionRefusedError")
        self.scanned += 1
        if eicar() in data:
            return ScanResult(infected=True, signature="Eicar-Test-Signature")
        return ScanResult(infected=False)

    async def version(self) -> ClamVersion:
        if self.down:
            raise ScannerUnavailable("clamd unreachable: ConnectionRefusedError")
        return ClamVersion("1.5.5", 28194, self.built_at)


class MemoryObjectStore(ObjectStore):
    """The ObjectStore interface over a dict, with no network."""

    def __init__(self) -> None:
        self.buckets = Buckets(quarantine="quarantine", clean="clean")
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    async def put(
        self, bucket, key, data, *, content_type="application/octet-stream", metadata=None
    ):  # type: ignore[no-untyped-def]
        self.objects[(bucket, key)] = (bytes(data), content_type)
        return "etag"

    async def get(self, bucket: str, key: str) -> bytes:
        try:
            return self.objects[(bucket, key)][0]
        except KeyError:
            raise ObjectNotFoundError(f"{bucket}/{key}") from None

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for b, k in self.objects if b == bucket and k.startswith(prefix))

    def keys(self, bucket: str) -> list[str]:
        return sorted(k for b, k in self.objects if b == bucket)
