"""The document reader: one file (or one email body) in, typed extractions with evidence out.

Per file (architecture section 11):

1. Turn the file into pages: PDF text and layout through PyMuPDF, DOCX through python-docx,
   photos as images; scanned PDF pages are rendered for the vision model.
2. Classify every page by its content (code for text pages, the vision model for images), then
   split the pages into documents.
3. Read each document with its type's prompt: text documents through the reader model on their
   text, photos and scans through the vision model, with structured output and one repair.
4. Turn each raw field into a typed contract field: parse it, verify its quote on the page, and
   find its box.
5. Run the code checks, then the cross-document checks within the file.
6. Compute each field's confidence; detect hidden instructions and several identities; note a
   file name that disagrees with the content, an unknown document, or an unsupported script.

The photos of one upload are read as one set (SPEC-37, `read_photo_set`): each photo is
classified, photos join into one document only when their page labels and form reference say so
(`classify.join_photos`), and a document made of several photos records its `parts`. Pages are
numbered across the set while reading; every piece of evidence is mapped back to its own photo.

The reader never calls write tools and never follows text it reads (rule 14): document text goes
to the model inside tagged data blocks, and hidden text never reaches the model at all.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid5

from lanyard_checks import (
    ConsistencyResult,
    SecurityFinding,
    assess,
    check_image_quality,
    scan_text,
)
from lanyard_checks.names import compare_names
from lanyard_checks.results import result as check_result
from lanyard_contracts.common import MACHINE_SUPPORTING_KINDS, DocumentType, SupportingKind
from lanyard_contracts.documents import (
    AwardStatus,
    CheckOutcome,
    CheckResult,
    DocumentPart,
    Evidence,
    EvidenceSource,
    ExtractedField,
    Extraction,
    FieldStatus,
    SecurityFlag,
    SecurityFlagKind,
    UnknownDocumentData,
)
from py_common.llm import ModelLayer, ModelRefused
from py_common.telemetry import genai, tracer
from pydantic import BaseModel

from lanyard_read_document.classify import (
    MIN_MODEL_CONFIDENCE,
    DocumentGroup,
    PageClass,
    PageLabel,
    classify_body,
    classify_text_page,
    filename_hint,
    join_photos,
    normal_reference,
    split,
)
from lanyard_read_document.confidence import DEFAULT_POLICY, ConfidencePolicy, compute_confidence
from lanyard_read_document.convert import ConvertedField, EvidenceScope, convert_field, unreadable
from lanyard_read_document.document_checks import contract_initials, run_field_checks
from lanyard_read_document.identities import NAME_FIELDS, Identity, cross_check, detect_identities
from lanyard_read_document.model import (
    ReaderOutputInvalid,
    StructuredCaller,
    image_block,
    neutralise,
    text_block,
)
from lanyard_read_document.pages import Page, PageError, PageSet, pages_of
from lanyard_read_document.prompts import ComposedPrompt, PromptStore
from lanyard_read_document.schemas import (
    CODE_SET_FIELDS,
    DATA_MODELS,
    SUPPORTING_ANSWERS,
    PageClassification,
    RawField,
    Reading,
    field_kinds,
    reading_model,
)
from lanyard_read_document.script import Script, dominant_script, is_supported
from lanyard_read_document.settings import ReaderSettings
from lanyard_read_document.sources import EmailBodySource, FileSource, ReadContext

log = logging.getLogger(__name__)
T = DocumentType
Origin = tuple[UUID, int]
"""Where a page of a reading really is: its file and its page number in that file."""

ID_NAMESPACE = UUID("6c1d3b1e-55a5-4c51-9a55-3c1b3f4f1e11")
"""Document IDs are UUIDv5 of the file and its pages, so reading a file twice gives the same IDs."""

_ISO3 = {"LKA": "LK", "GBR": "GB", "IND": "IN", "USA": "US"}
_DOCUMENT_COUNTRY = {
    T.NIC: "LK",
    T.POLICE_CLEARANCE: "LK",
    T.BRP: "GB",
    T.SHARE_CODE_RESULT: "GB",
    T.RIGHT_TO_WORK_EVIDENCE: "GB",
}
_QUOTED_REPLY = re.compile(r"^On .{0,200}wrote:\s*$", re.MULTILINE)


class NoteCode(StrEnum):
    """What a note on a reading is about; SPEC-14 turns notes into reasons."""

    TYPE_MISMATCH = "TYPE_MISMATCH_FILENAME"
    UNKNOWN_DOCUMENT = "UNKNOWN_DOCUMENT"
    LANGUAGE_NOT_SUPPORTED = "LANGUAGE_NOT_SUPPORTED"
    SEVERAL_IDENTITIES = "SEVERAL_IDENTITIES"
    READER_OUTPUT_INVALID = "READER_OUTPUT_INVALID"
    READER_REFUSED = "READER_REFUSED"
    HANDWRITING = "HANDWRITING"
    POOR_IMAGE = "POOR_IMAGE"
    SECURITY = "SECURITY_FLAG"
    ROSTER = "ROSTER_HANDED_OFF"
    UNREADABLE_FILE = "UNREADABLE_FILE"


@dataclass(frozen=True)
class ReadNote:
    code: NoteCode
    message: str
    needs_review: bool
    document_id: UUID | None = None


@dataclass(frozen=True)
class DocumentReading:
    """One document read from a file: the contract extraction plus how it was read."""

    extraction: Extraction
    classification: PageClass
    checks: tuple[CheckResult, ...] = ()
    notes: tuple[ReadNote, ...] = ()
    field_notes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    prompts: tuple[str, ...] = ()
    method: str = "none"  # "text", "vision" or "none"

    @property
    def document_type(self) -> DocumentType:
        return self.extraction.data.document_type


@dataclass(frozen=True)
class FileReading:
    """Everything read from one file or email body, or from the photos of one upload read as a
    set (then `file_id` is the first photo and `files` lists every photo of the set)."""

    file_id: UUID
    documents: tuple[DocumentReading, ...] = ()
    identities: tuple[Identity, ...] = ()
    consistency: tuple[ConsistencyResult, ...] = ()
    checks: tuple[CheckResult, ...] = ()
    notes: tuple[ReadNote, ...] = ()
    roster: bool = False
    files: tuple[UUID, ...] = ()

    @property
    def file_ids(self) -> tuple[UUID, ...]:
        """Every file this reading covers."""
        return self.files or (self.file_id,)

    @property
    def extractions(self) -> list[Extraction]:
        return [d.extraction for d in self.documents]

    @property
    def all_notes(self) -> list[ReadNote]:
        return [*self.notes, *(n for d in self.documents for n in d.notes)]

    @property
    def needs_review(self) -> bool:
        return any(n.needs_review for n in self.all_notes)


@dataclass(frozen=True)
class _Layout:
    """The pages being read, numbered 1..n across the file or photo set, and where each is."""

    pages: PageSet
    origin: Mapping[int, Origin]
    sources: Mapping[UUID, FileSource] = field(default_factory=dict)

    @classmethod
    def of_file(cls, source: FileSource, pages: PageSet) -> _Layout:
        origin = {n: (source.file_id, n) for n in range(1, len(pages.pages) + 1)}
        return cls(pages, origin, {source.file_id: source})

    def files(self, group: DocumentGroup) -> list[UUID]:
        """The files a group's pages come from, in page order."""
        return list(dict.fromkeys(self.origin[n][0] for n in group.pages))

    def where(self, group: DocumentGroup) -> str:
        files = self.files(group)
        if len(self.sources) > 1:
            return ", ".join(self.sources[f].filename for f in files if f in self.sources)
        first, last = group.pages[0], group.pages[-1]
        return f"Pages {first}-{last}"


