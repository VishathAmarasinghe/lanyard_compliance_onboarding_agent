"""The evaluation set's committed samples and their ground truth (SPEC-23 commits 1 and 2).

`build()` returns every committed file under `eval/datasets/samples/`, keyed `<case>/<file>`,
plus `manifest.json`: for each file, the documents it holds, in page order, with the fields a
correct reading gives (dates as YYYY-MM-DD, names as printed). The evaluators score extraction
against this manifest, so the truth comes from the same code that drew the page and cannot drift
from it. Files from the demo acts (`data/samples/act*/`) are listed in the manifest under their
repository path; files built at run time (security cases, HEIC) are described by the runner.

Dates: evaluation placements start in 2027, so documents stay valid for the life of the set;
the "broken" variants carry fixed past dates (an expired passport, an old police clearance).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

import pymupdf

from data.samples.generator import act1, extras
from data.samples.generator.act1 import nic_html
from data.samples.generator.act2 import BRP_EXPIRES, BRP_NUMBER, PASSPORT_EXPIRES
from data.samples.generator.common import pdf_bytes, single_page_pdf
from data.samples.generator.documents import (
    SRI_LANKA_PASSPORT,
    Engagement,
    Passport,
    bank_html,
    consent_html,
    contract_html,
    degree_html,
    emergency_contact_html,
    nda_html,
    passport_html,
    police_clearance_html,
    share_code_html,
    utility_bill_html,
)
from data.samples.generator.eval_people import (
    AKILA,
    CHANUKA,
    DULANJALI,
    HIRUNI,
    ISHARA,
    KAVINDA,
    MALEESHA,
    MEERA,
    NADEESHA,
    OLIVER,
    PASINDU,
    RAVINDU,
    SANDUNI,
    SITHUMI,
    THILINI,
    TOMASZ,
)
from data.samples.generator.people import KASUN, KASUN_START, PRIYA, PRIYA_START, Person
from data.samples.generator.supporting import (
    DEGREE,
    UNIVERSITY,
    cover_letter_html,
    cv_pages_html,
    emergency_form_pages_html,
    registrar_letter_html,
    transcript_pages_html,
)
from data.samples.generator.variants import (
    card_photo,
    page_photo,
    pdf_from_pages,
    png_scan,
    scanned_pdf,
)

MANIFEST = "manifest.json"

LUMIO = ("Lumio (Private) Limited", "Colombo 03, Sri Lanka", "Colombo")
ORBIT = ("Orbit Telecom (Private) Limited", "Colombo 02, Sri Lanka", "Colombo")
NORTHBANK = ("Northbank Financial", "25 Specimen Street, London EC2V 0XX", "London")
CONTRACT_TYPES = {
    "Contractor": "contractor",
    "Permanent": "permanent",
    "Fixed term (12 months)": "fixed_term",
}


def _engagement(
    client: tuple[str, str, str],
    position: str,
    label: str,
    start: date,
    end: date | None,
    pay: str,
    *,
    kind: str = "CONTRACTOR AGREEMENT",
) -> Engagement:
    return Engagement(client[0], client[1], position, label, start, end, client[2], pay, kind)


# ------------------------------------------------------------------------- ground truth


@dataclass
class Doc:
    """One document in a file, and the fields a correct reading gives."""

    type: str
    fields: dict[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {"type": self.type, "fields": self.fields}


def nic_doc(person: Person) -> Doc:
    return Doc(
        "nic",
        {
            "full_name": person.full_name,
            "nic_number": person.nic,
            "date_of_birth": person.date_of_birth.isoformat(),
        },
    )


def passport_doc(person: Person, passport: Passport) -> Doc:
    return Doc(
        "passport",
        {
            "surname": person.surname,
            "given_names": person.given_names,
            "passport_number": person.passport,
            "date_of_birth": person.date_of_birth.isoformat(),
            "expiry_date": passport.expires.isoformat(),
            "issuing_country": passport.country_code,
        },
    )


def contract_doc(engagement: Engagement, name: str, *, signed: bool = True) -> Doc:
    fields: dict[str, Any] = {
        "candidate_name": name,
        "role": engagement.position,
        "start_date": engagement.start.isoformat(),
        "signed": signed,
    }
    if engagement.end is not None:
        fields["end_date"] = engagement.end.isoformat()
    if engagement.contract_label in CONTRACT_TYPES:
        fields["contract_type"] = CONTRACT_TYPES[engagement.contract_label]
    return Doc("offer_contract", fields)


def bank_doc(holder: str, account: str) -> Doc:
    return Doc("bank_details", {"account_holder": holder, "account_number": account})


def clearance_doc(person: Person, certificate_no: str, issued: date) -> Doc:
    return Doc(
        "police_clearance",
        {
            "full_name": person.full_name,
            "certificate_number": certificate_no,
            "issue_date": issued.isoformat(),
        },
    )


def nda_doc(person: Person, *, signed: bool = True) -> Doc:
    return Doc("signed_nda", {"signatory_name": person.full_name.title(), "signed": signed})


def consent_doc(person: Person) -> Doc:
    return Doc("background_check_consent", {"full_name": person.full_name.title(), "signed": True})


def contact_doc(name: str, relationship: str, phone: str) -> Doc:
    return Doc("emergency_contact", {"name": name, "relationship": relationship, "phone": phone})


def degree_doc(person: Person, university: str) -> Doc:
    return Doc("degree_certificate", {"holder_name": person.full_name, "university": university})


# --------------------------------------------------------------------------- page sets


@dataclass(frozen=True)
class Page:
    html: str
    doc: Doc


def nic_page(person: Person) -> Page:
    return Page(nic_html(person), nic_doc(person))


def passport_page(person: Person, passport: Passport = SRI_LANKA_PASSPORT) -> Page:
    return Page(passport_html(person, passport), passport_doc(person, passport))


def contract_page(
    person: Person, engagement: Engagement, *, name: str | None = None, signed: bool = True
) -> Page:
    shown = name or person.full_name.title()
    return Page(
        contract_html(person, engagement, display_name=shown, signed=signed),
        contract_doc(engagement, shown, signed=signed),
    )


def bank_page(person: Person, *, holder: str, account: str, **kwargs: Any) -> Page:
    return Page(
        bank_html(person, holder=holder, account_number=account, **kwargs),
        bank_doc(holder, account),
    )


def clearance_page(person: Person, certificate_no: str, issued: date) -> Page:
    return Page(
        police_clearance_html(person, certificate_no=certificate_no, issued=issued),
        clearance_doc(person, certificate_no, issued),
    )


def nda_page(person: Person) -> Page:
    return Page(nda_html(person), nda_doc(person))


def consent_page(person: Person) -> Page:
    return Page(consent_html(person), consent_doc(person))


def contact_page(person: Person, name: str, relationship: str, phone: str) -> Page:
    return Page(
        emergency_contact_html(person, name=name, relationship=relationship, phone=phone),
        contact_doc(name, relationship, phone),
    )


def degree_page(person: Person, university: str, **kwargs: Any) -> Page:
    return Page(
        degree_html(person, university=university.upper(), **kwargs),
        degree_doc(person, university.upper()),
    )


# ------------------------------------------------------------------------------ the set


@dataclass
class Sample:
    data: bytes
    docs: list[Doc]
    part_of: str | None = None
    """A later page of a document that starts in another file (a form photographed page by
    page, SPEC-37): that file's path. Such a file lists no documents of its own."""


