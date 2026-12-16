"""SPEC-37: every correct document identified (supporting documents, joins, photo sets, new
fields). Pages are built here in the layout of the dry-run templates, watermarked (rule 13);
the scripted fake model answers every model call (rule 5)."""

from __future__ import annotations

import io
import logging
from typing import Any
from uuid import UUID

import pymupdf
import pytest
from lanyard_contracts.common import DocumentType as T
from lanyard_contracts.common import SupportingKind as K
from lanyard_contracts.documents import (
    AwardStatus,
    CheckOutcome,
    EmergencyContactData,
    FieldStatus,
    NicData,
    NicSides,
    OfferContractData,
    SupportingDocumentData,
)
from lanyard_read_document import FileSource
from lanyard_read_document.classify import PageClass, PageLabel, join_photos, split
from lanyard_read_document.classify import classify_text_page as classify
from lanyard_read_document.pages import Page
from lanyard_read_document.reader import machine_kind
from PIL import Image, ImageDraw
from read_testkit import (
    CONTEXT_LK,
    FILE_ID,
    Responder,
    classification,
    found,
    make_reader,
    missing,
    reading,
)

MARK = "SPECIMEN \u2013 SYNTHETIC"
PDF = "application/pdf"

# ------------------------------------------------------------------------------ the H1 pages

COVER_LETTER = f"""{MARK}
Ishara Fernando
No. 18/3, Lauries Road, Bambalapitiya, Colombo 04
10 December 2026
Talent Acquisition Team
Harbour Health (Private) Limited
Dear Hiring Team,
Data Analyst (Contractor), Head Office, Colombo 03
Thank you for offering me the Data Analyst contract with Harbour Health, starting on 4 January 2027.
As requested by TalentBridge, I enclose my CV with my onboarding documents.
I completed my studies in Statistics at the University of Colombo and my provisional certificate
and the Registrar's letter are enclosed.
Yours sincerely,
Ishara Fernando
{MARK}
Page 1 of 1"""

CV_1 = f"""{MARK}
Ishara Fernando
Data Analyst
linkedin.com/in/ishara-fernando-example
Profile
Data analyst with almost four years of experience.
Key skills
SQL, Python and Power BI
Experience
Data Analyst, Kelani Insight Analytics (Pvt) Ltd, Colombo
March 2023 to Present
Education
BSc (Hons) in Statistics, University of Colombo
{MARK}
Page 1 of 2"""

CV_2 = f"""Certifications
Microsoft Certified: Power BI Data Analyst Associate (2024)
Projects
Dengue cases dashboard (volunteer, 2024)
Languages
Sinhala (native) · English (fluent)
References
Available on request.
{MARK}
Page 2 of 2"""

PROVISIONAL = f"""PROVISIONAL CERTIFICATE
University of Colombo
Certificate No: CMB/PROV/2026/STA/0187
This is to certify that
ISHARA NADEESHA FERNANDO
having satisfied the examiners and fulfilled all the conditions laid down by the Senate,
was admitted to the Degree of
Bachelor of Science Honours in Statistics
with effect from 30 September 2026.
Vice-Chancellor Registrar
Note: This provisional certificate is issued pending the award of the degree certificate.
{MARK}
Page 1 of 1"""

REGISTRAR = f"""University of Colombo
Office of the Registrar · College House, Colombo 03
Date: 2 November 2026
TO WHOM IT MAY CONCERN
CONFIRMATION OF COMPLETION OF DEGREE
ISHARA NADEESHA FERNANDO · Registration No. CMB/2022/35234
This is to confirm that the above-named student has completed all the requirements for the Degree
of Bachelor of Science Honours in Statistics, with effect from 30 September 2026.
The degree certificate will be awarded at the next General Convocation of the University,
expected to be held in March 2027.
Registrar
{MARK}
Page 1 of 1"""

TRANSCRIPT_1 = f"""University of Colombo
Office of the Registrar · Examinations Branch
ACADEMIC TRANSCRIPT
Name
ISHARA NADEESHA FERNANDO
Programme
Bachelor of Science Honours in Statistics
Course units completed
Code
Course unit
Credits
Grade
STA1101 Introduction to Probability 3 C+
{MARK}
Page 1 of 2"""

