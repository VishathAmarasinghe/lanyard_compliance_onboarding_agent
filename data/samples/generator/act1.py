"""Act 1: Kasun's one PDF holding his NIC, degree certificate, signed contract and bank letter.

A digital PDF with a text layer, so the reader takes the PDF path (PyMuPDF text and layout)
and every value gets a page, an exact quote and a box. The names vary the way real documents
do: the full name on the NIC and degree, "Kasun Perera" on the contract, initials at the bank.
"""

from __future__ import annotations

from datetime import date

import pymupdf

from data.samples.generator.common import html_page, lines, pdf_bytes
from data.samples.generator.people import KASUN, KASUN_START, Person

FILENAME = "kasun-perera-documents.pdf"


def nic_html(
    person: Person, *, issued: date = date(2016, 3, 15), address: str | None = None
) -> str:
    return (
        "<p class='center small'>DEMOCRATIC SOCIALIST REPUBLIC OF SRI LANKA</p>"
        "<h1 class='center'>NATIONAL IDENTITY CARD</h1>"
        "<p class='center small'>Department for Registration of Persons</p><br/>"
        + lines(
            ("Name", person.full_name),
            ("NIC No", person.nic or ""),
            ("Date of Birth", person.date_of_birth.strftime("%d/%m/%Y")),
            ("Sex", "Male" if person.sex == "M" else "Female"),
            ("Address", address or "No. 42, Temple Road, Nugegoda"),
            ("Date of Issue", issued.strftime("%d/%m/%Y")),
        )
        + "<br/><p class='small'>Commissioner General, Department for Registration of Persons</p>"
    )


def degree_html(person: Person) -> str:
    return (
        "<h1 class='center'>UNIVERSITY OF MORATUWA</h1>"
        "<p class='center'>SRI LANKA</p><br/>"
        "<p class='center'>This is to certify that</p>"
        f"<h2 class='center'>{person.full_name}</h2>"
        "<p class='center'>having satisfied the examiners at the examinations held by the "
        "University, was admitted to the Degree of</p>"
        "<h2 class='center'>Bachelor of Science of Engineering Honours</h2>"
        "<p class='center'>in the field of Computer Science and Engineering</p>"
        "<p class='center'>conferred on 14th October 2020</p><br/>"
        + lines(("Certificate No", "UOM/2020/CSE/0412"))
        + "<br/><p>Vice-Chancellor&#160;&#160;&#160;&#160;&#160;&#160;&#160;&#160; Registrar</p>"
    )


def contract_html(person: Person, *, start: date = KASUN_START) -> str:
    end = date(start.year + 1, start.month, start.day - 1)
    return (
        "<h1>CONTRACTOR AGREEMENT</h1>"
        "<p><b>Lumio (Private) Limited</b>, Colombo 03, Sri Lanka</p>"
        "<p>This agreement is made between Lumio (Private) Limited (the Client) and the "
        "contractor named below, placed through TalentBridge Staffing.</p>"
        + lines(
            ("Contractor", "Kasun Perera"),
            ("NIC No", person.nic or ""),
            ("Position", "Associate Software Engineer"),
            ("Contract type", "Contractor"),
            ("Start date", start.strftime("%d %B %Y")),
            ("End date", end.strftime("%d %B %Y")),
            ("Location", "Colombo"),
            ("Monthly fee", "LKR 285,000 per month"),
        )
        + "<h2>Terms</h2>"
        "<p>1. The Contractor will provide software engineering services to the Client.</p>"
        "<p>2. Either party may end this agreement with thirty days' written notice.</p>"
        "<p>3. The Contractor keeps the Client's information confidential during and after "
        "the engagement.</p><br/>"
        "<p><b>Signed and accepted by the Contractor</b></p>"
        "<p class='sig'>K. Perera</p>"
        "<p>Name: Kasun Perera</p>"
        "<p>Date: 20 November 2026</p>"
    )


def bank_html(person: Person) -> str:
    return (
        "<h1>Ceylon Specimen Bank PLC</h1>"
        "<p class='small'>Nugegoda Branch, 118 High Level Road, Nugegoda</p>"
        "<p class='right'>18 November 2026</p>"
        "<h2>CONFIRMATION OF BANK ACCOUNT</h2>"
        "<p>To whom it may concern,</p>"
        "<p>We confirm that the following savings account is maintained at this branch.</p>"
        + lines(
            ("Account holder", "K M PERERA"),
            ("Account number", "8001 2345 6789"),
            ("Bank", "Ceylon Specimen Bank PLC"),
            ("Branch", "Nugegoda"),
        )
        + "<p>This letter is issued at the request of the account holder.</p><br/>"
        "<p>Branch Manager</p>"
    )


def build(person: Person = KASUN) -> dict[str, bytes]:
    with pymupdf.open() as document:
        html_page(document, nic_html(person))
        html_page(document, degree_html(person))
        html_page(document, contract_html(person))
        html_page(document, bank_html(person))
        return {FILENAME: pdf_bytes(document, title="Kasun Perera documents")}