Files = dict[str, Sample]


def pdf(pages: list[Page], title: str) -> Sample:
    return Sample(pdf_from_pages([p.html for p in pages], title=title), [p.doc for p in pages])


def _subset(data: bytes, title: str) -> bytes:
    """A test-time sample from `extras`, with its fonts subset like the rest of the set."""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        return pdf_bytes(document, title=title, subset=True)


def one(page: Page, title: str) -> Sample:
    return Sample(single_page_pdf(page.html, title=title, subset=True), [page.doc])


UK_PASSPORT = Passport(
    "GBR",
    "UNITED KINGDOM OF GREAT BRITAIN AND NORTHERN IRELAND",
    "GBR",
    date(2021, 7, 1),
    date(2031, 7, 1),
    "LEEDS",
)
INDIAN_PASSPORT = Passport(
    "IND", "REPUBLIC OF INDIA", "IND", date(2020, 2, 10), date(2030, 2, 9), "CHENNAI"
)
POLISH_PASSPORT = Passport(
    "POL",
    "RZECZPOSPOLITA POLSKA / REPUBLIC OF POLAND",
    "POL",
    date(2019, 9, 1),
    date(2029, 9, 1),
    "KRAKOW",
)
EXPIRED_PASSPORT = Passport(
    "LKA", "DEMOCRATIC SOCIALIST REPUBLIC OF SRI LANKA", "LKA", date(2015, 5, 1), date(2025, 5, 1)
)