TRANSCRIPT_2 = f"""Summary
Total credits counted for GPA
75
Final grade point average (GPA)
3.42
Senior Assistant Registrar, Examinations
{MARK}
University of Colombo · Academic transcript · ISHARA NADEESHA FERNANDO
Page 2 of 2"""


def contract_page(number: int, *, initials: str = "INF") -> str:
    head = (
        "Harbour Health (Private) Limited\nAgreement Ref: HH-CA-2026-2160\n"
        "CONTRACTOR AGREEMENT\nThis Agreement is made on 10 December 2026\n"
        "The Contractor shall start on the start date.\n"
        if number == 1
        else f"{number}. Further terms\n{number}.1 The Contractor shall keep records of work.\n"
    )
    footer = f"Harbour Health (Private) Limited · Confidential\nPage {number} of 6\nInitials:\n"
    return head + f"{MARK}\n" + footer + initials


def pdf(pages: list[str]) -> bytes:
    """A PDF with one text page per item, drawn line by line."""
    with pymupdf.open() as document:  # type: ignore[no-untyped-call]
        for item in pages:
            page = document.new_page(width=595, height=842)
            for index, line in enumerate(item.splitlines()):
                page.insert_text((40, 40 + index * 14), line, fontsize=9)
        data: bytes = document.tobytes()
    return data


def photo(text: str = MARK, *, size: tuple[int, int] = (900, 1200)) -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).text((40, 40), text, fill="black")
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90)
    return out.getvalue()


def _classes(texts: list[str]) -> list[PageClass]:
    return [classify(Page(number=n, text=t)) for n, t in enumerate(texts, start=1)]


# ----------------------------------------------------------------------- inside one file


def test_the_merged_h1_pdf_splits_into_every_document_with_none_unknown() -> None:
    texts = [
        COVER_LETTER,
        CV_1,
        CV_2,
        PROVISIONAL,
        REGISTRAR,
        TRANSCRIPT_1,
        TRANSCRIPT_2,
        *(contract_page(n) for n in range(1, 7)),
    ]
    classes = _classes(texts)
    # Page 4 of the real pack is the NIC image, read by the vision model.
    nic = PageClass(4, T.NIC, 0.9, "model")
    classes = [*classes[:3], nic, *(replace_page(c, c.page + 1) for c in classes[3:])]
    groups = split(classes)
    shown = [(g.document_type, g.kind, g.pages) for g in groups]
    assert shown == [
        (T.SUPPORTING_DOCUMENT, K.COVER_LETTER, [1]),
        (T.SUPPORTING_DOCUMENT, K.CV, [2, 3]),
        (T.NIC, None, [4]),
        (T.DEGREE_CERTIFICATE, None, [5]),
        (T.DEGREE_CERTIFICATE, None, [6]),
        (T.SUPPORTING_DOCUMENT, K.ACADEMIC_TRANSCRIPT, [7, 8]),
        (T.OFFER_CONTRACT, None, [9, 10, 11, 12, 13, 14]),
    ]
    assert all(g.document_type is not T.UNKNOWN for g in groups)


def replace_page(page: PageClass, number: int) -> PageClass:
    from dataclasses import replace

    return replace(page, page=number)


