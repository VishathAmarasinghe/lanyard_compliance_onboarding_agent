"""`list_attachments`: every file on the case and what became of it (R14-2)."""

from __future__ import annotations

from lanyard_contracts.api import ToolRisk
from lanyard_contracts.settings import ApprovalMode
from lanyard_tool_registry import RetryPolicy, ToolContext
from pydantic import BaseModel, Field

from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.services import services_of

ACCEPTED_FORMATS = "PDF, JPG, PNG or HEIC photos, or DOCX"


class NoArguments(BaseModel):
    """This tool takes no arguments."""


class AttachmentInfo(BaseModel):
    document_id: str = Field(description="Pass this to read_document.")
    filename: str
    file_type: str
    pages: int
    source: str
    known_type: str = Field(description="'unknown' until the document is read.")
    name_mismatch: bool = False
    already_read: bool = False


class RefusedInfo(BaseModel):
    file_id: str
    filename: str
    reason: str = Field(description="Why the file could not be used. Never guess its content.")
    citation: str


class LinkInfo(BaseModel):
    host: str
    kind: str
    citation: str


class EmailBodyInfo(BaseModel):
    document_id: str = Field(description="Pass this to read_document to read the email text.")
    subject: str
    characters: int


class AttachmentsOutput(BaseModel):
    documents: list[AttachmentInfo]
    refused_files: list[RefusedInfo]
    ignored_inline_images: list[str]
    links_found: list[LinkInfo]
    email_body: EmailBodyInfo | None = None
    no_files: bool = Field(description="True when nothing arrived at all.")
    no_files_citation: str | None = None
    accepted_formats: str = ACCEPTED_FORMATS


@REGISTRY.register(
    name="list_attachments",
    risk=ToolRisk.READ,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.0.0",
    retry=RetryPolicy(max_retries=1),
)
async def list_attachments(args: NoArguments, ctx: ToolContext) -> AttachmentsOutput:
    """List every file on the case: documents that passed the virus scan (with their
    document_id for read_document), files that were refused and why (encrypted, corrupt,
    unsupported, too large, infected, an archive we could not open), inline images that were
    ignored, links to file-sharing sites found in the email (never opened), and the email body
    as a readable pseudo-document. Call it first, once. A refused file or a link means the
    candidate must be asked for the file in a draft_email naming it; never guess what it holds.
    """
    facts = services_of(ctx).facts
    stored = facts.stored_extractions
    documents = [
        AttachmentInfo(
            document_id=str(d.document_id),
            filename=d.filename,
            file_type=d.true_type,
            pages=len(d.pages),
            source=d.source,
            known_type=d.document_type.value,
            name_mismatch=d.name_mismatch,
            already_read=d.file_id in stored,
        )
        for d in facts.documents
    ]
    refused = [
        RefusedInfo(
            file_id=str(f.file_id),
            filename=f.filename,
            reason=f.reason.value,
            citation=f.citation,
        )
        for f in facts.refused_files
    ]
    body = facts.email_body
    no_files = not facts.documents and not facts.refused_files
    return AttachmentsOutput(
        documents=documents,
        refused_files=refused,
        ignored_inline_images=[p.filename for p in facts.ignored_parts],
        links_found=[
            LinkInfo(host=link.host, kind=link.kind.value, citation=link.citation)
            for link in facts.links
        ],
        email_body=(
            EmailBodyInfo(
                document_id=body.document_ref, subject=body.subject, characters=len(body.text)
            )
            if body is not None and body.text.strip()
            else None
        ),
        no_files=no_files,
        no_files_citation="intake:no_files" if no_files else None,
    )