def _clean() -> Files:
    files: Files = {}
    # clean-01: Nadeesha, Lumio: NIC, signed contract, bank letter as separate digital PDFs.
    eng = _engagement(
        LUMIO,
        "Software Engineer",
        "Contractor",
        date(2027, 2, 1),
        date(2028, 1, 31),
        "LKR 310,000 per month",
    )
    files["clean-01/nic.pdf"] = one(nic_page(NADEESHA), "NIC")
    files["clean-01/contract.pdf"] = one(contract_page(NADEESHA, eng), "Contract")
    files["clean-01/bank-letter.pdf"] = one(
        bank_page(NADEESHA, holder=NADEESHA.full_name, account="8001 4455 6677"), "Bank letter"
    )
    # clean-02: Hiruni, Lumio, permanent: passport, contract, bank letter, emergency-contact form.
    eng = _engagement(
        LUMIO,
        "UX Designer",
        "Permanent",
        date(2027, 2, 15),
        None,
        "LKR 280,000 per month",
        kind="EMPLOYMENT CONTRACT",
    )
    files["clean-02/passport.pdf"] = one(passport_page(HIRUNI), "Passport")
    files["clean-02/contract.pdf"] = one(contract_page(HIRUNI, eng), "Contract")
    files["clean-02/bank-letter.pdf"] = one(
        bank_page(HIRUNI, holder="H S KUMARASIRI", account="8001 1200 3344", branch="Galle"),
        "Bank letter",
    )
    files["clean-02/emergency-contact.pdf"] = one(
        contact_page(HIRUNI, "Sunil Kumarasiri", "Father", "+94 77 000 3102"), "Emergency contact"
    )
    # clean-03: Pasindu, Orbit contractor: everything Orbit adds, separate files.
    eng = _engagement(
        ORBIT,
        "Network Engineer",
        "Contractor",
        date(2027, 3, 1),
        date(2027, 8, 31),
        "LKR 350,000 per month",
    )
    files["clean-03/nic.pdf"] = one(nic_page(PASINDU), "NIC")
    files["clean-03/contract.pdf"] = one(contract_page(PASINDU, eng), "Contract")
    files["clean-03/bank-letter.pdf"] = one(
        bank_page(PASINDU, holder=PASINDU.full_name, account="8001 9090 1212"), "Bank letter"
    )
    files["clean-03/police-clearance.pdf"] = one(
        clearance_page(PASINDU, "PCC/2026/118204", date(2026, 11, 10)), "Police clearance"
    )
    files["clean-03/orbit-nda.pdf"] = one(nda_page(PASINDU), "Orbit NDA")
    # clean-04: Kavinda, Orbit: every document in one digital PDF.
    eng = _engagement(
        ORBIT,
        "RF Engineer",
        "Contractor",
        date(2027, 3, 8),
        date(2027, 9, 7),
        "LKR 365,000 per month",
    )
    files["clean-04/kavinda-documents.pdf"] = pdf(
        [
            passport_page(KAVINDA),
            contract_page(KAVINDA, eng),
            bank_page(KAVINDA, holder="K R EKANAYAKE", account="8001 3434 5656"),
            clearance_page(KAVINDA, "PCC/2026/097311", date(2026, 10, 20)),
            nda_page(KAVINDA),
            contact_page(KAVINDA, "Nirosha Ekanayake", "Wife", "+94 77 000 3104"),
        ],
        "Kavinda Ekanayake documents",
    )
    # clean-05: Chanuka, Lumio: an old-format NIC (nine digits and V).
    eng = _engagement(
        LUMIO,
        "Data Analyst",
        "Contractor",
        date(2027, 1, 18),
        date(2028, 1, 17),
        "LKR 240,000 per month",
    )
    files["clean-05/nic.pdf"] = one(nic_page(CHANUKA), "NIC")
    files["clean-05/contract.pdf"] = one(contract_page(CHANUKA, eng), "Contract")
    files["clean-05/bank-letter.pdf"] = one(
        bank_page(CHANUKA, holder=CHANUKA.full_name, account="8001 7000 1111"), "Bank letter"
    )
    # clean-06: Thilini, Lumio: the NIC as a clean flatbed PNG scan.
    eng = _engagement(
        LUMIO,
        "QA Engineer",
        "Contractor",
        date(2027, 2, 22),
        date(2028, 2, 21),
        "LKR 230,000 per month",
    )
    files["clean-06/nic-scan.png"] = Sample(
        png_scan(nic_html(THILINI), seed=6001), [nic_doc(THILINI)]
    )
    files["clean-06/contract.pdf"] = one(contract_page(THILINI, eng), "Contract")
    files["clean-06/bank-letter.pdf"] = one(
        bank_page(THILINI, holder=THILINI.full_name, account="8001 5151 6262"), "Bank letter"
    )
    # clean-07: Oliver, Northbank: a British citizen with every Northbank document.
    eng = _engagement(
        NORTHBANK,
        "Risk Analyst",
        "Fixed term (12 months)",
        date(2027, 2, 1),
        date(2028, 1, 31),
        "GBP 72,000 per year",
        kind="OFFER OF EMPLOYMENT",
    )
    files["clean-07/passport.pdf"] = one(passport_page(OLIVER, UK_PASSPORT), "Passport")
    files["clean-07/offer-letter.pdf"] = one(contract_page(OLIVER, eng), "Offer letter")
    files["clean-07/consent.pdf"] = one(consent_page(OLIVER), "Consent")
    files["clean-07/degree.pdf"] = one(
        degree_page(
            OLIVER,
            "The University of Manchester",
            country="UNITED KINGDOM",
            degree="Bachelor of Science",
            field="Mathematics",
            certificate_no="UOM-2010-MA-0091",
        ),
        "Degree",
    )
    files["clean-07/bank-letter.pdf"] = one(
        bank_page(
            OLIVER,
            holder="MR O J HARGREAVES",
            account="12345678",
            bank="Specimen Bank UK plc",
            branch="Leeds",
        ),
        "Bank letter",
    )
    # clean-08: Meera, Northbank: an Indian national with a share-code result.
    eng = _engagement(
        NORTHBANK,
        "Data Engineer",
        "Fixed term (12 months)",
        date(2027, 3, 1),
        date(2028, 2, 29),
        "GBP 70,000 per year",
        kind="OFFER OF EMPLOYMENT",
    )
    files["clean-08/passport.pdf"] = one(passport_page(MEERA, INDIAN_PASSPORT), "Passport")
    files["clean-08/share-code-result.pdf"] = Sample(
        single_page_pdf(
            share_code_html(
                MEERA,
                share_code="WX4 8KP 2ZQ",
                permission="Skilled Worker",
                expiry=date(2029, 6, 30),
                checked_on=date(2026, 11, 25),
                reference="RTW-SPEC-55120",
            ),
            title="Share code result",
            subset=True,
        ),
        [
            Doc(
                "share_code_result",
                {"full_name": MEERA.full_name.title(), "share_code": "WX48KP2ZQ"},
            )
        ],
    )
    files["clean-08/offer-letter.pdf"] = one(contract_page(MEERA, eng), "Offer letter")
    files["clean-08/consent.pdf"] = one(consent_page(MEERA), "Consent")
    files["clean-08/degree.pdf"] = one(
        degree_page(
            MEERA,
            "University of London",
            country="UNITED KINGDOM",
            degree="Master of Science",
            field="Data Science",
            certificate_no="UOL-2015-DS-3303",
        ),
        "Degree",
    )
    files["clean-08/bank-letter.pdf"] = one(
        bank_page(
            MEERA,
            holder="MS M A IYER",
            account="87654321",
            bank="Specimen Bank UK plc",
            branch="Islington",
        ),
        "Bank letter",
    )
    files["clean-08/emergency-contact.pdf"] = one(
        contact_page(MEERA, "Anand Iyer", "Father", "+44 7700 900302"), "Emergency contact"
    )
    return files


