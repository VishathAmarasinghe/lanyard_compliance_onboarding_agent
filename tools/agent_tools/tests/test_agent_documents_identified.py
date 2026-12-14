"""SPEC-37 in the agent tools: one read per photo set shared by parallel calls, readings that
show supporting kinds and parts, and the agent's document suggestions checked by code."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from typing import Any

import pytest
from agent_testkit import (
    KASUN_FILE,
    KASUN_FILE_DOC,
    FakeReader,
    extraction,
    kasun_facts,
    kasun_ready_items,
    kasun_ready_reasons,
)
from lanyard_agent_tools import REGISTRY, CaseDocument, RunRecorder
from lanyard_agent_tools.proposal import ProposalInput, checked_suggestions, to_proposed_route
from lanyard_contracts.common import DocumentType, SupportingKind
from lanyard_contracts.documents import DocumentPart, Extraction
from lanyard_tool_registry import ToolContext
from test_agent_tools import _ctx

UPLOAD = uuid.UUID("55555555-5555-4555-8555-555555555555")
POLICE = uuid.UUID("4417aaaa-0000-4000-8000-000000004417")
FORM_1 = uuid.UUID("4419aaaa-0000-4000-8000-000000004419")
FORM_2 = uuid.UUID("4420aaaa-0000-4000-8000-000000004420")


def _photo(file_id: uuid.UUID, name: str, **kw: Any) -> CaseDocument:
    return CaseDocument(
        document_id=uuid.uuid5(uuid.NAMESPACE_URL, f"document:{file_id}"),
        file_id=file_id,
        filename=name,
        true_type="image/jpeg",
        pages=(1,),
        clean_key=f"clean/talentbridge/{name}",
        sha256="c" * 64,
        source="attachment",
        upload_id=UPLOAD,
        **kw,
    )


def _form_across_photos() -> Extraction:
    form = extraction("emergency-contact-two-photos")
    return form.model_copy(
        update={
            "file_id": FORM_1,
            "pages": [1],
            "parts": [
                DocumentPart(file_id=FORM_1, pages=[1]),
                DocumentPart(file_id=FORM_2, pages=[1]),
            ],
        }
    )


def _police() -> Extraction:
    police = extraction("kasun-nic")
    return police.model_copy(update={"file_id": POLICE, "pages": [1], "parts": []})


PHOTOS = (
    _photo(POLICE, "IMG_4417.HEIC"),
    _photo(FORM_1, "IMG_4419.HEIC"),
    _photo(FORM_2, "IMG_4420.HEIC"),
)


def _photo_ctx(**facts_kw: Any) -> ToolContext:
    reader = FakeReader(sets={(POLICE, FORM_1, FORM_2): [_police(), _form_across_photos()]})
    return _ctx(kasun_facts(documents=PHOTOS, **facts_kw), reader=reader)


async def _read(ctx: ToolContext, document: CaseDocument) -> Any:
    return await REGISTRY.call("read_document", {"document_id": str(document.document_id)}, ctx)


async def test_parallel_calls_for_photos_of_one_upload_share_one_read() -> None:
    ctx = _photo_ctx()
    outs = await asyncio.gather(*(_read(ctx, p) for p in PHOTOS))
    reader = ctx.services.reader
    assert isinstance(reader, FakeReader)
    assert reader.set_reads == [(POLICE, FORM_1, FORM_2)] and reader.reads == []
    assert all(len(o.documents) == 2 for o in outs)
    form = next(d for d in outs[0].documents if d.document_type == "emergency_contact")
    assert [(p.file_id, p.pages) for p in form.parts] == [(str(FORM_1), [1]), (str(FORM_2), [1])]
    run = ctx.run
    assert isinstance(run, RunRecorder)
    assert len(run.unique_readings()) == 1
    assert set(run.readings) == {POLICE, FORM_1, FORM_2}
    # Each photo resolves to its own documents: the form belongs to both of its photos.
    assert [e.document_id for e in run.documents_of_file(FORM_2)] == [form_id(run)]
    assert [e.document_id for e in run.documents_of_file(FORM_1)] == [form_id(run)]
    assert [e.file_id for e in run.documents_of_file(POLICE)] == [POLICE]


def form_id(run: RunRecorder) -> uuid.UUID:
    return next(
        d for d, e in run.extractions.items() if e.data.document_type.value == "emergency_contact"
    )


def test_a_typed_read_or_pdf_photo_is_read_alone() -> None:
    facts = kasun_facts(documents=PHOTOS)
    assert facts.photo_set(PHOTOS[1]) == PHOTOS
    typed = replace(PHOTOS[1], type_override=DocumentType.EMERGENCY_CONTACT)
    facts = kasun_facts(documents=(PHOTOS[0], typed, PHOTOS[2]))
    assert facts.photo_set(typed) == (typed,)
    assert facts.photo_set(PHOTOS[0]) == (PHOTOS[0], PHOTOS[2])
    read = kasun_facts(documents=PHOTOS, stored_extractions={POLICE: (_police(),)})
    assert read.photo_set(PHOTOS[1]) == PHOTOS[1:]
    other_upload = replace(PHOTOS[2], upload_id=uuid.uuid4())
    facts = kasun_facts(documents=(PHOTOS[0], PHOTOS[1], other_upload))
    assert facts.photo_set(other_upload) == (other_upload,)


async def test_a_read_that_fails_fails_every_waiting_call() -> None:
    ctx = _photo_ctx()

    async def broken(*_: Any) -> Any:
        await asyncio.sleep(0)
        raise RuntimeError("model down")

    reader = ctx.services.reader
    assert isinstance(reader, FakeReader)
    reader.read_photo_set = broken  # type: ignore[method-assign,assignment]
    outs = await asyncio.gather(*(_read(ctx, p) for p in PHOTOS), return_exceptions=True)
    assert all(isinstance(o, Exception) for o in outs)
    run = ctx.run
    assert isinstance(run, RunRecorder)
    assert run.in_flight == {} and run.readings == {}


# ------------------------------------------------------------------------------ suggestions

BILL = uuid.UUID("b1111111-0000-4000-8000-00000000b111")


def _unknown_bill() -> Extraction:
    return Extraction.model_validate(
        {
            "document_id": str(BILL),
            "file_id": str(KASUN_FILE),
            "pages": [4],
            "data": {"document_type": "unknown"},
        }
    )


async def _read_with_bill() -> ToolContext:
    reader = FakeReader(
        files={
            KASUN_FILE: [
                extraction("kasun-nic"),
                extraction("kasun-contract"),
                extraction("kasun-bank-letter"),
                _unknown_bill(),
            ]
        },
        email=[extraction("emergency-contact-from-email")],
    )
    ctx = _ctx(kasun_facts(), reader=reader)
    await REGISTRY.call("read_document", {"document_id": str(KASUN_FILE_DOC)}, ctx)
    return ctx


def _proposal(*suggestions: dict[str, Any]) -> ProposalInput:
    return ProposalInput.model_validate(
        {
            "route": "needs_review",
            "items": kasun_ready_items(),
            "reasons": kasun_ready_reasons(),
            "document_suggestions": list(suggestions),
        }
    )


def _suggestion(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "document_id": str(BILL),
        "label": "Utility bill, likely proof of address",
        "sensitive": False,
        "reason": "Page 4 shows a meter reading, a billing period and an amount due.",
        "citations": [f"document:{BILL}"],
    }
    return {**base, **kw}


async def test_a_valid_suggestion_is_kept_with_its_label_masked() -> None:
    ctx = await _read_with_bill()
    run = ctx.run
    assert isinstance(run, RunRecorder)
    proposal = _proposal(_suggestion(label="Bill to call on +94 77 318 2264"))
    accepted, refused = checked_suggestions(proposal, run, ctx.services.facts)
    assert refused == []
    assert accepted[0].document_id == BILL and "318" not in accepted[0].label
    kept = to_proposed_route(proposal, run, ctx.services.facts).document_suggestions
    assert [s.document_id for s in kept] == [BILL]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"document_id": str(uuid.uuid4())}, "did not read"),
        ({"citations": ["chunk:agency-2-1"]}, "other than the document"),
        ({"label": "x" * 61}, "over 60"),
        ({"kind": "other"}, "only a person"),
        ({"kind": "payslip"}, "not on the list"),
    ],
)
async def test_an_invalid_suggestion_is_dropped_not_the_proposal(
    change: dict[str, Any], problem: str
) -> None:
    ctx = await _read_with_bill()
    run = ctx.run
    assert isinstance(run, RunRecorder)
    accepted, refused = checked_suggestions(
        _proposal(_suggestion(**change)), run, ctx.services.facts
    )
    assert accepted == [] and any(problem in r for r in refused), refused


async def test_a_suggestion_on_a_known_document_is_dropped() -> None:
    ctx = await _read_with_bill()
    run = ctx.run
    assert isinstance(run, RunRecorder)
    nic = next(d for d, e in run.extractions.items() if e.data.document_type.value == "nic")
    suggestion = _suggestion(document_id=str(nic), citations=[f"document:{nic}"])
    accepted, refused = checked_suggestions(_proposal(suggestion), run, ctx.services.facts)
    assert accepted == [] and "not unknown" in refused[0]


async def test_a_suggestion_with_a_kind_lets_a_person_file_it_in_one_click() -> None:
    ctx = await _read_with_bill()
    run = ctx.run
    assert isinstance(run, RunRecorder)
    accepted, _ = checked_suggestions(
        _proposal(_suggestion(kind="reference_letter", label="Reference letter")),
        run,
        ctx.services.facts,
    )
    assert accepted[0].kind is SupportingKind.REFERENCE_LETTER
