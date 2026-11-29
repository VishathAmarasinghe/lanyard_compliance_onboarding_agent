"""True file type from content, against an exact allow-list (SPEC-07 R07-1, PRD A1, A3).

Allowed: PDF, JPEG, PNG, HEIC/HEIF, DOCX, XLSX, CSV (UTF-8 text), and ZIP as a container only.
Other UTF-8 text is detected as `text`; the pipeline accepts it only as a Markdown policy (a
policy upload named `.md` or `.markdown`) and refuses it on a case. Everything else is
`unsupported` (Apple Pages, RAR, 7z, video, executables, legacy Office, OpenDocument...).
Macro-enabled Office types are recognised here and refused later as `macro`.
The file name never decides the type; when it claims another type, the verdict says so.

Detection reads magic bytes and, for ZIP-based formats, only the archive's directory and
`[Content_Types].xml`; nothing in a file is executed. The checks are written against this
allow-list on purpose: a broad type database would only add names for things we refuse anyway.
"""

from __future__ import annotations

import csv
import enum
import io
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath


class Kind(enum.StrEnum):
    PDF = "pdf"
    JPEG = "jpeg"
    PNG = "png"
    HEIF = "heif"
    DOCX = "docx"
    XLSX = "xlsx"
    CSV = "csv"
    TEXT = "text"
    MARKDOWN = "markdown"
    ZIP = "zip"
    OFFICE_MACRO = "office_macro"
    UNSUPPORTED = "unsupported"


MIME: dict[Kind, str] = {
    Kind.PDF: "application/pdf",
    Kind.JPEG: "image/jpeg",
    Kind.PNG: "image/png",
    Kind.HEIF: "image/heic",
    Kind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    Kind.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    Kind.CSV: "text/csv",
    Kind.TEXT: "text/plain",
    Kind.MARKDOWN: "text/markdown",
    Kind.ZIP: "application/zip",
}

EXTENSIONS: dict[Kind, frozenset[str]] = {
    Kind.PDF: frozenset({"pdf"}),
    Kind.JPEG: frozenset({"jpg", "jpeg", "jpe", "jfif"}),
    Kind.PNG: frozenset({"png"}),
    Kind.HEIF: frozenset({"heic", "heif", "hif"}),
    Kind.DOCX: frozenset({"docx"}),
    Kind.XLSX: frozenset({"xlsx"}),
    Kind.CSV: frozenset({"csv"}),
    Kind.TEXT: frozenset({"txt", "text", "md", "markdown"}),
    Kind.MARKDOWN: frozenset({"md", "markdown"}),
    Kind.ZIP: frozenset({"zip"}),
    Kind.OFFICE_MACRO: frozenset({"docm", "xlsm", "dotm", "xltm", "xlam", "pptm"}),
}

_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"}
_GENERIC_HEIF_BRANDS = {b"mif1", b"msf1"}

_MAIN_PARTS = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml": Kind.DOCX,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml": Kind.XLSX,
}


@dataclass(frozen=True)
class Detection:
    """What a file really is. `mime` is set for allowed kinds and for known refused ones."""

    kind: Kind
    mime: str | None
    detail: str | None = None

    @property
    def allowed(self) -> bool:
        """Accepted on its own content. `text` is not: it passes only as a Markdown policy."""
        return self.kind not in {Kind.UNSUPPORTED, Kind.OFFICE_MACRO, Kind.TEXT}


def name_mismatch(filename: str, detection: Detection) -> bool:
    """True when the file name's extension claims a different type than the content."""
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    if not suffix:
        return False
    expected = EXTENSIONS.get(detection.kind)
    if expected is None:
        # Refused content: any name of an allowed type is a lie about it.
        return any(suffix in names for names in EXTENSIONS.values())
    return suffix not in expected


def _unsupported(detail: str, mime: str | None = None) -> Detection:
    return Detection(Kind.UNSUPPORTED, mime, detail)


def _sniff_ftyp(data: bytes) -> Detection | None:
    if len(data) < 12 or data[4:8] != b"ftyp":
        return None
    size = int.from_bytes(data[0:4], "big")
    box = data[8 : max(min(size, 256), 12)]
    major = box[:4]
    compatible = {box[i : i + 4] for i in range(8, len(box) - 3, 4)}
    brands = {major} | compatible
    if brands & _HEIF_BRANDS or (major in _GENERIC_HEIF_BRANDS and b"avif" not in brands):
        return Detection(Kind.HEIF, MIME[Kind.HEIF])
    if brands & {b"avif", b"avis"}:
        return _unsupported("AVIF image", "image/avif")
    return _unsupported("video or audio (ISO media)", "video/mp4")