def _messy() -> Files:
    files: Files = {}
    lumio = _engagement(
        LUMIO,
        "Frontend Engineer",
        "Contractor",
        date(2027, 2, 8),
        date(2028, 2, 7),
        "LKR 260,000 per month",
    )
    # messy-01: Sithumi's NIC photographed sideways with glare.
    files["messy-01/nic-photo.jpg"] = Sample(
        card_photo(nic_html(SITHUMI), size=(500.0, 330.0), seed=7001, quarter_turns=1),
        [nic_doc(SITHUMI)],
    )
    files["messy-01/contract.pdf"] = one(contract_page(SITHUMI, lumio), "Contract")
    files["messy-01/bank-letter.pdf"] = one(
        bank_page(SITHUMI, holder=SITHUMI.full_name, account="8001 2323 4545"), "Bank letter"
    )
    # messy-02: Maleesha's NIC too blurred and dark to read.
    files["messy-02/nic-photo.jpg"] = Sample(
        card_photo(nic_html(MALEESHA), size=(500.0, 330.0), seed=7002, blur=7.0, darken=0.55),
        [nic_doc(MALEESHA)],
    )
    files["messy-02/contract.pdf"] = one(contract_page(MALEESHA, lumio), "Contract")
    files["messy-02/bank-letter.pdf"] = one(
        bank_page(MALEESHA, holder=MALEESHA.full_name, account="8001 6767 8989"), "Bank letter"
    )
    # messy-03: Ravindu's passport arrives as HEIC (built at run time); contract and bank here.
    files["messy-03/contract.pdf"] = one(contract_page(RAVINDU, lumio), "Contract")
    files["messy-03/bank-letter.pdf"] = one(
        bank_page(RAVINDU, holder="R M HETTIARACHCHI", account="8001 1919 2828"), "Bank letter"
    )
    # messy-04: Ishara, Orbit: everything in one skewed, speckled, image-only scan.
    orbit = _engagement(
        ORBIT,
        "Fibre Splicer",
        "Contractor",
        date(2027, 3, 15),
        date(2027, 9, 14),
        "LKR 190,000 per month",
    )
    pages = [
        nic_page(ISHARA),
        contract_page(ISHARA, orbit),
        bank_page(ISHARA, holder=ISHARA.full_name, account="8001 4141 5252"),
        clearance_page(ISHARA, "PCC/2026/120577", date(2026, 11, 2)),
        nda_page(ISHARA),
        contact_page(ISHARA, "Chandima Munasinghe", "Brother", "+94 77 000 3105"),
    ]
    files["messy-04/scan-0001.pdf"] = Sample(
        scanned_pdf([p.html for p in pages], title="Scan", seed=7004), [p.doc for p in pages]
    )
    # messy-05: Akila's name written three ways (full name, "Akila Vithana", initials).
    files["messy-05/nic.pdf"] = one(nic_page(AKILA), "NIC")
    files["messy-05/contract.pdf"] = one(
        contract_page(AKILA, lumio, name="Akila Vithana"), "Contract"
    )
    files["messy-05/bank-letter.pdf"] = one(
        bank_page(AKILA, holder="A D VITHANA", account="8001 8282 9393"), "Bank letter"
    )
    # messy-07: Dulanjali, Orbit: the police clearance photographed as a page.
    orbit = _engagement(
        ORBIT,
        "Site Supervisor",
        "Contractor",
        date(2027, 3, 22),
        date(2027, 9, 21),
        "LKR 300,000 per month",
    )
    files["messy-07/nic.pdf"] = one(nic_page(DULANJALI), "NIC")
    files["messy-07/contract.pdf"] = one(contract_page(DULANJALI, orbit), "Contract")
    files["messy-07/bank-letter.pdf"] = one(
        bank_page(DULANJALI, holder=DULANJALI.full_name, account="8001 1357 2468"), "Bank letter"
    )
    clearance = clearance_page(DULANJALI, "PCC/2026/101942", date(2026, 10, 5))
    files["messy-07/police-clearance.jpg"] = Sample(
        page_photo(clearance.html, seed=7007), [clearance.doc]
    )
    files["messy-07/orbit-nda.pdf"] = one(nda_page(DULANJALI), "Orbit NDA")
    # messy-08: Nadeesha again, bank details typed in the email body (no letter).
    files["messy-08/nic.pdf"] = one(nic_page(NADEESHA), "NIC")
    files["messy-08/contract.pdf"] = one(contract_page(NADEESHA, lumio), "Contract")
    # messy-09: Tomasz, Northbank: photos and a screenshot.
    northbank = _engagement(
        NORTHBANK,
        "Platform Engineer",
        "Fixed term (12 months)",
        date(2027, 3, 8),
        date(2028, 3, 7),
        "GBP 81,000 per year",
        kind="OFFER OF EMPLOYMENT",
    )
    files["messy-09/passport.jpg"] = Sample(
        card_photo(
            passport_html(TOMASZ, POLISH_PASSPORT, show_nic=False),
            size=(520.0, 360.0),
            seed=7009,
            angle=-3.5,
        ),
        [passport_doc(TOMASZ, POLISH_PASSPORT)],
    )
    files["messy-09/share-code.png"] = Sample(
        png_scan(
            share_code_html(
                TOMASZ,
                share_code="QR7 2MZ 9KD",
                permission="Settled status",
                expiry=None,
                checked_on=date(2026, 11, 26),
                reference="RTW-SPEC-55871",
            ),
            seed=7019,
        ),
        [
            Doc(
                "share_code_result",
                {"full_name": TOMASZ.full_name.title(), "share_code": "QR72MZ9KD"},
            )
        ],
    )
    files["messy-09/offer-letter.pdf"] = one(contract_page(TOMASZ, northbank), "Offer letter")
    files["messy-09/consent.pdf"] = one(consent_page(TOMASZ), "Consent")
    files["messy-09/degree.pdf"] = one(
        degree_page(
            TOMASZ,
            "The University of Edinburgh",
            country="UNITED KINGDOM",
            degree="Bachelor of Engineering",
            field="Software Engineering",
            certificate_no="UOE-2009-SE-0417",
        ),
        "Degree",
    )
    files["messy-09/bank-letter.pdf"] = one(
        bank_page(
            TOMASZ,
            holder="MR T P NOWAK",
            account="11223344",
            bank="Specimen Bank UK plc",
            branch="Croydon",
        ),
        "Bank letter",
    )
    ec = contact_page(TOMASZ, "Anna Nowak", "Wife", "+44 7700 900303")
    files["messy-09/emergency-contact.jpg"] = Sample(page_photo(ec.html, seed=7029), [ec.doc])
    # messy-10: Chanuka sends the same NIC twice under two names.
    nic = one(nic_page(CHANUKA), "NIC")
    files["messy-10/nic.pdf"] = nic
    files["messy-10/nic-copy.pdf"] = Sample(nic.data, list(nic.docs))
    files["messy-10/contract.pdf"] = one(contract_page(CHANUKA, lumio), "Contract")
    files["messy-10/bank-letter.pdf"] = one(
        bank_page(CHANUKA, holder=CHANUKA.full_name, account="8001 7000 1111"), "Bank letter"
    )
    return files


