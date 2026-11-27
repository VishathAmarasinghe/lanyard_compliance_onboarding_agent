"""Act 2: Priya's phone photos (passport with a valid MRZ, an old BRP), her offer letter, and her
reply giving a share code.

The photos are rotated and carry glare, so they go to the vision reader with image-quality
hints. The passport prints "NAIR PRIYA SURESH" surname first; the offer says "Priya S. Nair".
"""

from __future__ import annotations

from datetime import date

from lanyard_checks.mrz import format_td1, format_td3

from data.samples.generator.common import (
    WATERMARK,
    lines,
    phone_photo,
    render_card,
    single_page_pdf,
)
from data.samples.generator.people import PRIYA, PRIYA_START, Person

PASSPORT_FILE = "priya-passport.jpg"
BRP_FILE = "priya-brp.jpg"
OFFER_FILE = "priya-offer-letter.pdf"
REPLY_FILE = "priya-reply.txt"

PASSPORT_ISSUED = date(2019, 6, 3)
PASSPORT_EXPIRES = date(2029, 6, 2)
BRP_NUMBER = "ZR1234567"
BRP_EXPIRES = date(2024, 12, 31)
SHARE_CODE_TEXT = "W12 345 678"


def passport_mrz(person: Person = PRIYA) -> tuple[str, str]:
    return format_td3(
        issuing_country="IND",
        surname=person.surname,
        given_names=person.given_names,
        document_number=person.passport or "",
        nationality="IND",
        birth_date=person.date_of_birth,
        sex=person.sex,
        expiry_date=PASSPORT_EXPIRES,
    )


def passport_card_html(person: Person = PRIYA) -> str:
    line1, line2 = passport_mrz(person)
    return (
        "<p class='center'><b>REPUBLIC OF INDIA</b> &#160; PASSPORT</p>"
        + lines(
            ("Type", "P"),
            ("Country Code", "IND"),
            ("Passport No.", person.passport or ""),
            ("Surname", person.surname),
            ("Given Name(s)", person.given_names),
            ("Nationality", person.nationality),
            ("Sex", person.sex),
            ("Date of Birth", person.date_of_birth.strftime("%d/%m/%Y")),
            ("Place of Birth", "KOCHI, KERALA"),
            ("Place of Issue", "LONDON"),
            ("Date of Issue", PASSPORT_ISSUED.strftime("%d/%m/%Y")),
            ("Date of Expiry", PASSPORT_EXPIRES.strftime("%d/%m/%Y")),
        )
        + f"<p class='mono'>{line1.replace('<', '&lt;')}</p>"
        + f"<p class='mono'>{line2.replace('<', '&lt;')}</p>"
    )


def brp_card_html(person: Person = PRIYA) -> str:
    line1, line2, line3 = format_td1(
        document_code="IR",
        issuing_country="GBR",
        document_number=BRP_NUMBER,
        birth_date=person.date_of_birth,
        sex=person.sex,
        expiry_date=BRP_EXPIRES,
        nationality="IND",
        surname=person.surname,
        given_names=person.given_names,
    )
    mrz = "".join(
        f"<p class='mono'>{line.replace('<', '&lt;')}</p>" for line in (line1, line2, line3)
    )
    return (
        "<p class='center'><b>UNITED KINGDOM</b> &#160; RESIDENCE PERMIT</p>"
        + lines(
            ("Name", f"{person.surname} {person.given_names}"),
            ("Card No.", BRP_NUMBER),
            ("Valid until", BRP_EXPIRES.strftime("%d.%m.%y")),
            ("Date of birth", person.date_of_birth.strftime("%d.%m.%Y")),
            ("Nationality", "IND"),
            ("Type of permit", "LEAVE TO REMAIN"),
            ("Remarks", "WORK PERMITTED"),
        )
        + mrz
    )


def passport_photo(*, blur: float = 0.9, seed_offset: int = 0, darken: float = 1.0) -> bytes:
    card = render_card(passport_card_html(), size=(500.0, 352.0))
    return phone_photo(
        card,
        seed=2001 + seed_offset,
        angle=4.0,
        quarter_turns=1,
        glare=(0.62, 0.35, 0.22, 0.75),
        blur=blur,
        darken=darken,
    )


def brp_photo() -> bytes:
    card = render_card(brp_card_html(), size=(430.0, 272.0))
    return phone_photo(card, seed=2002, angle=-6.0, glare=(0.3, 0.6, 0.18, 0.7), blur=0.8)


def offer_html(person: Person = PRIYA, *, start: date = PRIYA_START) -> str:
    return (
        "<h1>Northbank Financial</h1>"
        "<p class='small'>25 Specimen Street, London EC2V 0XX</p>"
        "<p class='right'>23 November 2026</p>"
        "<h2>OFFER OF EMPLOYMENT</h2>"
        "<p>Dear Priya S. Nair,</p>"
        "<p>We are pleased to offer you a fixed-term position with Northbank Financial, "
        "placed through TalentBridge Staffing, on the terms below.</p>"
        + lines(
            ("Candidate", "Priya S. Nair"),
            ("Position", "QA Lead"),
            ("Contract type", "Fixed term (12 months)"),
            ("Start date", start.strftime("%d %B %Y")),
            ("End date", date(start.year + 1, start.month, start.day - 1).strftime("%d %B %Y")),
            ("Location", "London"),
            ("Salary", "GBP 78,000 per year"),
        )
        + "<p>This offer depends on satisfactory right-to-work and background checks.</p><br/>"
        "<p><b>Signed and accepted</b></p>"
        "<p class='sig'>Priya S. Nair</p>"
        "<p>Date: 24 November 2026</p>"
    )


def reply_text() -> str:
    return (
        "Hi Dilini,\n\n"
        f"Thanks for your message. My share code is {SHARE_CODE_TEXT}.\n"
        "I will send the signed consent form tomorrow.\n\n"
        "Best regards,\nPriya\n\n"
        f"-- {PRIYA.full_name.title()} | {PRIYA.phone} ({WATERMARK})\n\n"
        "On Fri, 27 Nov 2026 at 10:02, Dilini Fernando <compliance@example.test> wrote:\n"
        "> Hello Priya, a BRP is no longer accepted as right-to-work evidence.\n"
        "> Please send your share code and the signed background-check consent form.\n"
    )


def build() -> dict[str, bytes]:
    return {
        PASSPORT_FILE: passport_photo(),
        BRP_FILE: brp_photo(),
        OFFER_FILE: single_page_pdf(offer_html(), title="Priya Nair offer letter"),
        REPLY_FILE: reply_text().encode("utf-8"),
    }
