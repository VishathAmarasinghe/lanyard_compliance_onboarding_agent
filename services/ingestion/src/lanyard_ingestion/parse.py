"""Docling parsing: PDF, DOCX and Markdown into ordered blocks with headings, pages and tables.

Docling reads layout, headings and tables (architecture section 12, step 2). PDFs go through its
layout and table-structure models with OCR off: policy documents are digital, and a scanned
policy should fail loudly rather than be guessed at. DOCX and Markdown use Docling's simple
pipeline, which needs no models. Conversion is CPU-bound and synchronous, so it runs in a worker
thread and never blocks the event loop.

The result is a flat list of `Block`s in reading order, plus the whole document as Markdown for
the chunk-header prompt. Page headers and footers (the watermark banner) are furniture to
Docling and do not appear in the body.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import threading
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from py_common.telemetry import tracer

log = logging.getLogger(__name__)

BlockKind = Literal["title", "heading", "text", "list", "table"]

_NUMBERED = re.compile(r"^[0-9]{1,3}(?:\.[0-9]{1,3}){0,5}\.?\s+\S")
WATERMARK_LINE = re.compile(r"^\s*SPECIMEN\s*[\u2013\u2014-]\s*SYNTHETIC\s*$", re.IGNORECASE)

BINARY_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
# UTF-8 text the scan worker may report for a Markdown file; accepted only with a Markdown name.
TEXT_TYPES = frozenset({"text/markdown", "text/x-markdown", "text/plain", "text/csv"})
MARKDOWN_SUFFIXES = (".md", ".markdown")
_SUFFIX_FORMAT = {".pdf": "pdf", ".docx": "docx", ".md": "md", ".markdown": "md"}


class UnsupportedPolicyFile(ValueError):  # noqa: N818 - reads as a property of the file
    """The file is not a PDF, DOCX or Markdown policy, or Docling could not read it."""


@dataclass(frozen=True)
class Block:
    """One body element in reading order."""

    kind: BlockKind
    text: str
    level: int | None = None
    page: int | None = None


@dataclass(frozen=True)
class ParsedDocument:
    """A converted document: its blocks, its Markdown, and how many pages it has."""

    blocks: list[Block]
    markdown: str
    page_count: int | None = None
    source_format: str = "md"
    title: str | None = field(default=None)

    @cached_property
    def plain_text(self) -> str:
        return "\n".join(block.text for block in self.blocks)


def policy_format(filename: str, mime: str | None = None) -> str:
    """`pdf`, `docx` or `md`. The scan worker's true type wins over the file name; without one
    (local demo files), the suffix decides."""
    if mime is None:
        suffix = Path(filename).suffix.lower()
        if suffix in _SUFFIX_FORMAT:
            return _SUFFIX_FORMAT[suffix]
    elif mime in BINARY_TYPES:
        return BINARY_TYPES[mime]
    elif mime in TEXT_TYPES and filename.lower().endswith(MARKDOWN_SUFFIXES):
        return "md"
    raise UnsupportedPolicyFile(f"{filename}: policies must be PDF, DOCX or Markdown, not {mime}")


def _stream_name(filename: str, fmt: str) -> str:
    stem = Path(filename).stem or "policy"
    return f"{stem}.{fmt}"


TableMode = Literal["fast", "accurate"]


def pdf_head_text(data: bytes, *, pages: int = 10) -> str:
    """The text layer of a PDF's first pages, read without any model in well under a second.

    Empty when the PDF has no text layer or pdfium cannot open it: the full parse then decides.
    """
    import pypdfium2

    try:
        pdf = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError:
        return ""
    try:
        texts: list[str] = []
        for index in range(min(pages, len(pdf))):
            page = pdf[index]
            textpage = page.get_textpage()
            texts.append(textpage.get_text_range())
            textpage.close()
            page.close()
        return "\n".join(texts)
    except pypdfium2.PdfiumError:
        return ""
    finally:
        pdf.close()


class DoclingParser:
    """Converts policy files with one Docling converter per process (models load once).

    Table structure runs in Docling's fast mode by default: on the shared CPU it reads a page
    with tables about a third faster than the accurate mode, with the same tables found.
    """

    def __init__(
        self, *, artifacts_path: Path | None = None, table_mode: TableMode = "fast"
    ) -> None:
        self._artifacts_path = artifacts_path
        self._table_mode = table_mode
        self._converter: Any = None
        self._lock = threading.Lock()

    def _build(self) -> Any:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            PdfPipelineOptions,
            TableFormerMode,
            TableStructureOptions,
        )
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
        options.table_structure_options = TableStructureOptions(
            mode=TableFormerMode(self._table_mode)
        )
        if self._artifacts_path is not None:
            options.artifacts_path = self._artifacts_path
        return DocumentConverter(
            allowed_formats=[InputFormat.PDF, InputFormat.DOCX, InputFormat.MD],
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
        )

    @property
    def converter(self) -> Any:
        with self._lock:
            if self._converter is None:
                self._converter = self._build()
            return self._converter

    def warm(self) -> None:
        """Import Docling and load its PDF models now (about a minute on the shared CPU), so
        the first policy upload after a start does not wait for them."""
        from docling.datamodel.base_models import InputFormat

        self.converter.initialize_pipeline(InputFormat.PDF)

    async def parse(self, data: bytes, *, filename: str, mime: str | None = None) -> ParsedDocument:
        fmt = policy_format(filename, mime)
        with tracer("lanyard.ingestion").start_as_current_span(
            "ingestion.parse", attributes={"lanyard.format": fmt, "lanyard.bytes": len(data)}
        ):
            return await asyncio.to_thread(self._parse_sync, data, filename, fmt)

    def _parse_sync(self, data: bytes, filename: str, fmt: str) -> ParsedDocument:
        from docling.datamodel.base_models import ConversionStatus, DocumentStream

        stream = DocumentStream(name=_stream_name(filename, fmt), stream=io.BytesIO(data))
        try:
            result = self.converter.convert(stream, raises_on_error=False)
        except Exception as exc:  # Docling raises many types for a broken file
            raise UnsupportedPolicyFile(f"{filename}: Docling could not read it ({exc})") from exc
        if result.status not in (ConversionStatus.SUCCESS, ConversionStatus.PARTIAL_SUCCESS):
            raise UnsupportedPolicyFile(f"{filename}: Docling conversion {result.status.value}")
        parsed = to_parsed(result.document, source_format=fmt)
        if not parsed.blocks:
            raise UnsupportedPolicyFile(f"{filename}: no text found (scanned policies are refused)")
        log.info(
            "policy parsed",
            extra={"format": fmt, "blocks": len(parsed.blocks), "pages": parsed.page_count},
        )
        return parsed


def _page_of(item: Any) -> int | None:
    provenance = getattr(item, "prov", None) or []
    for prov in provenance:
        page = getattr(prov, "page_no", None)
        if isinstance(page, int) and page >= 1:
            return page
    return None


def _clean(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    kept = [line for line in lines if not WATERMARK_LINE.match(line)]
    return "\n".join(kept).strip()


def to_parsed(document: Any, *, source_format: str) -> ParsedDocument:
    """Walk a `DoclingDocument` body into blocks."""
    from docling_core.types.doc.document import (
        ListItem,
        SectionHeaderItem,
        TableItem,
        TextItem,
        TitleItem,
    )
    from docling_core.types.doc.labels import DocItemLabel

    blocks: list[Block] = []
    title: str | None = None
    for item, _depth in document.iterate_items():
        page = _page_of(item)
        if isinstance(item, TableItem):
            table = _clean(item.export_to_markdown(doc=document))
            if table:
                blocks.append(Block("table", table, page=page))
            continue
        if not isinstance(item, TextItem):
            continue  # pictures, groups and other non-text items
        if item.label in (DocItemLabel.PAGE_HEADER, DocItemLabel.PAGE_FOOTER):
            continue
        text = _clean(item.text or "")
        if not text:
            continue
        if isinstance(item, TitleItem):
            title = title or text
            blocks.append(Block("title", text, level=0, page=page))
        elif isinstance(item, SectionHeaderItem):
            blocks.append(Block("heading", text, level=int(item.level or 1), page=page))
        elif isinstance(item, ListItem):
            blocks.append(Block("list", text, page=page))
        else:
            blocks.append(Block("text", text, page=page))
    if (
        title is None
        and blocks
        and blocks[0].kind == "heading"
        and not _NUMBERED.match(blocks[0].text)
    ):
        # PDF layout models label the title as a section header; an unnumbered heading that
        # opens the document is its title.
        first = blocks[0]
        title = first.text
        blocks[0] = Block("title", first.text, level=0, page=first.page)
    pages = getattr(document, "pages", None) or {}
    markdown = _clean(document.export_to_markdown())
    return ParsedDocument(
        blocks=blocks,
        markdown=markdown,
        page_count=len(pages) or None,
        source_format=source_format,
        title=title,
    )