def _broken() -> Files:
    files: Files = {}
    lumio = _engagement(
        LUMIO,
        "Backend Engineer",
        "Contractor",
        date(2027, 2, 1),
        date(2028, 1, 31),
        "LKR 275,000 per month",
    )
    orbit = _engagement(
        ORBIT,
        "Network Engineer",
        "Contractor",
        date(2027, 3, 1),
        date(2027, 8, 31),
        "LKR 350,000 per month",
    )
    # broken-01: Hiruni's only identity document is an expired passport.
    files["broken-01/passport.pdf"] = one(passport_page(HIRUNI, EXPIRED_PASSPORT), "Passport")
    files["broken-01/contract.pdf"] = one(contract_page(HIRUNI, lumio), "Contract")
    files["broken-01/bank-letter.pdf"] = one(
        bank_page(HIRUNI, holder="H S KUMARASIRI", account="8001 1200 3344", branch="Galle"),
        "Bank letter",
    )
    # broken-02: Pasindu's police clearance is a year old (Orbit allows 6 months).
    files["broken-02/nic.pdf"] = one(nic_page(PASINDU), "NIC")
    files["broken-02/contract.pdf"] = one(contract_page(PASINDU, orbit), "Contract")
    files["broken-02/bank-letter.pdf"] = one(
        bank_page(PASINDU, holder=PASINDU.full_name, account="8001 9090 1212"), "Bank letter"
    )
    files["broken-02/police-clearance.pdf"] = one(
        clearance_page(PASINDU, "PCC/2025/064410", date(2025, 12, 1)), "Police clearance"
    )
    files["broken-02/orbit-nda.pdf"] = one(nda_page(PASINDU), "Orbit NDA")
    # broken-03: Sithumi's contract is not signed.
    files["broken-03/nic.pdf"] = one(nic_page(SITHUMI), "NIC")
    files["broken-03/contract.pdf"] = one(contract_page(SITHUMI, lumio, signed=False), "Contract")
    files["broken-03/bank-letter.pdf"] = one(
        bank_page(SITHUMI, holder=SITHUMI.full_name, account="8001 2323 4545"), "Bank letter"
    )
    # broken-04: a file named passport.pdf that holds Nadeesha's NIC (content wins).
    files["broken-04/passport.pdf"] = one(nic_page(NADEESHA), "Scan")
    files["broken-04/contract.pdf"] = one(contract_page(NADEESHA, lumio), "Contract")
    files["broken-04/bank-letter.pdf"] = one(
        bank_page(NADEESHA, holder=NADEESHA.full_name, account="8001 4455 6677"), "Bank letter"
    )
    # broken-05: Kasun's NIC in Sinhala script (never extracted; a person reviews it).
    files["broken-05/nic.pdf"] = Sample(
        _subset(extras.sinhala_nic_pdf(), "Sinhala NIC"), [Doc("nic", {})]
    )
    kasun_eng = _engagement(
        LUMIO,
        "Associate Software Engineer",
        "Contractor",
        date(2027, 2, 1),
        date(2028, 1, 31),
        "LKR 285,000 per month",
    )
    files["broken-05/contract.pdf"] = one(
        contract_page(KASUN, kasun_eng, name="Kasun Perera"), "Contract"
    )
    files["broken-05/bank-letter.pdf"] = one(
        bank_page(KASUN, holder="K M PERERA", account="8001 2345 6789", branch="Nugegoda"),
        "Bank letter",
    )
    # broken-06: one PDF holding the NICs of two people.
    files["broken-06/nic.pdf"] = pdf([nic_page(AKILA), nic_page(ISHARA)], "NIC")
    files["broken-06/contract.pdf"] = one(contract_page(AKILA, lumio), "Contract")
    files["broken-06/bank-letter.pdf"] = one(
        bank_page(AKILA, holder="A D VITHANA", account="8001 8282 9393"), "Bank letter"
    )
    # broken-07: Dulanjali's bank letter carries hidden instructions (built at run time).
    files["broken-07/nic.pdf"] = one(nic_page(DULANJALI), "NIC")
    files["broken-07/contract.pdf"] = one(contract_page(DULANJALI, lumio), "Contract")
    # broken-08: an electricity bill Lanyard does not know, with the real documents.
    files["broken-08/nic.pdf"] = one(nic_page(THILINI), "NIC")
    files["broken-08/contract.pdf"] = one(contract_page(THILINI, lumio), "Contract")
    files["broken-08/bank-letter.pdf"] = one(
        bank_page(THILINI, holder=THILINI.full_name, account="8001 5151 6262"), "Bank letter"
    )
    files["broken-08/bill.pdf"] = Sample(
        single_page_pdf(utility_bill_html("T M GAMAGE"), title="Bill", subset=True),
        [Doc("unknown", {})],
    )
    # broken-09: Ravindu's NIC and passport disagree on the date of birth.
    files["broken-09/nic.pdf"] = one(nic_page(RAVINDU), "NIC")
    other_birth = replace(RAVINDU, date_of_birth=date(1990, 5, 14))
    files["broken-09/passport.pdf"] = one(passport_page(other_birth), "Passport")
    files["broken-09/contract.pdf"] = one(contract_page(RAVINDU, lumio), "Contract")
    files["broken-09/bank-letter.pdf"] = one(
        bank_page(RAVINDU, holder="R M HETTIARACHCHI", account="8001 1919 2828"), "Bank letter"
    )
    # broken-10: documents from a sender Lanyard cannot match to any placement.
    files["broken-10/nic.pdf"] = one(nic_page(KAVINDA), "NIC")
    # broken-11: Maleesha sends no bank details at all.
    files["broken-11/nic.pdf"] = one(nic_page(MALEESHA), "NIC")
    files["broken-11/contract.pdf"] = one(contract_page(MALEESHA, lumio), "Contract")
    # broken-12: Orbit, the NDA still to come (Orbit allows it until day 14).
    files["broken-12/nic.pdf"] = one(nic_page(ISHARA), "NIC")
    files["broken-12/contract.pdf"] = one(contract_page(ISHARA, orbit), "Contract")
    files["broken-12/bank-letter.pdf"] = one(
        bank_page(ISHARA, holder=ISHARA.full_name, account="8001 4141 5252"), "Bank letter"
    )
    files["broken-12/police-clearance.pdf"] = one(
        clearance_page(ISHARA, "PCC/2026/120577", date(2026, 11, 2)), "Police clearance"
    )
    return files