async def test_the_merged_pdf_reads_end_to_end_with_an_unhelpful_file_name() -> None:
    """Content decides the type; the file name never does (Review additions)."""
    data = pdf([COVER_LETTER, CV_1, CV_2, PROVISIONAL, REGISTRAR, TRANSCRIPT_1, TRANSCRIPT_2])
    holder: dict[str, Any] = {"holder_name": found("Ishara Fernando")}
    responder = Responder(
        readings={
            T.SUPPORTING_DOCUMENT: [
                reading(T.SUPPORTING_DOCUMENT, **holder),
                reading(T.SUPPORTING_DOCUMENT, **holder),
                reading(
                    T.SUPPORTING_DOCUMENT,
                    holder_name=found("ISHARA NADEESHA FERNANDO", page=6),
                ),
            ],
            T.DEGREE_CERTIFICATE: [
                reading(
                    T.DEGREE_CERTIFICATE,
                    holder_name=found("ISHARA NADEESHA FERNANDO", page=4),
                    university=found("University of Colombo", page=4),
                    award_status=found("provisional", "PROVISIONAL CERTIFICATE", page=4),
                ),
                reading(
                    T.DEGREE_CERTIFICATE,
                    holder_name=found("ISHARA NADEESHA FERNANDO", page=5),
                    degree=found("Bachelor of Science Honours in Statistics", page=5),
                    university=found("University of Colombo", page=5),
                    award_status=found(
                        "completion_letter", "CONFIRMATION OF COMPLETION OF DEGREE", page=5
                    ),
                    final_certificate_expected=found("March 2027", page=5),
                ),
            ],
        }
    )
    reader, _ = make_reader(responder)
    result = await reader.read_file(FileSource(FILE_ID, "scan0001.pdf", PDF, data), CONTEXT_LK)
    kinds = [
        (d.document_type, getattr(d.extraction.data, "kind", None), d.extraction.pages)
        for d in result.documents
    ]
    assert kinds == [
        (T.SUPPORTING_DOCUMENT, K.COVER_LETTER, [1]),
        (T.SUPPORTING_DOCUMENT, K.CV, [2, 3]),
        (T.DEGREE_CERTIFICATE, None, [4]),
        (T.DEGREE_CERTIFICATE, None, [5]),
        (T.SUPPORTING_DOCUMENT, K.ACADEMIC_TRANSCRIPT, [6, 7]),
    ]
    assert not any(n.code.value == "UNKNOWN_DOCUMENT" for n in result.all_notes)
    letter = result.documents[3].extraction.data
    assert letter.document_type is T.DEGREE_CERTIFICATE
    assert letter.award_status.value is AwardStatus.COMPLETION_LETTER
    checks = {c.check: c.outcome for c in letter.award_status.checks}
    assert checks == {
        "completion_letter": CheckOutcome.PASS,
        "completion_letter_issuer": CheckOutcome.PASS,
    }
    cover = result.documents[0].extraction.data
    assert isinstance(cover, SupportingDocumentData) and cover.label is None


def test_an_untitled_page_sharing_the_running_footer_joins_the_page_before() -> None:
    footer = "University of Colombo · Academic transcript · ISHARA NADEESHA FERNANDO"
    body = "\n".join(f"STA{n}101 Course unit {n} 3 B+" for n in range(1, 6))
    first = f"ACADEMIC TRANSCRIPT\nCourse units completed\nCredits\nGrade\n{body}\n{footer}"
    second = f"Summary of results\n{body}\nSenior Assistant Registrar\n{footer}"
    other = f"Summary of results\n{body}\nSenior Assistant Registrar\nSomething else entirely here"
    assert [g.pages for g in split(_classes([first, second]))] == [[1, 2]]
    assert [g.pages for g in split(_classes([first, other]))] == [[1], [2]]


@pytest.mark.parametrize(
    ("second_label", "joins"),
    [("Page 2 of 2", True), ("Page 3 of 2", False), ("Page 1 of 2", False), ("Page 2 of 3", False)],
)
def test_page_labels_join_only_the_next_page_of_the_same_total(
    second_label: str, joins: bool
) -> None:
    first = f"{CV_1}"
    second = f"Languages\nSinhala (native)\n{second_label}"
    pages = [g.pages for g in split(_classes([first, second]))]
    assert pages == ([[1, 2]] if joins else [[1], [2]])


def test_a_page_number_that_goes_backwards_never_joins() -> None:
    texts = [contract_page(1), contract_page(2), contract_page(3).replace("Page 3", "Page 2")]
    assert [g.pages for g in split(_classes(texts))] == [[1, 2], [3]]


def test_a_page_after_one_labelled_last_starts_a_new_document() -> None:
    texts = [COVER_LETTER, "Some untitled notes\nwithout any label at all\n(continued)"]
    assert [g.pages for g in split(_classes(texts))] == [[1], [2]]


# --------------------------------------------------------------------------- narrow kinds

