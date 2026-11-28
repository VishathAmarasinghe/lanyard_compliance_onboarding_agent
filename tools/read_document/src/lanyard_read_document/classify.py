"""The content-based classifier and page splitting (SPEC-11 commit 1, R11-1, architecture §11).

Text pages are classified by code: each document type has weighted signals (its title, issuer,
number formats, machine-readable lines), a signal in the page's first lines counts one and a half
times, and a page is placed only when the best type scores at least `MIN_SCORE` and beats the
runner-up by `MIN_MARGIN`. Anything less is `unknown`: never forced into a schema. Photos and
scans have no text, so the vision model classifies them (see `reader`), under the same rule that
a low-confidence answer is `unknown`.

The file name never decides the type. When it suggests one type and the content shows another,
the content wins and the mismatch is noted on the case.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from lanyard_contracts.common import DocumentType

from lanyard_read_document.pages import Page
from lanyard_read_document.script import Script, dominant_script

MIN_SCORE = 3.0
MIN_MARGIN = 1.5
TITLE_BONUS = 1.5
MIN_MODEL_CONFIDENCE = 0.6
BODY_MIN_SCORE = 3.0

T = DocumentType


@dataclass(frozen=True)
class Signal:
    name: str
    pattern: re.Pattern[str]
    weight: float
    title: bool = False


def _s(name: str, pattern: str, weight: float, *, title: bool = False) -> Signal:
    return Signal(name, re.compile(pattern, re.IGNORECASE | re.MULTILINE), weight, title)


SIGNALS: dict[DocumentType, tuple[Signal, ...]] = {
    T.PASSPORT: (
        _s("title", r"\bpassport\b", 2.0, title=True),
        _s("mrz", r"^\s*P[A-Z<][A-Z<]{3}[A-Z<]{20,}\s*$", 4.0),
        _s("number_label", r"passport\s*(no|number|#)", 1.0),
        _s("expiry_label", r"date of expiry|expiry date|date d'expiration", 0.5),
        _s("nationality_label", r"\bnationality\b", 0.5),
    ),
    T.NIC: (
        _s(
            "title",
            r"national identity card|ජාතික|"
            r"தேசிய",
            3.0,
            title=True,
        ),
        _s("issuer", r"registration of persons", 2.0),
        _s("number", r"\b(\d{9}[VX]|\d{12})\b", 1.0),
        _s("label", r"identity card|\bnic\s*(no|number)", 1.0),
    ),
    T.BRP: (
        _s("title", r"residence permit", 3.0, title=True),
        _s("biometric", r"\bbiometric\b", 1.0),
        _s("mrz", r"^\s*IR[A-Z<]GBR", 3.0),
        _s("leave", r"leave to remain|indefinite leave|limited leave", 1.0),
    ),
    T.SHARE_CODE_RESULT: (
        _s(
            "title",
            r"right to work (check|profile|result)"
            r"|check (a job applicant's|someone's) right to work",
            3.0,
            title=True,
        ),
        _s("permission", r"(allowed|can|permission) to work|work in the uk", 1.5),
        _s("checked", r"date of check|checked on|date checked", 1.5),
        _s("share_code", r"share code", 0.5),
        _s("reference", r"reference (number|no)", 0.5),
    ),
    T.RIGHT_TO_WORK_EVIDENCE: (
        _s("share_code", r"share code", 2.0),
        _s("code", r"\bW[A-Z0-9]{2}[\s-]?[A-Z0-9]{3}[\s-]?[A-Z0-9]{3}\b", 1.5),
        _s("rtw", r"right to work", 0.5),
    ),
    T.DEGREE_CERTIFICATE: (
        _s("title", r"\b(bachelor|master|doctor) of\b|\bdegree of\b", 2.5, title=True),
        _s("degree", r"\bdegree\b", 1.0),
        _s("university", r"\buniversity\b", 1.0),
        _s("conferred", r"\b(conferred|awarded|admitted to)\b", 1.5),
        _s("officers", r"\b(senate|faculty|vice[- ]chancellor|registrar)\b", 0.5),
    ),
    T.POLICE_CLEARANCE: (
        _s("title", r"police clearance", 3.5, title=True),
        _s("issuer", r"inspector general of police|police headquarters", 2.0),
        _s("record", r"criminal record", 1.0),
    ),
    T.SIGNED_NDA: (
        _s("title", r"non[- ]disclosure|confidentiality agreement", 3.5, title=True),
        _s("confidential", r"confidential information", 1.5),
        _s("nda", r"\bNDA\b", 1.0),
    ),
    T.BACKGROUND_CHECK_CONSENT: (
        _s(
            "title",
            r"background[- ]check consent|consent (to|for) (a )?background",
            3.5,
            title=True,
        ),
        _s("background", r"background (check|screening|verification)", 1.5),
        _s("consent", r"\bconsent\b", 1.0),
        _s("authorise", r"\bauthori[sz]e\b", 0.5),
    ),
    T.BANK_DETAILS: (
        _s(
            "title",
            r"bank (confirmation|details|letter)|confirmation of (bank )?account",
            1.5,
            title=True,
        ),
        _s("account", r"account (number|no\b)|a/c (no|number)", 2.0),
        _s("bank", r"\bbank\b", 1.0),
        _s("branch", r"\bbranch\b", 1.0),
        _s("holder", r"account (holder|name)", 1.0),
    ),
    T.OFFER_CONTRACT: (
        _s(
            "title",
            r"employment contract|contract of employment|offer of employment|offer letter|"
            r"letter of offer|letter of appointment|service agreement|contractor agreement",
            3.0,
            title=True,
        ),
        _s("start", r"start date|commencement date|commence (employment|work)|starting on", 1.5),
        _s("pay", r"\b(salary|remuneration|day rate|compensation|monthly fee)\b", 1.0),
        _s("role", r"\b(position|job title|designation|role)\b", 0.5),
        _s("signature", r"signed and accepted|accepted and agreed|signature", 0.5),
    ),
    T.EMERGENCY_CONTACT: (
        _s("title", r"emergency contact", 3.5, title=True),
        _s("relationship", r"\brelationship\b", 1.0),
        # How people write it in an email: "In an emergency please call my wife, ..., +94 ...".
        # Only with a phone number on the same line, so a contract clause does not match.
        _s(
            "phrase",
            r"\b(?:in (?:an |case of (?:an )?)?emergency|next of kin)\b"
            r"[^\n]{0,80}?\+?\d[\d ()-]{6,}",
            3.0,
        ),
    ),
}

BODY_TYPES = (T.RIGHT_TO_WORK_EVIDENCE, T.BANK_DETAILS, T.EMERGENCY_CONTACT)

# Types that can run over several pages; consecutive pages of one of these are one document.
MULTI_PAGE = frozenset(
    {
        T.OFFER_CONTRACT,
        T.SIGNED_NDA,
        T.BACKGROUND_CHECK_CONSENT,
        T.BANK_DETAILS,
        T.SHARE_CODE_RESULT,
        T.EMERGENCY_CONTACT,
    }
)

_CONTINUATION = re.compile(
    r"\bpage\s+([2-9]|\d{2,})\s*(of|/)\s*\d+|\(continued\)|\bcontinued from\b", re.IGNORECASE
)

_FILENAME_HINTS: tuple[tuple[DocumentType, re.Pattern[str]], ...] = (
    (T.PASSPORT, re.compile(r"passport")),
    (T.NIC, re.compile(r"(^|[^a-z])nic([^a-z]|$)|national[ _-]?id|identity[ _-]?card")),
    (T.BRP, re.compile(r"(^|[^a-z])brp([^a-z]|$)|residence[ _-]?permit")),
    (T.DEGREE_CERTIFICATE, re.compile(r"degree|diploma|transcript")),
    (T.OFFER_CONTRACT, re.compile(r"contract|offer|appointment")),
    (T.BANK_DETAILS, re.compile(r"bank")),
    (T.POLICE_CLEARANCE, re.compile(r"police|clearance")),
    (T.SIGNED_NDA, re.compile(r"(^|[^a-z])nda([^a-z]|$)|non[ _-]?disclosure")),
    (T.BACKGROUND_CHECK_CONSENT, re.compile(r"consent")),
    (T.SHARE_CODE_RESULT, re.compile(r"share[ _-]?code|right[ _-]?to[ _-]?work|(^|[^a-z])rtw")),
)


@dataclass(frozen=True)
class PageClass:
    """The classification of one page."""

    page: int
    document_type: DocumentType
    confidence: float
    method: str  # "rules" or "model"
    signals: tuple[str, ...] = ()
    titled: bool = False
    continuation: bool = False
    script: Script = Script.LATIN
    handwritten: bool = False
    summary: str | None = None


@dataclass
class DocumentGroup:
    """Consecutive pages that make up one document."""

    document_type: DocumentType
    pages: list[int] = field(default_factory=list)
    classes: list[PageClass] = field(default_factory=list)

    @property
    def confidence(self) -> float:
        return min(c.confidence for c in self.classes)


def score(text: str, top: str, document_type: DocumentType) -> tuple[float, list[str], bool]:
    """The type's score on a text, the signals that matched, and whether its title is on top."""
    total, matched, titled = 0.0, [], False
    for signal in SIGNALS[document_type]:
        if not signal.pattern.search(text):
            continue
        weight = signal.weight
        if signal.title and signal.pattern.search(top):
            weight *= TITLE_BONUS
            titled = True
        total += weight
        matched.append(f"{document_type.value}.{signal.name}")
    return total, matched, titled