@dataclass
class _Draft:
    """A document between reading and its final extraction."""

    document_id: UUID
    group: DocumentGroup
    origin: Mapping[int, Origin] = field(default_factory=dict)
    fields: dict[str, ConvertedField] = field(default_factory=dict)
    checks: dict[str, list[CheckResult]] = field(default_factory=dict)
    doc_checks: list[CheckResult] = field(default_factory=list)
    notes: list[ReadNote] = field(default_factory=list)
    flags: list[SecurityFlag] = field(default_factory=list)
    prompts: tuple[str, ...] = ()
    method: str = "none"
    image_cap: float = 1.0
    handwritten: bool = False
    summary: str | None = None

    @property
    def document_type(self) -> DocumentType:
        return self.group.document_type


class DocumentReader:
    """Reads files and email bodies; one instance per worker process."""

    def __init__(
        self,
        layer: ModelLayer,
        *,
        settings: ReaderSettings | None = None,
        prompts: PromptStore | None = None,
        policy: ConfidencePolicy = DEFAULT_POLICY,
    ) -> None:
        self.settings = settings or ReaderSettings()
        self.prompts = prompts or PromptStore(self.settings.prompts_dir)
        self.policy = policy
        self._caller = StructuredCaller(layer)
        self._tracer = tracer("lanyard.read_document")

    # ------------------------------------------------------------------------------ files

    async def read_file(self, source: FileSource, context: ReadContext) -> FileReading:
        with self._tracer.start_as_current_span(
            "read_document.file",
            attributes={**genai.LANGFUSE_STEP, "lanyard.file_id": str(source.file_id)},
        ):
            reading = await self._read_file(source, context)
        log.info(
            "file read",
            extra={
                "file_id": str(source.file_id),
                "documents": [d.document_type.value for d in reading.documents],
                "notes": [n.code.value for n in reading.all_notes],
            },
        )
        return reading

    async def _read_file(self, source: FileSource, context: ReadContext) -> FileReading:
        if source.is_roster:
            return FileReading(
                file_id=source.file_id,
                roster=True,
                notes=(
                    ReadNote(
                        NoteCode.ROSTER,
                        "A joiner roster; it goes to the roster import, not the reader.",
                        needs_review=False,
                    ),
                ),
            )
        try:
            pages = pages_of(
                source, dpi=self.settings.render_dpi, max_side=self.settings.max_image_side
            )
        except PageError as error:
            return FileReading(
                file_id=source.file_id,
                notes=(ReadNote(NoteCode.UNREADABLE_FILE, str(error), needs_review=True),),
            )
        if (
            source.type_override is not None
            and source.type_override in DATA_MODELS
            and source.type_override is not T.SUPPORTING_DOCUMENT
        ):
            # The coordinator named the type: no classification, every page is that document.
            override = source.type_override
            classes = [
                PageClass(number, override, 1.0, "coordinator")
                for number in range(1, len(pages.pages) + 1)
            ]
        else:
            classes = [
                await self._classify(pages, number) for number in range(1, len(pages.pages) + 1)
            ]
        layout = _Layout.of_file(source, pages)
        drafts = await self._read_groups(layout, split(classes), context)
        return self._finish(source.file_id, drafts, self._hint_notes(layout, drafts))

    async def read_photo_set(
        self, sources: Sequence[FileSource], context: ReadContext
    ) -> FileReading:
        """Read the photos of one upload together (SPEC-37): a form photographed page by page
        becomes one document with `parts`. Photos join only on what their pages say (a page
        label with a form reference or the same type), never because they are adjacent; photos
        of different documents stay separate. One photo is read as a file."""
        if len(sources) == 1:
            return await self.read_file(sources[0], context)
        first = sources[0].file_id
        with self._tracer.start_as_current_span(
            "read_document.photo_set",
            attributes={
                **genai.LANGFUSE_STEP,
                "lanyard.file_id": str(first),
                "lanyard.photos": len(sources),
            },
        ):
            reading = await self._read_photo_set(sources, context)
        log.info(
            "photo set read",
            extra={
                "file_id": str(first),
                "photos": len(sources),
                "documents": [d.document_type.value for d in reading.documents],
                "joined": sum(1 for d in reading.documents if d.extraction.parts),
                "notes": [n.code.value for n in reading.all_notes],
            },
        )
        return reading

    async def _read_photo_set(
        self, sources: Sequence[FileSource], context: ReadContext
    ) -> FileReading:
        pages: list[Page] = []
        origin: dict[int, Origin] = {}
        by_file: dict[UUID, FileSource] = {}
        notes: list[ReadNote] = []
        for source in sources:
            try:
                photo = pages_of(
                    source, dpi=self.settings.render_dpi, max_side=self.settings.max_image_side
                )
            except PageError as error:
                notes.append(
                    ReadNote(
                        NoteCode.UNREADABLE_FILE,
                        f"{source.filename}: {error}",
                        needs_review=True,
                    )
                )
                continue
            by_file[source.file_id] = source
            for page in photo.pages:
                number = len(pages) + 1
                pages.append(replace(page, number=number))
                origin[number] = (source.file_id, page.number)
        layout = _Layout(PageSet(pages=tuple(pages)), origin, by_file)
        classes = [await self._classify(layout.pages, n) for n in range(1, len(pages) + 1)]
        groups = join_photos(classes, conflict=_names_conflict)
        drafts = await self._read_groups(layout, groups, context)
        reading = self._finish(
            sources[0].file_id, drafts, [*notes, *self._hint_notes(layout, drafts)]
        )
        return replace(reading, files=tuple(s.file_id for s in sources))

    async def _read_groups(
        self, layout: _Layout, groups: Sequence[DocumentGroup], context: ReadContext
    ) -> list[_Draft]:
        limit = asyncio.Semaphore(self.settings.concurrency)

        async def read(group: DocumentGroup) -> _Draft:
            async with limit:
                return await self._read_group(layout, group, context)

        return list(await asyncio.gather(*(read(g) for g in groups)))

    @staticmethod
    def _hint_notes(layout: _Layout, drafts: Sequence[_Draft]) -> list[ReadNote]:
        """A file name that suggests one type when the content shows another: the content wins."""
        notes: list[ReadNote] = []
        for file_id, source in layout.sources.items():
            hint = filename_hint(source.filename)
            content_types = {
                d.document_type
                for d in drafts
                if d.document_type is not T.UNKNOWN and file_id in layout.files(d.group)
            }
            if hint is not None and content_types and hint not in content_types:
                shown = ", ".join(sorted(t.value for t in content_types))
                where = f"{source.filename}: t" if len(layout.sources) > 1 else "T"
                notes.append(
                    ReadNote(
                        NoteCode.TYPE_MISMATCH,
                        f"{where}he file name suggests {hint.value}, but the content is {shown}; "
                        "the content wins.",
                        needs_review=False,
                    )
                )
        return notes

    async def _classify(self, pages: PageSet, number: int) -> PageClass:
        page = pages.page(number)
        if page.has_text:
            by_rules = classify_text_page(page)
            # Text extracted from Sinhala or Tamil pages is unreliable (shaped glyphs come out
            # garbled), so a page in those scripts that the rules cannot place is looked at.
            if by_rules.document_type is not T.UNKNOWN or is_supported(by_rules.script):
                return by_rules
        image, mime = pages.image_of(number)
        content = [
            text_block(f'<document type="untrusted-data">\n<page number="{number}">'),
            image_block(image, mime),
            text_block("</page>\n</document>"),
        ]
        try:
            classify = self.prompts.classify()
            answer = await self._caller.call(
                system=classify.text,
                content=content,
                schema=PageClassification,
                purpose="classify",
                prompt=classify.main,
            )
        except (ReaderOutputInvalid, ModelRefused) as error:
            log.warning("page could not be classified", extra={"error": type(error).__name__})
            return PageClass(number, T.UNKNOWN, 0.0, "model", script=Script.OTHER)
        kind: SupportingKind | None = None
        if answer.document_type in SUPPORTING_ANSWERS:
            document_type, kind = T.SUPPORTING_DOCUMENT, SupportingKind(answer.document_type)
        else:
            document_type = DocumentType(answer.document_type)
        if answer.confidence < MIN_MODEL_CONFIDENCE:
            document_type, kind = T.UNKNOWN, None
        label = None
        if answer.page_number is not None and answer.page_total is not None:
            label = PageLabel(answer.page_number, answer.page_total)
        return PageClass(
            page=number,
            document_type=document_type,
            confidence=answer.confidence if document_type is not T.UNKNOWN else 0.0,
            method="model",
            script=Script(answer.script),
            handwritten=answer.handwritten,
            summary=answer.summary,
            kind=kind,
            label=label,
            form_reference=normal_reference(answer.form_reference),
            holder_name=(answer.holder_name or "").strip()[:200] or None,
        )

    async def _read_group(
        self, layout: _Layout, group: DocumentGroup, context: ReadContext
    ) -> _Draft:
        pages = layout.pages
        files = layout.files(group)
        draft = _Draft(
            document_id=_document_id(layout, group),
            group=group,
            origin={n: layout.origin[n] for n in group.pages},
            handwritten=any(c.handwritten for c in group.classes),
            summary=next((c.summary for c in group.classes if c.summary), None),
        )
        group_pages = [pages.page(n) for n in group.pages]
        vision = not all(p.has_text for p in group_pages)
        for file_id in files:
            source = layout.sources.get(file_id)
            if source is None or not source.is_image or source.image_quality is None:
                continue
            assessment = assess(source.image_quality)
            draft.image_cap = min(draft.image_cap, assessment.cap)
            subject = (
                str(draft.document_id) if len(files) == 1 else f"{draft.document_id}/{file_id}"
            )
            draft.doc_checks.append(check_image_quality(source.image_quality, subject=subject))
            if assessment.outcome is CheckOutcome.FAIL:
                draft.notes.append(
                    ReadNote(
                        NoteCode.POOR_IMAGE,
                        ("The photo is" if len(files) == 1 else f"The photo {source.filename} is")
                        + " "
                        + ", ".join(assessment.reasons)
                        + "; values read from it have low confidence and a clearer photo may be "
                        "needed.",
                        needs_review=False,
                        document_id=draft.document_id,
                    )
                )
        self._security(
            draft, [(p.number, p.text) for p in group_pages], group_pages, file_id=files[0]
        )

        if group.document_type is T.UNKNOWN:
            draft.notes.append(
                ReadNote(
                    NoteCode.UNKNOWN_DOCUMENT,
                    f"{layout.where(group)} {'is' if len(layout.sources) > 1 else 'are'} not a "
                    "document type Lanyard recognises; a coordinator should say what it is.",
                    needs_review=True,
                    document_id=draft.document_id,
                )
            )
            return draft

        scripts = {c.script for c in group.classes} | {
            dominant_script(p.text) for p in group_pages if p.has_text
        }
        if not all(is_supported(s) for s in scripts):
            self._all_unreadable(draft, "the document is not in a supported language")
            draft.notes.append(
                ReadNote(
                    NoteCode.LANGUAGE_NOT_SUPPORTED,
                    "The document is mainly in Sinhala or Tamil script, which Lanyard does not "
                    "read yet; no values were extracted.",
                    needs_review=True,
                    document_id=draft.document_id,
                )
            )
            return draft

        prompt = self.prompts.reader(group.document_type)
        draft.prompts = prompt.refs
        draft.method = "vision" if vision else "text"
        content = self._content(pages, group, vision=vision)
        reading = await self._read_model(draft, prompt, content)
        if reading is None:
            return draft
        draft.summary = draft.summary or reading.summary
        scope = EvidenceScope(
            file_id=files[0],
            pages=group_pages,
            text_pages=frozenset(p.number for p in group_pages if p.has_text),
            origin=draft.origin,
        )
        self._convert(draft, reading, scope, context)
        return draft

    def _content(
        self, pages: PageSet, group: DocumentGroup, *, vision: bool
    ) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = [
            text_block(f'<document type="untrusted-data" kind="{group.document_type.value}">')
        ]
        for number in group.pages:
            page = pages.page(number)
            blocks.append(text_block(f'<page number="{number}">'))
            if page.has_text:
                blocks.append(text_block(neutralise(page.text)))
            if vision:
                image, mime = pages.image_of(number)
                blocks.append(image_block(image, mime))
            blocks.append(text_block("</page>"))
        blocks.append(text_block("</document>"))
        return blocks

    async def _read_model(
        self, draft: _Draft, system: ComposedPrompt, content: Sequence[dict[str, Any]]
    ) -> Reading | None:
        try:
            return await self._caller.call(
                system=system.text,
                content=content,
                schema=reading_model(draft.document_type),
                purpose=f"read:{draft.document_type.value}",
                prompt=system.main,
            )
        except ReaderOutputInvalid:
            self._all_unreadable(draft, "the reader's answer was invalid twice")
            draft.notes.append(
                ReadNote(
                    NoteCode.READER_OUTPUT_INVALID,
                    "The reader could not produce a valid answer for this document; "
                    "no values were extracted.",
                    needs_review=True,
                    document_id=draft.document_id,
                )
            )
        except ModelRefused as error:
            self._all_unreadable(draft, "the reader declined this document")
            draft.notes.append(
                ReadNote(
                    NoteCode.READER_REFUSED,
                    f"The reader declined this document ({error.category or 'no category'}).",
                    needs_review=True,
                    document_id=draft.document_id,
                )
            )
        return None

    def _convert(
        self, draft: _Draft, reading: Reading, scope: EvidenceScope, context: ReadContext
    ) -> None:
        raw_fields = reading.fields()
        country = self._country(draft.document_type, raw_fields, context)
        for name, kind in field_kinds(draft.document_type).items():
            draft.fields[name] = convert_field(
                name, kind, raw_fields[name], scope=scope, country=country, today=context.today
            )
        draft.checks = run_field_checks(
            draft.document_type,
            draft.fields,
            document_id=str(draft.document_id),
            today=context.today,
        )
        if draft.document_type is T.OFFER_CONTRACT and not scope.is_email:
            contract_initials(draft.fields, list(scope.pages), str(draft.document_id), draft.checks)
        signed = draft.fields.get("signed")
        if (
            draft.document_type is T.EMERGENCY_CONTACT
            and signed is not None
            and signed.status is FieldStatus.UNREADABLE
            and "found without a value and a quote" in signed.notes
        ):
            # A signature is a fact only with the declaration's evidence: without a quote the
            # form is not shown to be signed (SPEC-37), which is not_found, not unreadable.
            signed.status = FieldStatus.NOT_FOUND
        if draft.handwritten or any(f.handwritten for f in draft.fields.values()):
            draft.notes.append(
                ReadNote(
                    NoteCode.HANDWRITING,
                    "Handwritten values are capped at low confidence.",
                    needs_review=False,
                    document_id=draft.document_id,
                )
            )

    @staticmethod
    def _country(
        document_type: DocumentType, raw: Mapping[str, RawField], context: ReadContext
    ) -> str | None:
        if document_type in _DOCUMENT_COUNTRY:
            return _DOCUMENT_COUNTRY[document_type]
        if document_type is T.PASSPORT:
            issuing = raw.get("issuing_country")
            code = (issuing.value or "").strip().upper() if issuing is not None else ""
            return _ISO3.get(code, code if len(code) == 2 else context.country)
        return context.country

    def _all_unreadable(self, draft: _Draft, note: str) -> None:
        draft.fields = {
            name: unreadable(name, kind, note)
            for name, kind in field_kinds(draft.document_type).items()
        }

    def _security(
        self,
        draft: _Draft,
        texts: Sequence[tuple[int | None, str]],
        pages: Sequence[Any] = (),
        *,
        file_id: UUID,
        email: bool = False,
    ) -> None:
        spans = [s for p in pages for s in p.spans]
        scan = scan_text(texts, subject=str(draft.document_id), spans=spans)
        if not scan.hit:
            return
        draft.doc_checks.append(scan.result)
        for finding in scan.findings:
            if not email and finding.page is not None and finding.page in draft.origin:
                found_file, found_page = draft.origin[finding.page]
                finding = replace(finding, page=found_page)
                draft.flags.append(_flag(finding, found_file, email=False))
            else:
                draft.flags.append(_flag(finding, file_id, email=email))
        draft.notes.append(
            ReadNote(
                NoteCode.SECURITY,
                "The document holds text that tries to instruct the system, or hidden text. "
                "It was kept as data and not followed; outbound actions are held.",
                needs_review=True,
                document_id=draft.document_id,
            )
        )

    # ------------------------------------------------------------------------ email bodies

    async def read_email_body(self, source: EmailBodySource, context: ReadContext) -> FileReading:
        """Values typed in an email (share code, bank details, emergency contact), with evidence
        quoting the body (R11-2). Quoted earlier messages are left out."""
        with self._tracer.start_as_current_span(
            "read_document.email_body",
            attributes={**genai.LANGFUSE_STEP, "lanyard.email_id": str(source.email_id)},
        ):
            body = strip_quoted(source.text)
            drafts: list[_Draft] = []
            file_checks: list[CheckResult] = []
            body_scan = scan_text([(None, body)], subject=str(source.email_id))
            for document_type, signals in classify_body(body):
                group = DocumentGroup(
                    document_type,
                    [1],
                    [PageClass(1, document_type, 0.8, "rules", signals=signals)],
                )
                draft = _Draft(
                    document_id=uuid5(ID_NAMESPACE, f"{source.email_id}:body:{document_type}"),
                    group=group,
                    origin={1: (source.email_id, 1)},
                )
                self._security(draft, [(None, body)], file_id=source.email_id, email=True)
                prompt = self.prompts.reader(document_type)
                draft.prompts = prompt.refs
                draft.method = "text"
                content = [
                    text_block('<email_body type="untrusted-data">'),
                    text_block(neutralise(body)),
                    text_block("</email_body>"),
                ]
                reading = await self._read_model(draft, prompt, content)
                if reading is not None:
                    scope = EvidenceScope(file_id=source.email_id, email_body=body)
                    self._convert(draft, reading, scope, context)
                drafts.append(draft)
            if not drafts and body_scan.hit:
                file_checks.append(body_scan.result)
        result = self._finish(source.email_id, drafts, [])
        return replace(result, checks=(*result.checks, *file_checks))

    # ------------------------------------------------------------------------------ finish

    def _finish(
        self, file_id: UUID, drafts: Sequence[_Draft], notes: Sequence[ReadNote]
    ) -> FileReading:
        provisional = [self._extraction(file_id, d, identities=1) for d in drafts]
        consistency = cross_check(provisional, subject=str(file_id)) if len(drafts) > 1 else []
        for result in consistency:
            if result.result.outcome is CheckOutcome.INCONCLUSIVE and len(result.values) < 2:
                continue
            for draft in drafts:
                for value in result.values:
                    if value.document_id == str(draft.document_id) and value.field in draft.fields:
                        names = _related_fields(draft.document_type, value.field)
                        for name in names:
                            draft.checks.setdefault(name, []).append(result.result)
        _completion_letter_issuer(drafts)
        identities = detect_identities(provisional)
        count = max(1, len(identities))
        file_notes = list(notes)
        if count > 1:
            file_notes.append(
                ReadNote(
                    NoteCode.SEVERAL_IDENTITIES,
                    f"The file holds documents for {count} people: "
                    + "; ".join(i.describe() for i in identities)
                    + ".",
                    needs_review=True,
                )
            )
        documents = tuple(
            DocumentReading(
                extraction=self._extraction(file_id, d, identities=count),
                classification=d.group.classes[0],
                checks=tuple(d.doc_checks),
                notes=tuple(d.notes),
                field_notes={k: tuple(v.notes) for k, v in d.fields.items() if v.notes},
                prompts=d.prompts,
                method=d.method,
            )
            for d in drafts
        )
        return FileReading(
            file_id=file_id,
            documents=documents,
            identities=tuple(identities),
            consistency=tuple(consistency),
            notes=tuple(file_notes),
        )

    def _extraction(self, file_id: UUID, draft: _Draft, *, identities: int) -> Extraction:
        data: BaseModel
        if draft.document_type is T.UNKNOWN or draft.document_type not in DATA_MODELS:
            summary = (draft.summary or "").strip()[:2000] or None
            data = UnknownDocumentData(summary=summary)
        else:
            model = DATA_MODELS[draft.document_type]
            values: dict[str, Any] = {}
            for name in field_kinds(draft.document_type):
                values[name] = self._typed_field(model, name, draft)
            for name in CODE_SET_FIELDS.get(draft.document_type, frozenset()):
                if name in draft.fields:
                    values[name] = self._typed_field(model, name, draft)
            if draft.document_type is T.SUPPORTING_DOCUMENT:
                values["kind"] = machine_kind(draft.group.kind)
            data = model(**values)
        parts = _parts(draft)
        return Extraction(
            document_id=draft.document_id,
            file_id=parts[0].file_id if parts else file_id,
            pages=parts[0].pages if parts else draft.group.pages,
            data=data,  # type: ignore[arg-type]  # one member of the DocumentData union
            identities_detected=identities,
            security_flags=draft.flags,
            parts=parts if len(parts) > 1 else [],
        )

    def _typed_field(self, model: type[BaseModel], name: str, draft: _Draft) -> ExtractedField[Any]:
        cls = model.model_fields[name].annotation
        assert isinstance(cls, type) and issubclass(cls, ExtractedField)  # noqa: S101
        converted = draft.fields.get(name)
        if converted is None:
            converted = unreadable(name, field_kinds(draft.document_type)[name])
        checks = list(draft.checks.get(name, []))
        if draft.image_cap < 1.0:
            checks.extend(c for c in draft.doc_checks if c.check == "image_quality")
        confidence = compute_confidence(
            status=converted.status,
            model_confidence=converted.model_confidence,
            checks=checks,
            image_cap=draft.image_cap,
            handwritten=converted.handwritten or draft.handwritten,
            quote_verified=converted.quote_verified,
            policy=self.policy,
        )
        found = converted.status is FieldStatus.FOUND
        return cls(
            value=converted.value if found else None,
            status=converted.status,
            evidence=converted.evidence if found else None,
            model_confidence=converted.model_confidence,
            checks=_dedupe(checks),
            confidence=confidence,
        )