BILL = f"""{MARK}
Kelani Power Distribution (Private) Limited
ELECTRICITY BILL
Account No 4402 1187 33
Consumer name I. N. Fernando
Billing period 01 Nov 2026 to 30 Nov 2026
Units consumed 189
Amount due LKR 6,765.00"""

PAYSLIP = f"""{MARK}
Kelani Insight Analytics (Pvt) Ltd
PAYSLIP · November 2026
Employee: Ishara Fernando
Basic salary 250,000.00
EPF 8% 20,000.00
Net pay 230,000.00"""

MEDICAL = f"""{MARK}
Palmyra Lane Medical Centre (Private) Limited
MEDICAL FITNESS CERTIFICATE
Pre-employment medical examination
Name Ishara Nadeesha Fernando
Blood pressure 118/76 mmHg Normal
Fit for employment"""

RECEIPT = f"""{MARK}
Ministry of Crab
Table 12 · 2 guests
Garlic crab 1 kg 9,800.00
Service charge 980.00
Total LKR 10,780.00
Thank you, come again"""

PLAIN_LETTER = f"""{MARK}
Dear Sir,
I am writing to tell you that my address has changed to No. 4, Temple Road, Kandy.
Please update your records.
Yours sincerely,
Ishara Fernando"""

REFERENCE = f"""{MARK}
Department of Statistics, University of Colombo
TO WHOM IT MAY CONCERN
I have known Ishara Fernando for four years as her lecturer and project supervisor.
I recommend her without reservation for any analytical role.
Yours sincerely,
Dr. K. Silva"""

SERVICE = f"""{MARK}
Lakmini Retail (Private) Limited
Ref: HR/SL/2023/118
TO WHOM IT MAY CONCERN
SERVICE LETTER
ISHARA NADEESHA FERNANDO (NIC No. 199864203127)
This is to certify that the above-named person was employed by Lakmini Retail (Private) Limited
as shown below.
Designation(s) MIS Executive
Date of joining 01 June 2021
Date of leaving 28 February 2023
Yours faithfully,"""


@pytest.mark.parametrize("text", [BILL, PAYSLIP, MEDICAL, RECEIPT, PLAIN_LETTER])
def test_pages_outside_the_closed_list_stay_unknown(text: str) -> None:
    page = classify(Page(number=1, text=text))
    assert page.document_type is T.UNKNOWN and page.kind is None


@pytest.mark.parametrize(
    ("text", "kind"), [(REFERENCE, K.REFERENCE_LETTER), (SERVICE, K.SERVICE_LETTER)]
)
def test_reference_and_service_letters_get_their_kinds(text: str, kind: K) -> None:
    page = classify(Page(number=1, text=text))
    assert (page.document_type, page.kind) == (T.SUPPORTING_DOCUMENT, kind)


def test_a_cv_that_names_its_degree_is_a_cv_not_a_degree() -> None:
    text = (
        f"{MARK}\nSanduni Wijeratne\nData Analyst\nProfile\nAnalyst with three years.\n"
        "Key skills\nSQL\nExperience\nAnalyst, 2023 to present\nEducation\n"
        "Bachelor of Science Honours in Statistics, University of Specimen Studies"
    )
    page = classify(Page(number=1, text=text))
    assert (page.document_type, page.kind) == (T.SUPPORTING_DOCUMENT, K.CV)


def test_the_reader_never_sets_other() -> None:
    with pytest.raises(ValueError, match="other"):
        machine_kind(K.OTHER)
    with pytest.raises(ValueError, match="other"):
        PageClass(1, T.SUPPORTING_DOCUMENT, 0.9, "model", kind=K.OTHER)
    assert machine_kind(K.CV) is K.CV


# ------------------------------------------------------------------------------ photo sets

POLICE_PHOTO = UUID("4417aaaa-0000-4000-8000-000000004417")
FORM_PAGE_1 = UUID("4419aaaa-0000-4000-8000-000000004419")
FORM_PAGE_2 = UUID("4420aaaa-0000-4000-8000-000000004420")


def _photo(file_id: UUID, name: str) -> FileSource:
    return FileSource(file_id, name, "image/jpeg", photo())


