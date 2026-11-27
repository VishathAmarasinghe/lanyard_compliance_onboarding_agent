"""Office documents (DOCX, XLSX): macros and active content (SPEC-07 commit 4, ASI05).

Refused as `macro`: a VBA project (`vbaProject.bin`), Excel 4 macro sheets, or any macro found
by oletools. Refused as `active_content`: ActiveX controls, embedded OLE packages (which can
carry programs), and a remote template, which makes Word fetch a document from the internet
when the file opens. Nothing in the document is executed; only its package parts are read.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile

from lanyard_contracts.events import FailureReason
from oletools.olevba import VBA_Parser

from lanyard_scan.errors import FileRejected

log = logging.getLogger(__name__)

_EXTERNAL_TEMPLATE = re.compile(
    rb'Type="[^"]*/attachedTemplate"[^>]*TargetMode="External"|'
    rb'TargetMode="External"[^>]*Type="[^"]*/attachedTemplate"',
    re.IGNORECASE,
)
_MAX_PART = 5 * 1024 * 1024


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    info = archive.getinfo(name)
    return archive.read(info) if info.file_size <= _MAX_PART else b""


def check_office(data: bytes, filename: str) -> None:
    """Raise `FileRejected` if the OOXML document holds macros or active content."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            lowered = [name.lower() for name in names]
            if any(name.endswith("vbaproject.bin") for name in lowered):
                raise FileRejected(FailureReason.MACRO, "the document contains a VBA project")
            if any(
                "/macrosheets/" in name or name.startswith("xl/macrosheets") for name in lowered
            ):
                raise FileRejected(
                    FailureReason.MACRO, "the workbook contains Excel 4 macro sheets"
                )
            if any("/activex/" in name for name in lowered):
                raise FileRejected(
                    FailureReason.ACTIVE_CONTENT, "the document contains ActiveX controls"
                )
            if any(re.search(r"/embeddings/oleobject\d*\.bin$", name) for name in lowered):
                raise FileRejected(
                    FailureReason.ACTIVE_CONTENT, "the document embeds an OLE package"
                )
            for name in names:
                if name.lower().endswith(".rels") and _EXTERNAL_TEMPLATE.search(
                    _read(archive, name)
                ):
                    raise FileRejected(
                        FailureReason.ACTIVE_CONTENT, "the document loads a remote template"
                    )
    except FileRejected:
        raise
    except (zipfile.BadZipFile, KeyError, OSError, ValueError, EOFError) as error:
        raise FileRejected(FailureReason.CORRUPT, f"damaged Office document: {error}") from None

    # Second opinion from oletools, which also understands macros hidden in other parts.
    try:
        parser = VBA_Parser(filename or "document.docx", data=data)
        try:
            if parser.detect_vba_macros():
                raise FileRejected(FailureReason.MACRO, "oletools found VBA macros")
        finally:
            parser.close()
    except FileRejected:
        raise
    except Exception as error:  # oletools raises many error types on malformed input
        raise FileRejected(
            FailureReason.CORRUPT, f"the document could not be inspected: {type(error).__name__}"
        ) from None


def docx_page_count(data: bytes) -> int | None:
    """Pages recorded in `docProps/app.xml`, when Word wrote them."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "docProps/app.xml" not in archive.namelist():
                return None
            match = re.search(rb"<Pages>(\d{1,6})</Pages>", _read(archive, "docProps/app.xml"))
    except (zipfile.BadZipFile, KeyError, OSError, ValueError):
        return None
    pages = int(match.group(1)) if match else 0
    return pages if pages >= 1 else None
