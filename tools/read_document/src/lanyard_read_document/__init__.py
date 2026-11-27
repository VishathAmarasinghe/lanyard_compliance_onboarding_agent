"""The document reader (SPEC-11): any supported document becomes typed JSON with evidence,
code checks and computed confidence (architecture section 11).

    reader = DocumentReader(layer)                     # layer: py_common.llm.ModelLayer
    reading = await reader.read_file(FileSource.from_verdict(verdict, data), ReadContext(today))
    reading.extractions        # list[Extraction] from packages/contracts
    reading.needs_review       # an unknown type, unsupported script, security flag, ...
    body = await reader.read_email_body(EmailBodySource(email_id, text), ReadContext(today))

The agent's `read_document` tool (SPEC-14) wraps this; it never calls write tools.
"""

from lanyard_read_document.classify import PageClass, classify_text_page, filename_hint, split
from lanyard_read_document.confidence import (
    DEFAULT_POLICY,
    ConfidencePolicy,
    compute_confidence,
)
from lanyard_read_document.identities import Identity, cross_check, detect_identities
from lanyard_read_document.model import ReaderOutputInvalid
from lanyard_read_document.pages import Page, PageError, PageSet, pages_of
from lanyard_read_document.prompts import Prompt, PromptError, PromptStore
from lanyard_read_document.reader import (
    DocumentReader,
    DocumentReading,
    FileReading,
    NoteCode,
    ReadNote,
    strip_quoted,
)
from lanyard_read_document.schemas import READABLE_TYPES, PageClassification, reading_model
from lanyard_read_document.script import Script, dominant_script
from lanyard_read_document.settings import ReaderSettings
from lanyard_read_document.sources import EmailBodySource, FileSource, ReadContext

__all__ = [
    "DEFAULT_POLICY",
    "READABLE_TYPES",
    "ConfidencePolicy",
    "DocumentReader",
    "DocumentReading",
    "EmailBodySource",
    "FileReading",
    "FileSource",
    "Identity",
    "NoteCode",
    "Page",
    "PageClass",
    "PageClassification",
    "PageError",
    "PageSet",
    "Prompt",
    "PromptError",
    "PromptStore",
    "ReadContext",
    "ReadNote",
    "ReaderOutputInvalid",
    "ReaderSettings",
    "Script",
    "classify_text_page",
    "compute_confidence",
    "cross_check",
    "detect_identities",
    "dominant_script",
    "filename_hint",
    "pages_of",
    "reading_model",
    "split",
    "strip_quoted",
]