_SIGNATURES: tuple[tuple[bytes, str, str | None], ...] = (
    (b"Rar!\x1a\x07", "RAR archive", "application/vnd.rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z archive", "application/x-7z-compressed"),
    (b"\x1f\x8b", "gzip archive", "application/gzip"),
    (b"BZh", "bzip2 archive", "application/x-bzip2"),
    (b"\xfd7zXZ\x00", "xz archive", "application/x-xz"),
    (b"MZ", "Windows executable", "application/vnd.microsoft.portable-executable"),
    (b"\x7fELF", "ELF executable", "application/x-executable"),
    (b"\xcf\xfa\xed\xfe", "Mach-O executable", "application/x-mach-binary"),
    (b"\xce\xfa\xed\xfe", "Mach-O executable", "application/x-mach-binary"),
    (b"\xca\xfe\xba\xbe", "Mach-O or Java class", "application/x-mach-binary"),
    (b"#!", "script", "text/x-shellscript"),
    (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        "legacy Office (OLE2) document",
        "application/x-ole-storage",
    ),
    (b"{\\rtf", "RTF document", "application/rtf"),
    (b"GIF8", "GIF image", "image/gif"),
    (b"II*\x00", "TIFF image", "image/tiff"),
    (b"MM\x00*", "TIFF image", "image/tiff"),
    (b"BM", "BMP image", "image/bmp"),
    (b"RIFF", "RIFF media (WebP, AVI or WAV)", None),
    (b"\x1aE\xdf\xa3", "Matroska or WebM video", "video/webm"),
    (b"OggS", "Ogg media", "audio/ogg"),
    (b"ID3", "MP3 audio", "audio/mpeg"),
)


def _classify_zip(data: bytes) -> Detection:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            content_types = ""
            if "[Content_Types].xml" in names:
                info = archive.getinfo("[Content_Types].xml")
                if info.file_size <= 1024 * 1024 and not info.flag_bits & 0x1:
                    content_types = archive.read(info).decode("utf-8", "replace")
            mimetype = ""
            if "mimetype" in names and archive.getinfo("mimetype").file_size <= 200:
                mimetype = archive.read("mimetype").decode("ascii", "replace").strip()
    except (zipfile.BadZipFile, ValueError, KeyError, EOFError, NotImplementedError):
        return _unsupported("damaged ZIP container")
    except RuntimeError:
        # Raised by zipfile for an encrypted [Content_Types].xml: let the archive check decide.
        return Detection(Kind.ZIP, MIME[Kind.ZIP])

    if content_types:
        lowered = content_types.lower()
        if "macroenabled" in lowered or any(name.endswith("vbaProject.bin") for name in names):
            return Detection(Kind.OFFICE_MACRO, None, "macro-enabled Office document")
        for content_type, kind in _MAIN_PARTS.items():
            if content_type in content_types:
                return Detection(kind, MIME[kind])
        return _unsupported("Office document of a type that is not accepted")
    if mimetype.startswith("application/vnd.oasis.opendocument"):
        return _unsupported("OpenDocument file", mimetype)
    if mimetype == "application/epub+zip":
        return _unsupported("EPUB book", mimetype)
    if "Index/Document.iwa" in names or (
        "index.xml" in names and any(n.startswith("QuickLook/") for n in names)
    ):
        return _unsupported(
            "Apple Pages, Numbers or Keynote document", "application/vnd.apple.pages"
        )
    if "AndroidManifest.xml" in names or "classes.dex" in names:
        return _unsupported("Android package", "application/vnd.android.package-archive")
    if "META-INF/MANIFEST.MF" in names and any(n.endswith(".class") for n in names):
        return _unsupported("Java archive", "application/java-archive")
    return Detection(Kind.ZIP, MIME[Kind.ZIP])


def _as_text(data: bytes) -> str | None:
    """The content as UTF-8 text, or None when it is binary (a NUL or a control character)."""
    if not data or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text[:65_536]):
        return None
    return text


def _looks_like_csv(text: str) -> bool:
    first_line = text.lstrip().splitlines()[0] if text.strip() else ""
    if not any(delimiter in first_line for delimiter in ",;\t"):
        return False
    try:
        csv.Sniffer().sniff(text[:65_536], delimiters=",;\t")
    except csv.Error:
        return False
    return True


def detect(data: bytes) -> Detection:
    """The true type of `data`, judged by content only."""
    if not data:
        return _unsupported("empty file")
    if b"%PDF-" in data[:1024]:
        return Detection(Kind.PDF, MIME[Kind.PDF])
    if data.startswith(b"\xff\xd8\xff"):
        return Detection(Kind.JPEG, MIME[Kind.JPEG])
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return Detection(Kind.PNG, MIME[Kind.PNG])
    ftyp = _sniff_ftyp(data)
    if ftyp is not None:
        return ftyp
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return _classify_zip(data)
    for magic, detail, mime in _SIGNATURES:
        if data.startswith(magic):
            return _unsupported(detail, mime)
    text = _as_text(data)
    if text is not None:
        if _looks_like_csv(text):
            return Detection(Kind.CSV, MIME[Kind.CSV])
        return Detection(Kind.TEXT, MIME[Kind.TEXT])
    return _unsupported("unrecognised content")
