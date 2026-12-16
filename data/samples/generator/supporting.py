"""Supporting documents and a form that runs over two pages (SPEC-37), for the evaluation set.

A candidate's pack often holds more than the required documents: a cover letter, a CV, an
academic transcript, a provisional degree certificate and the Registrar's letter that confirms
the degree. Lanyard files these and never asks for them. The two-page emergency contact form
carries its reference and "Page n of 2" on each page, as the real forms do, so the pages join
when they are photographed one by one. SPECIMEN - SYNTHETIC: every name and number is invented.
"""

from __future__ import annotations

from datetime import date

from data.samples.generator.common import lines
from data.samples.generator.people import Person

UNIVERSITY = "UNIVERSITY OF SPECIMEN STUDIES"
DEGREE = "Bachelor of Science Honours in Statistics"
FORM = "Form TB-F-03"


def _name(person: Person) -> str:
    return person.full_name.title()


def _label(number: int, total: int) -> str:
    return f"<p class='center'>Page {number} of {total}</p>"


def cover_letter_html(person: Person, *, client: str, role: str, start: date) -> str:
    return (
        f"<p>{_name(person)}<br/>No. 18, Specimen Road, Colombo 05</p>"
        "<p>10 December 2026</p>"
        f"<p>Talent Acquisition Team<br/>{client}</p>"
        "<p>Dear Hiring Team,</p>"
        f"<p><b>{role}</b></p>"
        f"<p>Thank you for offering me the {role} contract, starting on "
        f"{start:%-d %B %Y}. As requested by TalentBridge, I enclose my CV with my onboarding "
        "documents, and my provisional certificate with the Registrar's letter.</p>"
        f"<p>Yours sincerely,<br/>{_name(person)}</p>" + _label(1, 1)
    )


def cv_pages_html(person: Person, *, role: str) -> list[str]:
    first = (
        f"<h1>{_name(person)}</h1><p>{role}</p>"
        "<h2>Profile</h2><p>Analyst with three years of experience in reporting.</p>"
        "<h2>Key skills</h2><p>SQL, Python and dashboards</p>"
        "<h2>Experience</h2><p>Analyst, Specimen Insight (Pvt) Ltd, Colombo, 2023 to present</p>"
        f"<h2>Education</h2><p>{DEGREE}, {UNIVERSITY.title()}</p>" + _label(1, 2)
    )
    second = (
        "<h2>Certifications</h2><p>Specimen Data Analyst Associate (2024)</p>"
        "<h2>Languages</h2><p>Sinhala (native), English (fluent)</p>"
        "<h2>References</h2><p>Available on request.</p>" + _label(2, 2)
    )
    return [first, second]


def registrar_letter_html(person: Person, *, completed: date) -> str:
    return (
        f"<h1>{UNIVERSITY}</h1><p>Office of the Registrar</p><p>Date: 2 November 2026</p>"
        "<p>TO WHOM IT MAY CONCERN</p>"
        "<h2>CONFIRMATION OF COMPLETION OF DEGREE</h2>"
        f"<p><b>{person.full_name}</b> · Registration No. USS/2022/35234</p>"
        "<p>This is to confirm that the above-named student has completed all the requirements "
        f"for the Degree of {DEGREE}, with effect from {completed:%-d %B %Y}.</p>"
        "<p>The degree certificate will be awarded at the next General Convocation of the "
        "University, expected to be held in March 2027.</p><p>Registrar</p>" + _label(1, 1)
    )


def transcript_pages_html(person: Person) -> list[str]:
    footer = f"<p>{UNIVERSITY.title()} · Academic transcript · {person.full_name}</p>"
    rows = "".join(f"<p>STA{n}101 · Course unit {n} · 3 credits · B+</p>" for n in range(1, 9))
    first = (
        f"<h1>{UNIVERSITY}</h1><p>Examinations Branch</p><h2>ACADEMIC TRANSCRIPT</h2>"
        + lines(("Name", person.full_name), ("Programme", DEGREE))
        + "<h2>Course units completed</h2>"
        + rows
        + footer
        + _label(1, 2)
    )
    second = (
        "<h2>Summary</h2>"
        + lines(("Total credits counted for GPA", "75"), ("Final grade point average", "3.42"))
        + "<p>Senior Assistant Registrar, Examinations</p>"
        + footer
        + _label(2, 2)
    )
    return [first, second]


def emergency_form_pages_html(
    person: Person, *, name: str, relationship: str, phone: str, signed: date
) -> list[str]:
    head = f"<h1>TalentBridge Staffing</h1><p>{FORM} · Rev. 4 (2026)</p>"
    first = (
        head
        + "<h2>EMERGENCY CONTACT FORM</h2>"
        + "<h3>Section 1 · Candidate</h3>"
        + lines(("Full name", _name(person)), ("Phone", person.phone))
        + "<h3>Section 2 · Emergency contact</h3>"
        + lines(
            ("Name", name),
            ("Relationship", relationship),
            ("Phone", phone),
            ("Has agreed to be named?", "Yes"),
        )
        + _label(1, 2)
    )
    second = (
        head
        + "<h3>Section 3 · Second contact (optional)</h3><p>Not given.</p>"
        + "<h3>Section 4 · Declaration</h3>"
        + "<p>I confirm that the person named has agreed to be contacted in an emergency.</p>"
        + lines(
            ("Signature", f"<i>{_name(person)}</i>"),
            ("Name", _name(person)),
            ("Date", f"{signed:%d/%m/%Y}"),
        )
        + _label(2, 2)
    )
    return [first, second]


__all__ = [
    "cover_letter_html",
    "cv_pages_html",
    "emergency_form_pages_html",
    "registrar_letter_html",
    "transcript_pages_html",
]