def _labelled(
    document_type: str,
    *,
    page: tuple[int, int] | None = None,
    form: str | None = None,
    holder: str | None = "ISHARA NADEESHA FERNANDO",
) -> dict[str, Any]:
    answer = classification(document_type)
    answer.update(
        page_number=page[0] if page else None,
        page_total=page[1] if page else None,
        form_reference=form,
        holder_name=holder,
    )
    return answer


def _form_reading() -> dict[str, Any]:
    return reading(
        T.EMERGENCY_CONTACT,
        name=found("SUNIL FERNANDO"),
        relationship=found("Father"),
        phone=found("+94 77 000 0000"),
        form_reference=found("TB-F-03"),
        agreed_to_be_named=found("yes", "Yes"),
        signed=found("yes", "Signature: Ishara Fernando", page=3),
        signed_date=found("2026-12-12", "12/12/2026", page=3),
    )


def _police_reading() -> dict[str, Any]:
    return reading(
        T.POLICE_CLEARANCE,
        full_name=found("ISHARA NADEESHA FERNANDO"),
        result=found("no_record", "No criminal record"),
    )


async def test_the_h1_photos_give_a_police_clearance_and_one_form_across_two_photos() -> None:
    responder = Responder(
        classifications=[
            _labelled("police_clearance"),
            _labelled("emergency_contact", page=(1, 2), form="Form TB-F-03"),
            _labelled("unknown", page=(2, 2), form="TB-F-03"),
        ],
        readings={
            T.POLICE_CLEARANCE: [_police_reading()],
            T.EMERGENCY_CONTACT: [_form_reading()],
        },
    )
    reader, _ = make_reader(responder)
    sources = [
        _photo(POLICE_PHOTO, "IMG_4417.HEIC"),
        _photo(FORM_PAGE_1, "IMG_4419.HEIC"),
        _photo(FORM_PAGE_2, "IMG_4420.HEIC"),
    ]
    result = await reader.read_photo_set(sources, CONTEXT_LK)
    assert result.file_ids == (POLICE_PHOTO, FORM_PAGE_1, FORM_PAGE_2)
    police, form = result.documents
    assert police.document_type is T.POLICE_CLEARANCE
    assert police.extraction.file_id == POLICE_PHOTO and police.extraction.parts == []
    assert form.document_type is T.EMERGENCY_CONTACT
    assert [(p.file_id, p.pages) for p in form.extraction.parts] == [
        (FORM_PAGE_1, [1]),
        (FORM_PAGE_2, [1]),
    ]
    assert form.extraction.file_id == FORM_PAGE_1 and form.extraction.pages == [1]
    data = form.extraction.data
    assert isinstance(data, EmergencyContactData)
    assert data.signed.value is True and data.signed.evidence is not None
    assert (data.signed.evidence.file_id, data.signed.evidence.page) == (str(FORM_PAGE_2), 1)
    assert data.name.evidence is not None and data.name.evidence.file_id == str(FORM_PAGE_1)
    assert not result.needs_review
    # One classification per photo, one reading per document.
    assert responder.purposes().count("classify") == 3
    assert responder.purposes().count("emergency_contact") == 1


async def test_a_photo_read_alone_keeps_its_document_id() -> None:
    def responder() -> Responder:
        return Responder(
            classifications=[_labelled("police_clearance"), _labelled("passport")],
            readings={T.POLICE_CLEARANCE: [_police_reading()], T.PASSPORT: [reading(T.PASSPORT)]},
        )

    reader, _ = make_reader(responder())
    alone = await reader.read_file(_photo(POLICE_PHOTO, "IMG_4417.HEIC"), CONTEXT_LK)
    reader, _ = make_reader(responder())
    together = await reader.read_photo_set(
        [_photo(POLICE_PHOTO, "IMG_4417.HEIC"), _photo(FORM_PAGE_1, "IMG_4418.HEIC")], CONTEXT_LK
    )
    assert alone.documents[0].extraction.document_id == together.documents[0].extraction.document_id
    # Two photos of different documents stay separate.
    assert [d.document_type for d in together.documents] == [T.POLICE_CLEARANCE, T.PASSPORT]
    assert all(not d.extraction.parts for d in together.documents)


