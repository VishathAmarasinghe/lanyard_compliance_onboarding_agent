"""Write the synthetic policies: `uv run python -m data.policies.generate [--check]`.

The policy text lives here once, as numbered sections, and is written as PDF, DOCX or Markdown
(scope A2: a mix of formats). Every document carries the visible watermark (rule 13), a
document control block (version, effective date, type, country, contract types) and numbered
headings, so each clause is its own citable chunk with its section number (SPEC-12 R12-1).

The hard rules are mirrored in `config/clients/*/rules.yaml` and `config/shared/rules.yaml`; the
policy text holds the wording, the exceptions and the acceptable alternatives that retrieval
adds on top of the settings. Output is deterministic: the same code gives the same bytes.
"""

from __future__ import annotations

import argparse
import html
import io
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from data.samples.generator.common import WATERMARK, banner, pdf_bytes

OUT = Path(__file__).resolve().parent
_FIXED = datetime(2026, 11, 27)


@dataclass(frozen=True)
class Section:
    heading: str
    paragraphs: tuple[str, ...] = ()
    bullets: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    path: str  # relative to data/policies, with the format's suffix
    title: str
    version: str
    effective_date: str
    document_type: str
    country: str
    contract_types: str
    intro: str
    sections: tuple[Section, ...] = field(default_factory=tuple)

    @property
    def control(self) -> list[tuple[str, str]]:
        return [
            ("Version", self.version),
            ("Effective date", self.effective_date),
            ("Document type", self.document_type),
            ("Country", self.country),
            ("Contract types", self.contract_types),
        ]


# ------------------------------------------------------------------------------- the policies

AGENCY_STANDARD = Policy(
    path="shared/agency-standard.pdf",
    title="TalentBridge agency onboarding standard",
    version="1.0",
    effective_date="2026-01-01",
    document_type="agency_standard",
    country="any",
    contract_types="any",
    intro=(
        "This standard sets the minimum onboarding requirements TalentBridge applies to every "
        "placement, for every client and in every country."
    ),
    sections=(
        Section(
            "1. Purpose and layering",
            (
                "TalentBridge places candidates with several clients. Each placement is checked "
                "against three layers of rules: this agency standard, the rules of the country "
                "where the candidate works, and the client's own onboarding policy.",
            ),
        ),
        Section(
            "1.1 Layering rule",
            (
                "A stricter layer adds requirements; it never removes one. A client policy or a "
                "country rule may ask for more than this standard, never less. Where two layers "
                "conflict, the stricter requirement applies.",
            ),
        ),
        Section(
            "2. Requirements for every placement",
            ("Every placement needs the four items below before the candidate starts work.",),
        ),
        Section(
            "2.1 Photo identification",
            (
                "A valid photo identity document: a passport, or a national identity card where "
                "the country rules accept one. The name must match the placement record. An "
                "expired document is not accepted.",
            ),
        ),
        Section(
            "2.2 Signed contract",
            (
                "A contract or offer letter signed by the candidate. An unsigned copy does not "
                "satisfy this requirement.",
            ),
        ),
        Section(
            "2.3 Bank details",
            (
                "Bank details for payment: account holder, bank, branch and account number, on a "
                "bank letter or the agency's bank details form. The account holder must be the "
                "candidate.",
            ),
        ),
        Section(
            "2.4 Emergency contact",
            ("The name, relationship and telephone number of one emergency contact.",),
        ),
        Section(
            "3. Records",
            (
                "The compliance team records which document satisfied each requirement and who "
                "checked it. Documents are kept only as long as the client's retention rule "
                "allows.",
            ),
        ),
    ),
)

UK_RIGHT_TO_WORK = Policy(
    path="shared/uk-right-to-work.md",
    title="UK right-to-work guidance summary",
    version="1.0",
    effective_date="2026-01-01",
    document_type="country_rules",
    country="GB",
    contract_types="any",
    intro=(
        "A synthetic summary of UK right-to-work checks for placements in the United Kingdom. "
        "It is not legal advice and does not reproduce official guidance."
    ),
    sections=(
        Section(
            "1. When the check is made",
            (
                "The right-to-work check must be completed before the candidate starts work. A "
                "placement cannot start while the check is outstanding.",
            ),
        ),
        Section(
            "2. Accepted evidence",
            ("Accepted evidence depends on the candidate's status.",),
        ),
        Section(
            "2.1 British and Irish citizens",
            ("A current British or Irish passport is accepted as evidence of the right to work.",),
        ),
        Section(
            "2.2 Biometric residence permits",
            (
                "Biometric residence permits (BRPs) are no longer accepted as proof of the right "
                "to work. A candidate who sends a BRP must be asked for a share code instead.",
            ),
        ),
        Section(
            "2.3 Share code from the online service",
            (
                "Candidates with immigration status prove their right to work with a share code "
                "from the official online right-to-work service. The share code is nine "
                "characters long and is used together with the candidate's date of birth.",
            ),
        ),
        Section(
            "3. Who performs the check",
            (
                "The employer performs the online check and records the result, with the date of "
                "the check and the name of the person who made it. The check cannot be delegated "
                "to software or to the candidate.",
            ),
        ),
    ),
)

