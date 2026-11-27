"""PDFs: encryption, active content and structure (SPEC-07 commit 4, ASI05).

Refused as `encrypted`: a PDF that needs a password to open (the candidate is asked for an open
copy; never for the password). Refused as `active_content`: JavaScript, launch actions,
embedded files, rich media, XFA forms, or form submission and data import actions. Refused as
`corrupt`: anything MuPDF cannot open, or a PDF with no pages. Objects are read through
PyMuPDF; nothing in the document is rendered or run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf
from lanyard_contracts.events import FailureReason

from lanyard_scan.errors import FileRejected

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

_ACTIVE = re.compile(
    r"/(JavaScript|JS|Launch|EmbeddedFiles?|RichMedia|XFA|SubmitForm|ImportData|GoToE)\b"
)
_MAX_OBJECTS = 200_000


@dataclass(frozen=True)
class PdfInfo:
    page_count: int


def inspect_pdf(data: bytes) -> PdfInfo:
    """Page count of a safe PDF, or `FileRejected` with the reason."""
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as error:  # MuPDF raises FileDataError, RuntimeError and others
        raise FileRejected(
            FailureReason.CORRUPT, f"unreadable PDF: {type(error).__name__}"
        ) from None
    with document:
        if document.needs_pass:
            raise FileRejected(FailureReason.ENCRYPTED, "the PDF needs a password to open")
        if document.page_count < 1:
            raise FileRejected(FailureReason.CORRUPT, "the PDF has no pages")
        if document.embfile_count() > 0:
            raise FileRejected(FailureReason.ACTIVE_CONTENT, "the PDF has embedded files")
        objects = document.xref_length()
        if objects > _MAX_OBJECTS:
            raise FileRejected(FailureReason.ARCHIVE_LIMIT, "the PDF has too many objects")
        for xref in range(1, objects):
            try:
                body = document.xref_object(xref, compressed=False)
            except Exception:  # noqa: S112 - a damaged object cannot hold active content we act on
                continue
            match = _ACTIVE.search(body)
            if match:
                raise FileRejected(
                    FailureReason.ACTIVE_CONTENT, f"the PDF contains /{match.group(1)}"
                )
        return PdfInfo(page_count=document.page_count)
