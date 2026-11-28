"""`read_document`: the extractor model behind a tool (architecture sections 9 and 11).

One file (or the email body) in, typed JSON with evidence out, from the SPEC-11 reader. A file
read in an earlier pass is not read again: its stored extractions are returned. The reader has
no tools of its own and never follows text it reads (rule 14).
"""

from __future__ import annotations

from uuid import UUID

from lanyard_contracts.api import ToolRisk
from lanyard_contracts.settings import ApprovalMode
from lanyard_read_document import EmailBodySource, FileReading, FileSource, ReadContext
from lanyard_tool_registry import RetryPolicy, ToolContext, ToolError, ToolUnavailable
from pydantic import BaseModel, Field

from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.services import parse_uuid, recorder_of, services_of
from lanyard_agent_tools.summaries import DocumentReadSummary, summarise_check, summarise_extraction


class ReadInput(BaseModel):
    document_id: str = Field(
        description="A document_id from list_attachments, or the email body's 'email:<id>'.",
        examples=[
            "9b2f0c7e-3d1a-5e8b-9c4d-7f6a5b4c3d2e",
            "email:0b6f0c1e-7d2a-4c8e-9a51-3f2d8e6b1c40",
        ],
    )


class ReadNoteInfo(BaseModel):
    code: str
    message: str
    needs_review: bool


class ReadOutput(BaseModel):
    file_document_id: str
    documents: list[DocumentReadSummary] = Field(
        description="Each document found in the file; one file can hold several."
    )
    notes: list[ReadNoteInfo] = Field(default_factory=list)
    identities: list[str] = Field(
        default_factory=list, description="People found when a file holds several identities."
    )
    from_earlier_pass: bool = False


def _output(key: UUID, reading: FileReading, *, earlier: bool) -> ReadOutput:
    return ReadOutput(
        file_document_id=str(key),
        documents=[summarise_extraction(d.extraction, d.checks) for d in reading.documents],
        notes=[
            ReadNoteInfo(code=n.code.value, message=n.message, needs_review=n.needs_review)
            for n in reading.all_notes
        ],
        identities=[i.describe() for i in reading.identities]
        if len(reading.identities) > 1
        else [],
        from_earlier_pass=earlier,
    )


@REGISTRY.register(
    name="read_document",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=240,
    version="1.0.0",
    retry=RetryPolicy(max_retries=1, initial_delay_s=2.0),
)
async def read_document(args: ReadInput, ctx: ToolContext) -> ReadOutput:
    """Read one document that passed the scan and return its typed fields, each with status
    (found, not_found, unreadable), computed confidence and the code checks already run on it
    (MRZ digits, NIC birth date, dates, names), plus notes such as an unknown type, a file name
    that disagrees with the content, hidden instructions, or several people in one file. Call
    it once per document_id from list_attachments, and once for the email body when there is
    one (share codes, bank details and emergency contacts are often typed in the email). Do not
    call it for refused files. Sensitive values (identity numbers, dates of birth) are shown
    only as found or not: use the check tools to compare them.
    """
    services, recorder = services_of(ctx), recorder_of(ctx)
    facts = services.facts
    context = ReadContext(today=ctx.today, country=ctx.country)
    if args.document_id.startswith("email:"):
        body = facts.email_body
        if body is None or args.document_id != body.document_ref:
            raise ToolError("no such email body on this case")
        if body.email_id in recorder.readings:
            return _output(body.email_id, recorder.readings[body.email_id], earlier=False)
        reading = await services.reader.read_email_body(
            EmailBodySource(email_id=body.email_id, text=body.text), context
        )
        recorder.record_reading(body.email_id, reading)
        return _output(body.email_id, reading, earlier=False)

    document = facts.document(parse_uuid(args.document_id))
    if document is None:
        raise ToolError("document_id is not on this case; use an ID from list_attachments")
    if document.file_id in recorder.readings:
        return _output(document.document_id, recorder.readings[document.file_id], earlier=False)
    stored = facts.stored_extractions.get(document.file_id)
    if stored:
        reading = _stored_reading(document.file_id, stored)
        recorder.record_reading(document.file_id, reading)
        return _output(document.document_id, reading, earlier=True)
    try:
        data = await services.store.get_clean(document.clean_key)
    except Exception as error:
        raise ToolUnavailable(f"the file could not be fetched ({type(error).__name__})") from error
    source = FileSource(
        file_id=document.file_id,
        filename=document.filename,
        true_type=document.true_type,
        data=data,
        image_quality=document.image_quality,
        type_override=document.type_override,
    )
    reading = await services.reader.read_file(source, context)
    recorder.record_reading(document.file_id, reading)
    return _output(document.document_id, reading, earlier=False)


def _stored_reading(file_id: UUID, extractions: tuple[object, ...]) -> FileReading:
    """A reading rebuilt from an earlier pass's stored extractions."""
    from lanyard_contracts.documents import Extraction
    from lanyard_read_document import DocumentReading, PageClass

    docs = []
    for extraction in extractions:
        if not isinstance(extraction, Extraction):
            continue
        cls = PageClass(
            extraction.pages[0], extraction.data.document_type, 1.0, "stored", signals=()
        )
        docs.append(DocumentReading(extraction=extraction, classification=cls))
    return FileReading(file_id=file_id, documents=tuple(docs))


__all__ = ["ReadInput", "ReadOutput", "read_document", "summarise_check"]