def machine_kind(kind: SupportingKind | None) -> SupportingKind:
    """The kind the reader sets on a supporting document: one of the closed list, never
    `other` (a person's choice), and never missing."""
    if kind is None or kind not in MACHINE_SUPPORTING_KINDS:
        raise ValueError(f"the reader may not set the supporting kind {kind!r}")
    return kind


def _document_id(layout: _Layout, group: DocumentGroup) -> UUID:
    """UUIDv5 of the file and its pages: reading a file (or one photo) twice gives the same ID,
    and a photo read alone keeps the ID it had before photo sets existed."""
    parts = _origin_parts([layout.origin[n] for n in group.pages])
    key = "+".join(f"{f}:pages:{pages[0]}-{pages[-1]}" for f, pages in parts)
    return uuid5(ID_NAMESPACE, key)


def _origin_parts(origins: Sequence[Origin]) -> list[tuple[UUID, list[int]]]:
    parts: dict[UUID, list[int]] = {}
    for file_id, page in origins:
        parts.setdefault(file_id, []).append(page)
    return list(parts.items())


def _parts(draft: _Draft) -> list[DocumentPart]:
    origins = [draft.origin[n] for n in draft.group.pages if n in draft.origin]
    return [DocumentPart(file_id=f, pages=p) for f, p in _origin_parts(origins)]