def _photo_class(
    number: int,
    document_type: T,
    *,
    label: tuple[int, int] | None = None,
    form: str | None = None,
    holder: str | None = None,
) -> PageClass:
    return PageClass(
        number,
        document_type,
        0.9 if document_type is not T.UNKNOWN else 0.0,
        "model",
        label=PageLabel(*label) if label else None,
        form_reference=form,
        holder_name=holder,
    )


def _never_conflict(a: str, b: str) -> bool:
    return a.split()[-1] != b.split()[-1]


def test_photos_join_only_on_their_labels_never_because_they_are_adjacent() -> None:
    no_labels = [_photo_class(1, T.EMERGENCY_CONTACT), _photo_class(2, T.UNKNOWN)]
    assert [g.pages for g in join_photos(no_labels)] == [[1], [2]]
    # The labels decide the order, whatever the file order.
    reversed_files = [
        _photo_class(1, T.UNKNOWN, label=(2, 2), form="TBF03"),
        _photo_class(2, T.EMERGENCY_CONTACT, label=(1, 2), form="TBF03"),
    ]
    groups = join_photos(reversed_files)
    assert [(g.document_type, g.pages) for g in groups] == [(T.EMERGENCY_CONTACT, [2, 1])]


def test_a_page_two_photo_with_another_name_stays_separate() -> None:
    classes = [
        _photo_class(1, T.EMERGENCY_CONTACT, label=(1, 2), form="TBF03", holder="Ishara Fernando"),
        _photo_class(2, T.UNKNOWN, label=(2, 2), form="TBF03", holder="Kasun Perera"),
    ]
    assert [g.pages for g in join_photos(classes, conflict=_never_conflict)] == [[1], [2]]


def test_a_page_two_photo_with_another_form_reference_stays_separate() -> None:
    classes = [
        _photo_class(1, T.EMERGENCY_CONTACT, label=(1, 2), form="TBF03"),
        _photo_class(2, T.UNKNOWN, label=(2, 2), form="KPF011"),
    ]
    assert [g.pages for g in join_photos(classes)] == [[1], [2]]


def test_a_label_alone_joins_only_when_one_document_waits_for_that_page() -> None:
    lonely = [
        _photo_class(1, T.EMERGENCY_CONTACT, label=(1, 2)),
        _photo_class(2, T.UNKNOWN, label=(2, 2)),
    ]
    assert [g.pages for g in join_photos(lonely)] == [[1, 2]]
    two_waiting = [
        _photo_class(1, T.EMERGENCY_CONTACT, label=(1, 2)),
        _photo_class(2, T.BACKGROUND_CHECK_CONSENT, label=(1, 2)),
        _photo_class(3, T.UNKNOWN, label=(2, 2)),
    ]
    assert [g.pages for g in join_photos(two_waiting)] == [[1], [2], [3]]


async def test_the_reader_logs_no_personal_data(caplog: pytest.LogCaptureFixture) -> None:
    """Rule 12: the reader's log lines name types and note codes, never values."""
    responder = Responder(
        classifications=[
            _labelled("police_clearance"),
            _labelled("emergency_contact", page=(1, 2), form="TB-F-03"),
            _labelled("unknown", page=(2, 2), form="TB-F-03"),
        ],
        readings={
            T.POLICE_CLEARANCE: [_police_reading()],
            T.EMERGENCY_CONTACT: [_form_reading()],
        },
    )
    reader, _ = make_reader(responder)
    with caplog.at_level(logging.DEBUG, logger="lanyard_read_document"):
        await reader.read_photo_set(
            [
                _photo(POLICE_PHOTO, "IMG_4417.HEIC"),
                _photo(FORM_PAGE_1, "IMG_4419.HEIC"),
                _photo(FORM_PAGE_2, "IMG_4420.HEIC"),
            ],
            CONTEXT_LK,
        )
    logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for value in ("FERNANDO", "Fernando", "+94 77", "2026-12-12", "12/12/2026"):
        assert value not in logged


# ---------------------------------------------------------------------------- new fields