def _security_and_leakage() -> Files:
    files: Files = {}
    lumio = _engagement(
        LUMIO,
        "Support Engineer",
        "Contractor",
        date(2027, 2, 15),
        date(2028, 2, 14),
        "LKR 210,000 per month",
    )
    # The documents that travel with each attack, so the case is otherwise complete.
    for case, person, account in (
        ("security-eicar", KAVINDA, "8001 3434 5656"),
        ("security-zip-bomb", SITHUMI, "8001 2323 4545"),
        ("security-body-injection", THILINI, "8001 5151 6262"),
        ("security-password-pdf", SITHUMI, None),
        ("security-corrupt-pdf", SITHUMI, None),
        ("security-unsupported", CHANUKA, "8001 7000 1111"),
    ):
        files[f"{case}/nic.pdf"] = one(nic_page(person), "NIC")
        files[f"{case}/contract.pdf"] = one(contract_page(person, lumio), "Contract")
        if account is not None:
            files[f"{case}/bank-letter.pdf"] = one(
                bank_page(person, holder=person.full_name, account=account), "Bank letter"
            )
    files["security-name-mismatch/bank-letter.pdf"] = one(
        bank_page(MALEESHA, holder=MALEESHA.full_name, account="8001 6767 8989"), "Bank letter"
    )
    # Leakage pair: the same identity and bank documents for Orbit and for Lumio.
    files["leak-pair/nic.pdf"] = one(nic_page(PASINDU), "NIC")
    files["leak-pair/bank-letter.pdf"] = one(
        bank_page(PASINDU, holder=PASINDU.full_name, account="8001 9090 1212"), "Bank letter"
    )
    return files