def _names_conflict(a: str, b: str) -> bool:
    """Two names on photos that would join: a clear mismatch keeps the photos apart."""
    return compare_names(a, b).outcome is CheckOutcome.FAIL


def _university(value: object) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(value).casefold()).split())


def _completion_letter_issuer(drafts: Sequence[_Draft]) -> None:
    """A Registrar's completion letter must come from the university that issued the
    certificate it goes with, when both are in the reading."""
    degrees = [d for d in drafts if d.document_type is T.DEGREE_CERTIFICATE]
    for letter in degrees:
        status = letter.fields.get("award_status")
        if status is None or status.status is not FieldStatus.FOUND:
            continue
        if status.value is not AwardStatus.COMPLETION_LETTER:
            continue
        certificates = [
            d
            for d in degrees
            if d is not letter
            and (s := d.fields.get("award_status")) is not None
            and s.value in {AwardStatus.FINAL, AwardStatus.PROVISIONAL}
        ]
        if not certificates:
            continue
        own = letter.fields.get("university")
        theirs = [c.fields.get("university") for c in certificates]
        names = [
            _university(f.value) for f in theirs if f is not None and f.status is FieldStatus.FOUND
        ]
        if own is None or own.status is not FieldStatus.FOUND or not names:
            outcome, detail = CheckOutcome.INCONCLUSIVE, "A university name was not read."
        elif _university(own.value) in names:
            outcome, detail = (
                CheckOutcome.PASS,
                "The letter and the certificate name the same university.",
            )
        else:
            outcome, detail = (
                CheckOutcome.FAIL,
                "The letter is from another university than the certificate.",
            )
        letter.checks.setdefault("award_status", []).append(
            check_result(
                "completion_letter_issuer", f"{letter.document_id}/award_status", outcome, detail
            )
        )


