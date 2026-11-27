"""Pages of a file: text, layout and hidden-text spans for digital PDFs and DOCX, images for photos
and scans (architecture section 11; Docling stays out of this path, SPEC-11 agent notes).

A PDF page whose text layer holds fewer than `MIN_TEXT_CHARS` letters and digits is a scan: it
is rendered to PNG for the vision model. Hidden spans (white, tiny or off-page text) are kept for
the security detector but left out of the visible text the classifier and the model see.
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import docx
import pymupdf
from lanyard_checks.security import TextSpan, hidden_reason
from PIL import Image, UnidentifiedImageError

from lanyard_read_document.sources import FileSource

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

MIN_TEXT_CHARS = 20
_A4 = (595.0, 842.0)
_ALNUM = re.compile(r"[^\w<]", re.UNICODE)

BBox = tuple[float, float, float, float]


class PageError(ValueError):
    """The file cannot be turned into pages (it passed the scan, so this is rare)."""


@dataclass(frozen=True)
class Word:
    text: str
    bbox: BBox


@dataclass(frozen=True)
class Page:
    """One page: its visible text and words (text pages) or its image (photos and scans)."""

    number: int
    text: str = ""
    words: tuple[Word, ...] = ()
    spans: tuple[TextSpan, ...] = ()
    size: tuple[float, float] | None = None
    image: bytes | None = field(default=None, repr=False)
    image_mime: str | None = None

    @property
    def has_text(self) -> bool:
        return len(re.findall(r"\w", self.text)) >= MIN_TEXT_CHARS

    @property
    def top_lines(self) -> str:
        """The first few non-empty lines, where a document's title usually is."""
        lines = [line for line in self.text.splitlines() if line.strip()]
        return "\n".join(lines[:4])


@dataclass(frozen=True)
class PageSet:
    """Every page of one file, and a way to render a text page when the vision model needs it."""

    pages: tuple[Page, ...]
    pdf: bytes | None = field(default=None, repr=False)
    render_dpi: int = 150

    def page(self, number: int) -> Page:
        return self.pages[number - 1]

    def image_of(self, number: int) -> tuple[bytes, str]:
        """The page as an image: its own for photos and scans, rendered for PDF text pages."""
        page = self.page(number)
        if page.image is not None and page.image_mime is not None:
            return page.image, page.image_mime
        if self.pdf is None:
            raise PageError(f"page {number} has no image")
        with pymupdf.open(stream=self.pdf, filetype="pdf") as document:
            pixmap = document[number - 1].get_pixmap(dpi=self.render_dpi)
            return pixmap.tobytes("png"), "image/png"


# ------------------------------------------------------------------------------------- PDFs


def _span(page_number: int, raw: dict[str, Any], size: tuple[float, float]) -> TextSpan:
    x0, y0, x1, y1 = raw["bbox"]
    return TextSpan(
        page=page_number,
        text=unicodedata.normalize("NFKC", str(raw.get("text", ""))),
        bbox=(float(x0), float(y0), float(x1), float(y1)),
        page_size=size,
        color=int(raw.get("color", 0)),
        size=float(raw.get("size", 10.0)),
        alpha=int(raw.get("alpha", 255)),
    )


def _pdf_page(page: Any, number: int, *, dpi: int) -> Page:
    rect = page.rect
    size = (float(rect.width), float(rect.height))
    layout = page.get_text("dict", sort=True)
    spans: list[TextSpan] = []
    lines: list[str] = []
    for block in layout.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            visible: list[str] = []
            for raw in line.get("spans", []):
                span = _span(number, raw, size)
                spans.append(span)
                if hidden_reason(span) is None:
                    visible.append(span.text)
            text = "".join(visible).strip()
            if text:
                lines.append(text)
        lines.append("")
    hidden = {(s.text, s.bbox) for s in spans if hidden_reason(s) is not None}
    words = tuple(
        Word(str(w[4]), (float(w[0]), float(w[1]), float(w[2]), float(w[3])))
        for w in page.get_text("words", sort=True)
        if not any(
            unicodedata.normalize("NFKC", str(w[4])) in text and _inside(w, box)
            for text, box in hidden
        )
    )
    visible_text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    result = Page(number=number, text=visible_text, words=words, spans=tuple(spans), size=size)
    if result.has_text:
        return result
    pixmap = page.get_pixmap(dpi=dpi)
    return Page(
        number=number,
        text=visible_text,
        words=words,
        spans=tuple(spans),
        size=size,
        image=pixmap.tobytes("png"),
        image_mime="image/png",
    )