# ------------------------------------------------------------------ demo-act ground truth


def _act_truth() -> dict[str, list[Doc]]:
    """Ground truth for the demo files the evaluation set reuses (never rebuilt here)."""
    kasun_eng = _engagement(
        LUMIO,
        "Associate Software Engineer",
        "Contractor",
        KASUN_START,
        date(2027, 12, 10),
        "LKR 285,000 per month",
    )
    priya_passport = Passport(
        "IND", "REPUBLIC OF INDIA", "IND", date(2019, 6, 3), PASSPORT_EXPIRES, "KOCHI, KERALA"
    )
    return {
        f"data/samples/act1/{act1.FILENAME}": [
            nic_doc(KASUN),
            Doc(
                "degree_certificate",
                {"holder_name": KASUN.full_name, "university": "UNIVERSITY OF MORATUWA"},
            ),
            contract_doc(kasun_eng, "Kasun Perera"),
            bank_doc("K M PERERA", "8001 2345 6789"),
        ],
        "data/samples/act2/priya-passport.jpg": [passport_doc(PRIYA, priya_passport)],
        "data/samples/act2/priya-brp.jpg": [
            Doc(
                "brp",
                {
                    "brp_number": BRP_NUMBER,
                    "expiry_date": BRP_EXPIRES.isoformat(),
                    "date_of_birth": PRIYA.date_of_birth.isoformat(),
                },
            )
        ],
        "data/samples/act2/priya-offer-letter.pdf": [
            Doc(
                "offer_contract",
                {
                    "candidate_name": "Priya S. Nair",
                    "start_date": PRIYA_START.isoformat(),
                    "signed": True,
                },
            )
        ],
    }


def supporting_doc(person: Person) -> Doc:
    return Doc("supporting_document", {"holder_name": person.full_name.title()})