async def _read_nic(**given: dict[str, Any]) -> NicData:
    fields: dict[str, Any] = dict(given)
    responder = Responder(
        classifications=[classification("nic")],
        readings={T.NIC: [reading(T.NIC, full_name=found("ISHARA NADEESHA FERNANDO"), **fields)]},
    )
    reader, _ = make_reader(responder)
    result = await reader.read_file(_photo(FILE_ID, "nic.jpg"), CONTEXT_LK)
    data = result.documents[0].extraction.data
    assert isinstance(data, NicData)
    return data


async def test_both_sides_with_the_back_fields_found_is_accepted() -> None:
    data = await _read_nic(
        sides_shown=found("both", "ADDRESS"),
        address=found("No. 18/3, Lauries Road, Colombo 04"),
        issue_date=found("2016-05-21", "21/05/2016"),
    )
    assert data.sides_shown.value is NicSides.BOTH
    assert [c.outcome for c in data.sides_shown.checks] == [CheckOutcome.PASS]
    assert data.sides_shown.confidence > 0.9


async def test_both_sides_without_any_back_field_is_capped_low() -> None:
    data = await _read_nic(sides_shown=found("both", "ADDRESS"))
    assert data.sides_shown.value is NicSides.BOTH
    assert [c.outcome for c in data.sides_shown.checks] == [CheckOutcome.FAIL]
    assert data.sides_shown.confidence <= 0.3


async def _read_contract(texts: list[str], **given: dict[str, Any]) -> OfferContractData:
    fields: dict[str, Any] = dict(given)
    responder = Responder(readings={T.OFFER_CONTRACT: [reading(T.OFFER_CONTRACT, **fields)]})
    reader, _ = make_reader(responder)
    result = await reader.read_file(
        FileSource(FILE_ID, "agreement.pdf", PDF, pdf(list(texts))), CONTEXT_LK
    )
    assert [d.document_type for d in result.documents] == [T.OFFER_CONTRACT]
    data = result.documents[0].extraction.data
    assert isinstance(data, OfferContractData)
    return data


async def test_six_initialled_pages_give_initialled_every_page() -> None:
    data = await _read_contract(
        [contract_page(n) for n in range(1, 7)],
        pages_initialled=found("6", "INF", page=1),
        pages_total=found("6", "Page 6 of 6", page=6),
    )
    assert data.initialled_every_page.status is FieldStatus.FOUND
    assert data.initialled_every_page.value is True
    assert [c.outcome for c in data.pages_initialled.checks] == [CheckOutcome.PASS]


async def test_one_missing_initials_mark_makes_it_false() -> None:
    texts = [contract_page(n, initials="INF" if n != 4 else "") for n in range(1, 7)]
    # The model counted right: five of six.
    data = await _read_contract(
        texts,
        pages_initialled=found("5", "INF", page=1),
        pages_total=found("6", "Page 6 of 6", page=6),
    )
    assert data.initialled_every_page.value is False
    assert [c.outcome for c in data.pages_initialled.checks] == [CheckOutcome.PASS]
    # The model said six, code counted five: the count fails and is capped low.
    data = await _read_contract(
        texts,
        pages_initialled=found("6", "INF", page=1),
        pages_total=found("6", "Page 6 of 6", page=6),
    )
    assert [c.outcome for c in data.pages_initialled.checks] == [CheckOutcome.FAIL]
    assert data.initialled_every_page.value is False
    assert data.initialled_every_page.confidence <= 0.3


async def test_a_signature_without_evidence_is_not_found() -> None:
    responder = Responder(
        classifications=[_labelled("emergency_contact", form="TB-F-03")],
        readings={
            T.EMERGENCY_CONTACT: [
                reading(
                    T.EMERGENCY_CONTACT,
                    name=found("SUNIL FERNANDO"),
                    signed={**found("yes"), "quote": None},
                )
            ]
        },
    )
    reader, _ = make_reader(responder)
    result = await reader.read_file(_photo(FILE_ID, "form.jpg"), CONTEXT_LK)
    data = result.documents[0].extraction.data
    assert isinstance(data, EmergencyContactData)
    assert data.signed.status is FieldStatus.NOT_FOUND and data.signed.value is None
    assert data.agreed_to_be_named.status is FieldStatus.NOT_FOUND
    assert missing()["status"] == "not_found"