SRI_LANKA = Policy(
    path="shared/sri-lanka-requirements.docx",
    title="Sri Lanka onboarding requirements summary",
    version="1.0",
    effective_date="2026-01-01",
    document_type="country_rules",
    country="LK",
    contract_types="any",
    intro="A synthetic summary of identity requirements for placements in Sri Lanka.",
    sections=(
        Section(
            "1. National identity document",
            (
                "Every candidate working in Sri Lanka provides a valid national identity "
                "document: a national identity card (NIC), or a passport.",
            ),
        ),
        Section(
            "1.1 NIC formats",
            (
                "Two NIC formats are in use and both are accepted. The old format has nine digits "
                "followed by the letter V or X. The new format has twelve digits. The NIC number "
                "must be consistent with the candidate's date of birth.",
            ),
        ),
        Section(
            "1.2 Unreadable cards",
            (
                "A card that cannot be read, or one written mainly in Sinhala or Tamil script, is "
                "sent to a person for review rather than accepted or refused automatically.",
            ),
        ),
    ),
)

LUMIO = Policy(
    path="lumio/onboarding-policy.md",
    title="Lumio onboarding policy",
    version="1.0",
    effective_date="2026-01-01",
    document_type="onboarding_policy",
    country="LK",
    contract_types="any",
    intro="Lumio's onboarding policy for candidates TalentBridge places with Lumio.",
    sections=(
        Section(
            "1. Requirements",
            (
                "Lumio requires the TalentBridge agency standard only. Lumio adds no requirements "
                "of its own on top of the agency standard and the Sri Lankan identity rule.",
            ),
        ),
        Section(
            "2. Approval",
            (
                "When every check passes, the placement is approved automatically and the "
                "candidate is marked ready. Lumio does not sign off each placement.",
            ),
        ),
        Section(
            "3. Hand-off",
            ("Ready placements are added to Lumio's onboarding spreadsheet.",),
        ),
    ),
)

ORBIT = Policy(
    path="orbit/onboarding-policy.docx",
    title="Orbit Telecom onboarding policy",
    version="1.0",
    effective_date="2026-01-01",
    document_type="onboarding_policy",
    country="LK",
    contract_types="contractor",
    intro="Orbit Telecom's onboarding policy for contractors placed by TalentBridge.",
    sections=(
        Section(
            "1. Additional requirements",
            ("Orbit requires two items on top of the agency standard.",),
        ),
        Section(
            "1.1 Police clearance",
            (
                "A police clearance certificate issued within the last 6 months before the "
                "contractor's start date. An older certificate is not accepted.",
            ),
        ),
        Section(
            "1.2 Signed Orbit NDA",
            ("The Orbit Telecom non-disclosure agreement, signed by the contractor.",),
        ),
        Section(
            "2. Starting with items pending",
            (
                "A contractor may start with items still pending, provided every outstanding item "
                "arrives by day 14 after the start date. Any item still missing on day 14 is "
                "escalated to the coordinator.",
            ),
        ),
    ),
)

NORTHBANK = Policy(
    path="northbank/onboarding-policy.pdf",
    title="Northbank Financial onboarding policy",
    version="1.0",
    effective_date="2026-01-01",
    document_type="onboarding_policy",
    country="GB",
    contract_types="any",
    intro=(
        "Northbank Financial's onboarding policy for candidates TalentBridge places with "
        "Northbank in the United Kingdom."
    ),
    sections=(
        Section(
            "1. Scope",
            (
                "This policy applies to every placement with Northbank, in addition to the agency "
                "standard and the UK right-to-work rules.",
            ),
        ),
        Section(
            "2. Additional checks",
            ("Northbank requires the checks in this section before any start.",),
        ),
        Section(
            "2.1 Background-check consent",
            (
                "Every candidate signs the Northbank background-check consent form before any "
                "screening starts. Screening without signed consent is not permitted.",
            ),
        ),
        Section(
            "2.2 Degree verification",
            (
                "Where the role requires a degree, the degree is verified with the issuing "
                "university. The coordinator records the verification.",
            ),
        ),
        Section(
            "2.3 Acceptable alternative for a degree",
            (
                "A provisional degree certificate together with a letter from the university "
                "confirming the award is accepted for 30 days from the start date, while the "
                "final certificate is issued. The final certificate must be provided within "
                "those 30 days.",
            ),
        ),
        Section(
            "2.4 Right to work",
            (
                "The UK right-to-work check is completed and recorded before the start date, as "
                "set out in the UK right-to-work guidance.",
            ),
        ),
        Section(
            "3. Sign-off",
            (
                "Every placement is approved by the TalentBridge coordinator first and then signed "
                "off by Northbank HR. No placement is approved automatically.",
            ),
        ),
    ),
)