def _inside(word: Any, box: BBox) -> bool:
    cx, cy = (float(word[0]) + float(word[2])) / 2, (float(word[1]) + float(word[3])) / 2
    return box[0] - 1 <= cx <= box[2] + 1 and box[1] - 1 <= cy <= box[3] + 1


def pdf_pages(data: bytes, *, dpi: int) -> PageSet:
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception as error:  # MuPDF raises several error types
        raise PageError(f"unreadable PDF: {type(error).__name__}") from None
    with document:
        if document.needs_pass:
            raise PageError("the PDF needs a password")
        pages = tuple(
            _pdf_page(document.load_page(i), i + 1, dpi=dpi) for i in range(document.page_count)
        )
    if not pages:
        raise PageError("the PDF has no pages")
    return PageSet(pages=pages, pdf=data, render_dpi=dpi)


# ------------------------------------------------------------------------------------- DOCX


def _docx_hidden(run: Any) -> bool:
    font = run.font
    color = font.color.rgb if font.color is not None and font.color.type is not None else None
    return bool(font.hidden) or (color is not None and str(color).upper() in {"FFFFFF"})


def docx_pages(data: bytes) -> PageSet:
    """A DOCX as one text page (python-docx; macros never get here, the scan refused them)."""
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as error:  # python-docx raises several error types
        raise PageError(f"unreadable DOCX: {type(error).__name__}") from None
    lines: list[str] = []
    spans: list[TextSpan] = []

    def add(paragraph: Any) -> None:
        visible: list[str] = []
        for run in paragraph.runs:
            if _docx_hidden(run):
                # No layout in a DOCX: a hidden run gets a nominal box on the page.
                spans.append(
                    TextSpan(1, run.text, (0.0, 0.0, 1.0, 1.0), _A4, color=0xFFFFFF, alpha=0)
                )
            else:
                visible.append(run.text)
        text = unicodedata.normalize("NFKC", "".join(visible)).strip()
        if text:
            lines.append(text)

    for paragraph in document.paragraphs:
        add(paragraph)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    add(paragraph)
    return PageSet(pages=(Page(number=1, text="\n".join(lines), spans=tuple(spans)),))


# ----------------------------------------------------------------------------------- images


def image_pages(data: bytes, *, max_side: int) -> PageSet:
    """A photo as one image page, shrunk to `max_side` on the long side for the model."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            fmt = (image.format or "").upper()
            mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}.get(fmt)
            if mime is not None and max(image.size) <= max_side:
                return PageSet(pages=(Page(number=1, image=data, image_mime=mime),))
            converted = image.convert("RGB")
            converted.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            converted.save(out, format="JPEG", quality=90)
    except (UnidentifiedImageError, OSError) as error:
        raise PageError(f"unreadable image: {type(error).__name__}") from None
    return PageSet(pages=(Page(number=1, image=out.getvalue(), image_mime="image/jpeg"),))


def pages_of(source: FileSource, *, dpi: int, max_side: int) -> PageSet:
    if source.is_pdf:
        return pdf_pages(source.data, dpi=dpi)
    if source.is_docx:
        return docx_pages(source.data)
    if source.is_image:
        return image_pages(source.data, max_side=max_side)
    raise PageError(f"the reader does not read {source.true_type}")


# ------------------------------------------------------------------------- finding evidence


def compact(text: str) -> str:
    """Letters, digits and `<` only, case folded: how quotes are compared with the page."""
    return _ALNUM.sub("", text.casefold()).replace("_", "")


def quote_on_page(page: Page, quote: str) -> bool:
    target = compact(quote)
    return bool(target) and target in compact(page.text)


def locate(page: Page, quote: str) -> BBox | None:
    """The box around a quote on a text page, as fractions of the page, or None.

    Words are matched on letters and digits only, so the quote's spacing and punctuation do
    not need to match the PDF's ("W12 345 678" finds the words W12, 345 and 678).
    """
    target = compact(quote)
    if not target or page.size is None or not page.words:
        return None
    keys = [compact(w.text) for w in page.words]
    for start in range(len(keys)):
        if not keys[start]:
            continue
        acc = ""
        for end in range(start, min(start + 60, len(keys))):
            acc += keys[end]
            if acc == target:
                return _box(page.words[start : end + 1], page.size)
            if not target.startswith(acc):
                break
    return None


def _box(words: tuple[Word, ...], size: tuple[float, float]) -> BBox:
    width, height = size

    def frac(value: float, whole: float) -> float:
        return round(min(1.0, max(0.0, value / whole)), 4)

    return (
        frac(min(w.bbox[0] for w in words), width),
        frac(min(w.bbox[1] for w in words), height),
        frac(max(w.bbox[2] for w in words), width),
        frac(max(w.bbox[3] for w in words), height),
    )