def classify_text_page(page: Page) -> PageClass:
    """Classify a page by its text; `unknown` unless one type clearly wins."""
    script = dominant_script(page.text)
    scored = sorted(
        ((score(page.text, page.top_lines, t), t) for t in SIGNALS),
        key=lambda item: item[0][0],
        reverse=True,
    )
    (best, signals, titled), best_type = scored[0]
    runner_up = scored[1][0][0] if len(scored) > 1 else 0.0
    continuation = bool(_CONTINUATION.search(page.text))
    if best >= MIN_SCORE and best - runner_up >= MIN_MARGIN:
        confidence = round(min(0.95, 0.55 + 0.05 * best + 0.05 * (best - runner_up)), 3)
        return PageClass(
            page=page.number,
            document_type=best_type,
            confidence=confidence,
            method="rules",
            signals=tuple(signals),
            titled=titled,
            continuation=continuation,
            script=script,
        )
    return PageClass(
        page=page.number,
        document_type=T.UNKNOWN,
        confidence=0.0,
        method="rules",
        signals=tuple(signals),
        continuation=continuation,
        script=script,
    )


def classify_body(text: str) -> list[tuple[DocumentType, tuple[str, ...]]]:
    """The pseudo-documents an email body holds (share code, bank details, emergency contact)."""
    found: list[tuple[DocumentType, tuple[str, ...]]] = []
    for document_type in BODY_TYPES:
        total, signals, _ = score(text, "", document_type)
        if total >= BODY_MIN_SCORE:
            found.append((document_type, tuple(signals)))
    return found


def _merges(group: DocumentGroup, page: PageClass) -> bool:
    last = group.classes[-1]
    if page.document_type is T.UNKNOWN:
        # An untitled continuation page ("Page 2 of 2") belongs to the document before it.
        return page.continuation and (
            group.document_type in MULTI_PAGE or group.document_type is T.UNKNOWN
        )
    if page.document_type is not group.document_type or group.document_type not in MULTI_PAGE:
        return False
    return page.continuation or not page.titled or last.document_type is not page.document_type


def split(classes: Sequence[PageClass]) -> list[DocumentGroup]:
    """Group consecutive pages into documents (one PDF holding several documents, PRD C9)."""
    groups: list[DocumentGroup] = []
    for page in classes:
        if groups and _merges(groups[-1], page):
            groups[-1].pages.append(page.page)
            groups[-1].classes.append(page)
        else:
            groups.append(DocumentGroup(page.document_type, [page.page], [page]))
    return groups


def filename_hint(filename: str) -> DocumentType | None:
    """The one type a file name suggests, or None when it suggests none or several."""
    name = filename.lower().rsplit(".", 1)[0]
    hits = {t for t, pattern in _FILENAME_HINTS if pattern.search(name)}
    return hits.pop() if len(hits) == 1 else None