POLICIES: tuple[Policy, ...] = (
    AGENCY_STANDARD,
    UK_RIGHT_TO_WORK,
    SRI_LANKA,
    LUMIO,
    ORBIT,
    NORTHBANK,
)

# ------------------------------------------------------------------------------- renderers


def to_markdown(policy: Policy) -> bytes:
    lines = [f"# {policy.title}", "", WATERMARK, ""]
    lines += [f"{key}: {value}  " for key, value in policy.control]
    lines += ["", policy.intro, ""]
    for section in policy.sections:
        depth = section.heading.split()[0].rstrip(".").count(".") + 2
        lines += [f"{'#' * depth} {section.heading}", ""]
        lines += [p for paragraph in section.paragraphs for p in (paragraph, "")]
        if section.bullets:
            lines += [f"- {b}" for b in section.bullets] + [""]
    lines += [f"_{WATERMARK}_", ""]
    return "\n".join(lines).encode("utf-8")


_PDF_CSS = """
* { font-family: sans-serif; }
body { font-size: 10.5pt; color: #111111; }
h1 { font-size: 17pt; margin: 0 0 8pt 0; }
h2 { font-size: 13pt; margin: 12pt 0 4pt 0; }
h3 { font-size: 11pt; margin: 8pt 0 3pt 0; }
p { margin: 0 0 6pt 0; }
.control { font-size: 9.5pt; color: #333333; margin: 0; }
"""


def to_pdf(policy: Policy) -> bytes:
    import pymupdf

    parts = [f"<h1>{html.escape(policy.title)}</h1>"]
    parts += [
        f"<p class='control'>{html.escape(key)}: {html.escape(value)}</p>"
        for key, value in policy.control
    ]
    parts.append(f"<p>&nbsp;</p><p>{html.escape(policy.intro)}</p>")
    for section in policy.sections:
        tag = "h3" if "." in section.heading.split()[0].rstrip(".") else "h2"
        parts.append(f"<{tag}>{html.escape(section.heading)}</{tag}>")
        parts += [f"<p>{html.escape(p)}</p>" for p in section.paragraphs]
        if section.bullets:
            parts.append(
                "<ul>" + "".join(f"<li>{html.escape(b)}</li>" for b in section.bullets) + "</ul>"
            )
    story = pymupdf.Story(html="".join(parts), user_css=_PDF_CSS)
    width, height = 595.0, 842.0
    where = pymupdf.Rect(56, 48, width - 56, height - 48)
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    more = True
    while more:
        device = writer.begin_page(pymupdf.Rect(0, 0, width, height))
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
    writer.close()
    with pymupdf.open(stream=buffer.getvalue(), filetype="pdf") as document:
        for page in document:
            banner(page)
        return pdf_bytes(document, title=policy.title)


def to_docx(policy: Policy) -> bytes:
    import docx

    document = docx.Document()
    header = document.sections[0].header.paragraphs[0]
    header.text = WATERMARK
    document.add_heading(policy.title, level=0)
    document.add_paragraph(WATERMARK)
    for key, value in policy.control:
        document.add_paragraph(f"{key}: {value}")
    document.add_paragraph(policy.intro)
    for section in policy.sections:
        level = 2 if "." in section.heading.split()[0].rstrip(".") else 1
        document.add_heading(section.heading, level=level)
        for paragraph in section.paragraphs:
            document.add_paragraph(paragraph)
        for bullet in section.bullets:
            document.add_paragraph(bullet, style="List Bullet")
    properties = document.core_properties
    properties.title = f"{policy.title} ({WATERMARK})"
    properties.author = "Lanyard policy generator"
    properties.subject = WATERMARK
    properties.created = properties.modified = _FIXED
    properties.last_modified_by = "Lanyard policy generator"
    properties.revision = 1
    raw = io.BytesIO()
    document.save(raw)
    return _stable_zip(raw.getvalue())


def _stable_zip(data: bytes) -> bytes:
    """Rewrite a ZIP with fixed timestamps and order, so the DOCX bytes never change."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as target:
        for name in sorted(source.namelist(), key=lambda n: (n != "[Content_Types].xml", n)):
            info = zipfile.ZipInfo(name, date_time=(2026, 11, 27, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            target.writestr(info, source.read(name))
    return out.getvalue()


RENDERERS = {".md": to_markdown, ".pdf": to_pdf, ".docx": to_docx}


def build() -> dict[str, bytes]:
    return {p.path: RENDERERS[Path(p.path).suffix](p) for p in POLICIES}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m data.policies.generate")
    parser.add_argument("--check", action="store_true", help="exit 1 if any file would change")
    args = parser.parse_args(argv)
    changed = []
    for relative, data in build().items():
        path = OUT / relative
        if path.exists() and path.read_bytes() == data:
            continue
        changed.append(relative)
        if not args.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    for relative in changed:
        print(f"{'would change' if args.check else 'written'}: data/policies/{relative}")
    if not changed:
        print("policies are up to date")
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
