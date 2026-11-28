"""Page builders for every document type the evaluation set needs (SPEC-23 commit 1, R23-1).

Each builder returns HTML for one page, laid out by `common.html_page` (digital PDF) or
`common.render_card` (a card photographed by `variants`). The act modules keep their own
builders for the demo; these are the general versions, with the person, client, dates and the
"broken" switches (unsigned, expired, too old) as arguments. Every value is fictional.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from lanyard_checks.mrz import format_td3

from data.samples.generator.common import lines
from data.samples.generator.people import Person


def _d(day: date) -> str:
    return day.strftime("%d %B %Y")


def _mrz_html(line1: str, line2: str) -> str:
    return (
        f"<p class='mono'>{line1.replace('<', '&lt;')}</p>"
        f"<p class='mono'>{line2.replace('<', '&lt;')}</p>"
    )


@dataclass(frozen=True)
class Passport:
    """A passport data page: the country it is from and its dates."""

    country_code: str
    country_name: str
    nationality_code: str
    issued: date
    expires: date
    place_of_birth: str = "COLOMBO"


SRI_LANKA_PASSPORT = Passport(
    "LKA", "DEMOCRATIC SOCIALIST REPUBLIC OF SRI LANKA", "LKA", date(2022, 3, 5), date(2032, 3, 5)
)


def passport_html(person: Person, passport: Passport, *, show_nic: bool = True) -> str:
    line1, line2 = format_td3(
        issuing_country=passport.country_code,
        surname=person.surname,
        given_names=person.given_names,
        document_number=person.passport or "",
        nationality=passport.nationality_code,
        birth_date=person.date_of_birth,
        sex=person.sex,
        expiry_date=passport.expires,
        personal_number=(person.nic or "") if show_nic else "",
    )
    pairs = [
        ("Type", "P"),
        ("Country Code", passport.country_code),
        ("Passport No", person.passport or ""),
        ("Surname", person.surname),
        ("Given Names", person.given_names),
        ("Nationality", person.nationality),
        ("Date of Birth", person.date_of_birth.strftime("%d %b %Y").upper()),
        ("Sex", person.sex),
        ("Place of Birth", passport.place_of_birth),
        ("Date of Issue", passport.issued.strftime("%d %b %Y").upper()),
        ("Date of Expiry", passport.expires.strftime("%d %b %Y").upper()),
    ]
    if show_nic and person.nic:
        pairs.append(("National ID No", person.nic))
    return (
        f"<p class='center small'>{passport.country_name}</p>"
        "<h1 class='center'>PASSPORT</h1>" + lines(*pairs) + "<br/>" + _mrz_html(line1, line2)
    )


def degree_html(
    person: Person,
    *,
    university: str = "UNIVERSITY OF MORATUWA",
    country: str = "SRI LANKA",
    degree: str = "Bachelor of Science of Engineering Honours",
    field: str = "Computer Science and Engineering",
    conferred: date = date(2020, 10, 14),
    certificate_no: str = "UOM/2020/CSE/0001",
    provisional: bool = False,
) -> str:
    title = "PROVISIONAL CERTIFICATE" if provisional else ""
    return (
        f"<h1 class='center'>{university}</h1>"
        f"<p class='center'>{country}</p>"
        + (f"<h2 class='center'>{title}</h2>" if title else "")
        + "<br/><p class='center'>This is to certify that</p>"
        f"<h2 class='center'>{person.full_name}</h2>"
        "<p class='center'>having satisfied the examiners, was admitted to the Degree of</p>"
        f"<h2 class='center'>{degree}</h2>"
        f"<p class='center'>in the field of {field}</p>"
        f"<p class='center'>conferred on {_d(conferred)}</p><br/>"
        + lines(("Certificate No", certificate_no))
        + "<br/><p>Vice-Chancellor&#160;&#160;&#160;&#160;&#160;&#160;&#160;&#160; Registrar</p>"
    )


@dataclass(frozen=True)
class Engagement:
    """The placement as a contract or offer states it."""

    client_name: str
    client_address: str
    position: str
    contract_label: str
    start: date
    end: date | None
    location: str
    pay: str
    kind: str = "CONTRACTOR AGREEMENT"


def contract_html(
    person: Person,
    engagement: Engagement,
    *,
    display_name: str | None = None,
    signed: bool = True,
    signed_on: date | None = None,
) -> str:
    name = display_name or person.full_name.title()
    signed_on = signed_on or date(2026, 11, 20)
    pairs = [
        ("Candidate", name),
        ("Position", engagement.position),
        ("Contract type", engagement.contract_label),
        ("Start date", _d(engagement.start)),
    ]
    if engagement.end is not None:
        pairs.append(("End date", _d(engagement.end)))
    pairs += [("Location", engagement.location), ("Pay", engagement.pay)]
    if signed:
        signature = (
            "<p><b>Signed and accepted by the candidate</b></p>"
            f"<p class='sig'>{name}</p>"
            f"<p>Name: {name}</p><p>Date: {_d(signed_on)}</p>"
        )
    else:
        signature = (
            "<p><b>Signed and accepted by the candidate</b></p>"
            "<p>Signature: ______________________________</p>"
            "<p>Name: ______________________________</p><p>Date: ____________</p>"
        )
    return (
        f"<h1>{engagement.kind}</h1>"
        f"<p><b>{engagement.client_name}</b>, {engagement.client_address}</p>"
        f"<p>This agreement is made between {engagement.client_name} (the Client) and the "
        "candidate named below, placed through TalentBridge Staffing.</p>"
        + lines(*pairs)
        + "<h2>Terms</h2>"
        "<p>1. The candidate will provide the services of the position above to the Client.</p>"
        "<p>2. Either party may end this agreement with thirty days' written notice.</p>"
        "<p>3. The candidate keeps the Client's information confidential.</p><br/>" + signature
    )


def bank_html(
    person: Person,
    *,
    holder: str,
    account_number: str,
    bank: str = "Ceylon Specimen Bank PLC",
    branch: str = "Kandy",
    letter_date: date = date(2026, 11, 18),
) -> str:
    del person  # the holder line is how the bank writes the name
    return (
        f"<h1>{bank}</h1>"
        f"<p class='small'>{branch} Branch, 12 Specimen Road, {branch}</p>"
        f"<p class='right'>{_d(letter_date)}</p>"
        "<h2>CONFIRMATION OF BANK ACCOUNT</h2>"
        "<p>To whom it may concern,</p>"
        "<p>We confirm that the following savings account is maintained at this branch.</p>"
        + lines(
            ("Account holder", holder),
            ("Account number", account_number),
            ("Bank", bank),
            ("Branch", branch),
        )
        + "<p>This letter is issued at the request of the account holder.</p><br/>"
        "<p>Branch Manager</p>"
    )


def police_clearance_html(
    person: Person, *, certificate_no: str, issued: date, result: str = "NO CRIMINAL RECORD"
) -> str:
    return (
        "<p class='center small'>SRI LANKA POLICE</p>"
        "<h1 class='center'>POLICE CLEARANCE CERTIFICATE</h1>"
        "<p class='center small'>Police Clearance Division, Specimen Headquarters, Colombo</p><br/>"
        + lines(
            ("Certificate No", certificate_no),
            ("Name", person.full_name),
            ("NIC No", person.nic or ""),
            ("Date of Issue", issued.strftime("%d/%m/%Y")),
            ("Result", result),
        )
        + "<p>This certificate confirms that, according to the records held, the person named "
        "above has no criminal convictions recorded in Sri Lanka.</p><br/>"
        "<p>Deputy Inspector General of Police</p>"
    )


def nda_html(person: Person, *, signed: bool = True, signed_on: date = date(2026, 11, 21)) -> str:
    name = person.full_name.title()
    signature = (
        f"<p class='sig'>{name}</p><p>Name: {name}</p><p>Date: {_d(signed_on)}</p>"
        if signed
        else "<p>Signature: ______________________</p><p>Date: ____________</p>"
    )
    return (
        "<h1>ORBIT TELECOM (PRIVATE) LIMITED</h1>"
        "<h2>NON-DISCLOSURE AGREEMENT</h2>"
        f"<p>This agreement is between Orbit Telecom (Private) Limited and {name}, a "
        "contractor placed through TalentBridge Staffing.</p>"
        "<p>1. The contractor keeps confidential all network plans, customer data and pricing "
        "seen during the engagement.</p>"
        "<p>2. This duty continues for three years after the engagement ends.</p><br/>"
        "<p><b>Signed by the contractor</b></p>" + signature
    )


def consent_html(
    person: Person, *, signed: bool = True, signed_on: date = date(2026, 11, 24)
) -> str:
    name = person.full_name.title()
    signature = (
        f"<p class='sig'>{name}</p><p>Name: {name}</p><p>Date: {_d(signed_on)}</p>"
        if signed
        else "<p>Signature: ______________________</p><p>Date: ____________</p>"
    )
    return (
        "<h1>Northbank Financial</h1>"
        "<h2>BACKGROUND-CHECK CONSENT FORM</h2>"
        f"<p>I, {name}, consent to Northbank Financial and TalentBridge Staffing carrying out "
        "background screening for my placement, including identity, employment history and "
        "education checks.</p>"
        "<p>I understand that screening starts only after this form is signed.</p><br/>" + signature
    )


def emergency_contact_html(person: Person, *, name: str, relationship: str, phone: str) -> str:
    return (
        "<h1>TalentBridge Staffing</h1>"
        "<h2>EMERGENCY CONTACT FORM</h2>"
        + lines(
            ("Candidate", person.full_name.title()),
            ("Emergency contact name", name),
            ("Relationship", relationship),
            ("Telephone", phone),
        )
        + "<p>I confirm the person above has agreed to be contacted in an emergency.</p>"
        f"<p class='sig'>{person.full_name.title()}</p>"
    )


def share_code_html(
    person: Person,
    *,
    share_code: str,
    permission: str,
    expiry: date | None,
    checked_on: date,
    reference: str,
) -> str:
    pairs = [
        ("Name", person.full_name.title()),
        ("Date of birth", person.date_of_birth.strftime("%d %B %Y")),
        ("Share code", share_code),
        ("Permission", permission),
    ]
    if expiry is not None:
        pairs.append(("Permission ends", _d(expiry)))
    pairs += [("Checked on", _d(checked_on)), ("Reference", reference)]
    return (
        "<h1>Right to work check result</h1>"
        "<p class='small'>Specimen of an online right-to-work service result page</p>"
        + lines(*pairs)
        + "<p>The person named above has permission to work in the UK as shown.</p>"
    )


def utility_bill_html(holder: str) -> str:
    return (
        "<h1>Kandy Specimen Electricity Board</h1>"
        "<h2>Monthly Electricity Bill</h2>"
        + lines(
            ("Customer", holder),
            ("Account number", "EB-7712-0934"),
            ("Billing period", "October 2026"),
            ("Units used", "142 kWh"),
            ("Amount due", "LKR 6,180.00"),
            ("Due date", "15 November 2026"),
        )
        + "<p>Please pay at any post office or online.</p>"
    )