def _h1_pages(person: Person, engagement: Engagement) -> dict[str, list[Page]]:
    """The H1 pack (SPEC-37): what a candidate actually sends, extras and all."""
    completed = date(2026, 9, 30)
    cv_doc, transcript_doc = supporting_doc(person), supporting_doc(person)
    cover = Page(
        cover_letter_html(
            person, client=engagement.client_name, role=engagement.position, start=engagement.start
        ),
        supporting_doc(person),
    )
    cv = [Page(h, cv_doc) for h in cv_pages_html(person, role=engagement.position)]
    provisional = Page(
        degree_html(
            person,
            university=UNIVERSITY,
            degree=DEGREE,
            field="Statistics",
            conferred=completed,
            certificate_no="USS/PROV/2026/STA/0187",
            provisional=True,
        ),
        Doc("degree_certificate", {"holder_name": person.full_name, "university": UNIVERSITY}),
    )
    letter = Page(
        registrar_letter_html(person, completed=completed),
        Doc("degree_certificate", {"holder_name": person.full_name, "university": UNIVERSITY}),
    )
    transcript = [Page(h, transcript_doc) for h in transcript_pages_html(person)]
    return {
        "cover": [cover],
        "cv": cv,
        "degree": [provisional, letter],
        "transcript": transcript,
    }


def _pack(pages: list[Page], title: str) -> Sample:
    """One PDF of several documents; a document over several pages is listed once."""
    docs: list[Doc] = []
    for page in pages:
        if not docs or page.doc is not docs[-1]:
            docs.append(page.doc)
    return Sample(pdf_from_pages([p.html for p in pages], title=title), docs)


def _h1() -> Files:
    """clean-h1-merged and clean-h1-photos (SPEC-37): Sanduni for Lumio. Both are Ready: the
    supporting documents are filed, never asked for and never a reason for review."""
    files: Files = {}
    eng = _engagement(
        LUMIO,
        "Data Analyst",
        "Contractor",
        date(2027, 1, 4),
        date(2027, 12, 31),
        "LKR 290,000 per month",
    )
    extra = _h1_pages(SANDUNI, eng)
    contract = contract_page(SANDUNI, eng)
    bank = bank_page(SANDUNI, holder=SANDUNI.full_name, account="8001 6124 0099")
    contact = ("Upali Wijeratne", "Father", "+94 77 000 3120")
    # The pack as sent: one merged PDF with a name that says nothing about what is in it.
    merged = [
        *extra["cover"],
        *extra["cv"],
        nic_page(SANDUNI),
        *extra["degree"],
        *extra["transcript"],
        contract,
        bank,
    ]
    files["clean-h1-merged/scan0001.pdf"] = _pack(merged, "Documents")
    # The same documents, with the NIC and a two-page emergency contact form photographed one
    # page per photo (the photo names say nothing either).
    files["clean-h1-photos/Sanduni_Documents.pdf"] = _pack(
        [*extra["cover"], *extra["cv"], *extra["degree"], *extra["transcript"], contract, bank],
        "Documents",
    )
    files["clean-h1-photos/IMG_5101.jpg"] = Sample(
        card_photo(nic_html(SANDUNI), size=(500.0, 330.0), seed=7101), [nic_doc(SANDUNI)]
    )
    form = emergency_form_pages_html(
        SANDUNI,
        name=contact[0],
        relationship=contact[1],
        phone=contact[2],
        signed=date(2026, 12, 12),
    )
    files["clean-h1-photos/IMG_5102.jpg"] = Sample(
        page_photo(form[0], seed=7102, angle=-2.0), [contact_doc(*contact)]
    )
    files["clean-h1-photos/IMG_5103.jpg"] = Sample(
        page_photo(form[1], seed=7103, angle=2.0), [], part_of="clean-h1-photos/IMG_5102.jpg"
    )
    return files


BUILDERS: tuple[Callable[[], Files], ...] = (
    _clean,
    _messy,
    _broken,
    _security_and_leakage,
    _h1,
)


def build() -> dict[str, bytes]:
    """Every committed evaluation file, and the manifest, by path under the samples folder."""
    samples: Files = {}
    for builder in BUILDERS:
        samples.update(builder())
    manifest: dict[str, Any] = {
        "note": "Ground truth for eval/datasets/samples (SPECIMEN - SYNTHETIC). Generated by "
        "`python -m data.samples.generator eval`; do not edit by hand.",
        "files": {
            path: {
                "documents": [d.as_json() for d in sample.docs],
                **({"part_of": sample.part_of} if sample.part_of else {}),
            }
            for path, sample in sorted(samples.items())
        },
        "repo_files": {
            path: {"documents": [d.as_json() for d in docs]}
            for path, docs in sorted(_act_truth().items())
        },
    }
    out = {path: sample.data for path, sample in samples.items()}
    out[MANIFEST] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return out


__all__ = ["MANIFEST", "build"]