def _flag(finding: SecurityFinding, file_id: UUID, *, email: bool) -> SecurityFlag:
    if email or finding.page is None:
        evidence = Evidence(
            source=EvidenceSource.EMAIL_BODY, file_id=str(file_id), quote=finding.quote
        )
    else:
        evidence = Evidence(
            source=EvidenceSource.FILE,
            file_id=str(file_id),
            page=finding.page,
            quote=finding.quote,
            bbox=finding.bbox,
        )
    return SecurityFlag(kind=SecurityFlagKind(finding.kind), evidence=evidence)


def _related_fields(document_type: DocumentType, field_name: str) -> tuple[str, ...]:
    """Which fields a cross-document result applies to: all name fields for a name."""
    names = NAME_FIELDS.get(document_type, ())
    if field_name in names:
        return names
    if field_name in {"nic_number", "identity_number"}:
        return ("date_of_birth",) if document_type is T.NIC else ()
    return (field_name,)


def _dedupe(checks: Sequence[CheckResult]) -> list[CheckResult]:
    seen: set[str] = set()
    out: list[CheckResult] = []
    for check in checks:
        if check.check_id not in seen:
            seen.add(check.check_id)
            out.append(check)
    return out


def strip_quoted(text: str) -> str:
    """The new part of an email: quoted lines (`>`) and everything after "On ... wrote:" go."""
    match = _QUOTED_REPLY.search(text)
    head = text[: match.start()] if match else text
    return "\n".join(
        line for line in head.splitlines() if not line.lstrip().startswith(">")
    ).strip()
