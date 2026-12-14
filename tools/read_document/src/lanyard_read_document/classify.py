"""The content-based classifier and page splitting (SPEC-11 commit 1, R11-1, architecture §11).

Text pages are classified by code: each document type has weighted signals (its title, issuer,
number formats, machine-readable lines), a signal in the page's first lines counts one and a half
times, and a page is placed only when the best type scores at least `MIN_SCORE` and beats the
runner-up by `MIN_MARGIN`. Anything less is `unknown`: never forced into a schema. Photos and
scans have no text, so the vision model classifies them (see `reader`), under the same rule that
a low-confidence answer is `unknown`.

The file name never decides the type. When it suggests one type and the content shows another,
the content wins and the mismatch is noted on the case.

Supporting documents (SPEC-37) are scored the same way, one candidate per kind: a cover letter,
CV, transcript, reference or service letter, or a professional certificate. The list is closed;
anything else stays `unknown`. Some kinds need a signal that proves the kind (`required`): a
letter is a cover letter only when it is about an application, so an ordinary letter is not one.

Pages join into one document only on proof printed on the page (SPEC-37): a page label that
continues the previous page's ("Page 2 of 2" after "Page 1 of 2"), a running header or footer
the two pages share, or, for the types that run over several pages, an untitled page of the
same type. Adjacency alone never joins, a page labelled as a first page never joins, a page
after one labelled as the last never joins, and a label that goes backwards or past its total
("Page 3 of 2") refuses the join.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from lanyard_contracts.common import MACHINE_SUPPORTING_KINDS, DocumentType, SupportingKind

from lanyard_read_document.pages import Page
from lanyard_read_document.script import Script, dominant_script

MIN_SCORE = 3.0
MIN_MARGIN = 1.5
TITLE_BONUS = 1.5
MIN_MODEL_CONFIDENCE = 0.6
BODY_MIN_SCORE = 3.0

T = DocumentType
K = SupportingKind


@dataclass(frozen=True)
class Signal:
    name: str
    pattern: re.Pattern[str]
    weight: float
    title: bool = False
    required: bool = False
    """The candidate scores nothing unless one of its required signals matched."""


def _s(
    name: str, pattern: str, weight: float, *, title: bool = False, required: bool = False
) -> Signal:
    return Signal(name, re.compile(pattern, re.IGNORECASE | re.MULTILINE), weight, title, required)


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
        # A certificate says the degree was conferred, and a Registrar's letter that it was
        # completed: one of the two must be there, so a CV that names its degree is not one.
        _s("conferred", r"\b(conferred|awarded|admitted to)\b", 1.5, required=True),
        _s("officers", r"\b(senate|faculty|vice[- ]chancellor|registrar)\b", 0.5),
        # The Registrar's letter that confirms a completed degree (Harbour 7.2 accepts it with a
        # provisional certificate): degree evidence, not a supporting document.
        _s(
            "completion",
            r"completion of (the )?degree|completed all (of )?the requirements for the degree",
            2.0,
            title=True,
            required=True,
        ),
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

SUPPORTING_SIGNALS: dict[SupportingKind, tuple[Signal, ...]] = {
    K.COVER_LETTER: (
        # About an application: the role, the offer or the application itself.
        _s(
            "application",
            r"\b(?:my |this )?application for\b|\bapply(?:ing)? for (?:the|this)\b"
            r"|\bfor the (?:position|role|post) of\b|\boffer(?:ing|ed)? me\b"
            r"|\bI (?:am|was) (?:delighted|pleased|excited) to (?:accept|apply|join)"
            r"|\bI enclose my (?:CV|curriculum vitae|r[ée]sum[ée])",
            2.0,
            required=True,
        ),
        _s("closing", r"\byours (?:sincerely|faithfully)\b|\bkind regards\b", 1.0),
        _s("salutation", r"^\s*dear (?:hiring|recruit|sir|madam|team|talent|mr|ms|mrs|dr)", 1.0),
        _s("writing", r"\bI am writing\b|\bplease find (?:attached|enclosed)\b|\bI enclose\b", 0.5),
    ),
    K.CV: (
        _s("title", r"\bcurriculum vitae\b|\br[ée]sum[ée]\b", 3.0, title=True),
        _s(
            "experience", r"^\s*(?:work |professional |employment )?(?:experience|history)\s*$", 1.0
        ),
        _s("education", r"^\s*education(?: and qualifications)?\s*$", 1.0),
        _s("skills", r"^\s*(?:key |technical |core )?skills\s*$", 1.0),
        _s("profile", r"^\s*(?:profile|professional summary|career objective|summary)\s*$", 0.5),
        _s("sections", r"^\s*(?:certifications|projects|languages|references|interests)\s*$", 0.5),
        _s("linkedin", r"linkedin\.com/", 0.5),
    ),
    K.ACADEMIC_TRANSCRIPT: (
        _s("title", r"academic transcript|transcript of (?:academic )?records?", 3.5, title=True),
        _s("gpa", r"\bgrade point average\b|\bGPA\b", 1.5),
        _s("credits", r"^\s*credits\s*$|\bcredits? (?:counted|earned|completed)\b", 1.0),
        _s("units", r"\bcourse units?\b|\bmodule code\b|^\s*grade\s*$", 1.0),
    ),
    K.REFERENCE_LETTER: (
        _s(
            "recommend",
            r"\bI (?:highly |strongly |warmly )?recommend\b|\bI have known (?:him|her|them|the)"
            r"|\bletter of (?:reference|recommendation)\b|\bcharacter reference\b",
            2.5,
            required=True,
        ),
        _s("concern", r"to whom it may concern", 1.0),
        _s("closing", r"\byours (?:sincerely|faithfully)\b", 0.5),
    ),
    K.SERVICE_LETTER: (
        _s(
            "employed",
            r"\b(?:was|has been) (?:employed|working) (?:with|at|by|in)\b|\bserved (?:as|at|in)\b"
            r"|\bservice letter\b|\bcertificate of (?:service|employment)\b"
            r"|\bconfirm(?:s|ation)? (?:of )?(?:the )?employment\b",
            2.5,
            required=True,
        ),
        _s(
            "period",
            r"\bfrom \d{1,2}\w* \w+ \d{4} (?:to|until)\b|\bperiod of (?:service|employment)\b",
            1.0,
        ),
        _s("position", r"\b(?:designation|position held|last held the position)\b", 0.5),
        _s("concern", r"to whom it may concern", 0.5),
    ),
    K.PROFESSIONAL_CERTIFICATE: (
        _s(
            "completed",
            r"\bcertificate of (?:completion|achievement|attendance)\b"
            r"|\bhas successfully completed\b|\bsuccessfully completed the\b",
            2.5,
            required=True,
        ),
        _s("course", r"\b(?:course|training|programme|program|workshop)\b", 1.0),
        _s("credential", r"\bcredential (?:id|number)\b|\bcertificate (?:no|number|id)\b", 0.5),
    ),
}
"""The supporting kinds the reader may set; `other` is for people and has no signals."""

if set(SUPPORTING_SIGNALS) != set(MACHINE_SUPPORTING_KINDS):  # pragma: no cover - import guard
    raise RuntimeError("every machine supporting kind needs signals, and `other` none")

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
        T.SUPPORTING_DOCUMENT,
    }
)

_CONTINUATION = re.compile(
    r"\bpage\s+([2-9]|\d{2,})\s*(of|/)\s*\d+|\(continued\)|\bcontinued from\b", re.IGNORECASE
)
_LABEL = re.compile(r"\bpage\s+(\d{1,3})\s*(?:of|/)\s*(\d{1,3})\b", re.IGNORECASE)
_FORM_REFERENCE = re.compile(
    r"\bform\s+(?:no\.?\s*|ref(?:erence)?\.?\s*)?([A-Z]{1,5}-?[A-Z]{0,3}-\d{1,4}[A-Z]?)\b"
    r"|\b([A-Z]{2,5}-F-\d{1,4})\b"
)
_WATERMARK = re.compile(r"specimen|synthetic", re.IGNORECASE)
_EDGE_MIN = 12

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
class PageLabel:
    """A page's own label: "Page 2 of 6"."""

    number: int
    total: int

    @property
    def valid(self) -> bool:
        return 1 <= self.number <= self.total

    @property
    def first(self) -> bool:
        return self.number == 1

    @property
    def last(self) -> bool:
        return self.number == self.total

    def follows(self, before: PageLabel) -> bool:
        """This page comes right after `before` in the same document."""
        return (
            self.valid
            and before.valid
            and (self.total == before.total and self.number == before.number + 1)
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
    kind: SupportingKind | None = None
    """For a supporting document, its kind; never `other` (people only)."""
    label: PageLabel | None = None
    form_reference: str | None = None
    edges: tuple[str, str] | None = None
    """The page's first and last meaningful lines, for running headers (text pages only)."""
    holder_name: str | None = None
    """The person the page is about, as the vision model read it (photos only)."""

    def __post_init__(self) -> None:
        # A stored reading may carry a kind a person chose; the reader's own never is `other`.
        if (
            self.method != "stored"
            and self.kind is not None
            and self.kind not in MACHINE_SUPPORTING_KINDS
        ):
            raise ValueError("the reader never sets the supporting kind 'other'")
        if self.kind is not None and self.document_type is not T.SUPPORTING_DOCUMENT:
            raise ValueError("only a supporting document has a kind")


@dataclass
class DocumentGroup:
    """Pages that make up one document (consecutive in a file, or photos of one upload)."""

    document_type: DocumentType
    pages: list[int] = field(default_factory=list)
    classes: list[PageClass] = field(default_factory=list)
    kind: SupportingKind | None = None

    @property
    def confidence(self) -> float:
        return min(c.confidence for c in self.classes)


Candidate = DocumentType | SupportingKind
"""What a page can be classified as: a document type, or a supporting document's kind."""


def _signals(candidate: Candidate) -> tuple[Signal, ...]:
    if isinstance(candidate, SupportingKind):
        return SUPPORTING_SIGNALS[candidate]
    return SIGNALS[candidate]


def _candidates() -> list[Candidate]:
    return [*SIGNALS, *SUPPORTING_SIGNALS]


def score(text: str, top: str, candidate: Candidate) -> tuple[float, list[str], bool]:
    """A candidate's score on a text, the signals that matched, and whether its title is on top.
    A candidate with required signals scores nothing unless one of them matched."""
    total, matched, titled, proven = 0.0, [], False, False
    signals = _signals(candidate)
    for signal in signals:
        if not signal.pattern.search(text):
            continue
        weight = signal.weight
        if signal.title and signal.pattern.search(top):
            weight *= TITLE_BONUS
            titled = True
        total += weight
        proven = proven or signal.required
        matched.append(f"{candidate.value}.{signal.name}")
    if any(s.required for s in signals) and not proven:
        return 0.0, [], False
    return total, matched, titled


def page_label(text: str) -> PageLabel | None:
    """The page's own "Page k of n", taken from its last occurrence (the footer)."""
    found = list(_LABEL.finditer(text))
    if not found:
        return None
    number, total = (int(g) for g in found[-1].groups())
    return PageLabel(number, total)


def form_reference(text: str) -> str | None:
    """A form's reference printed on the page, such as "TB-F-03", normalised."""
    match = _FORM_REFERENCE.search(text)
    if match is None:
        return None
    return normal_reference(match.group(1) or match.group(2))


def normal_reference(value: str | None) -> str | None:
    """A form reference as joins compare it: "Form TB-F-03", "TB-F-03" and "tb f 03" agree."""
    if not value:
        return None
    text = re.sub(r"^\s*form\s+(?:no\.?|ref(?:erence)?\.?)?\s*", "", value, flags=re.IGNORECASE)
    cleaned = re.sub(r"[^A-Z0-9]", "", text.upper())
    return cleaned or None


def _edge_line(line: str) -> str:
    """A line as a running header compares: page labels, numbers and spacing removed."""
    line = _LABEL.sub(" ", line)
    line = re.sub(r"\d+", " ", line)
    return " ".join(line.casefold().split())


def edge_lines(text: str) -> tuple[str, str] | None:
    """The first and last meaningful lines (no watermark, no bare page label, long enough)."""
    lines = [_edge_line(line) for line in text.splitlines()]
    meaningful = [
        line
        for line, raw in zip(lines, text.splitlines(), strict=True)
        if len(line) >= _EDGE_MIN and not _WATERMARK.search(raw)
    ]
    if not meaningful:
        return None
    return meaningful[0], meaningful[-1]


def classify_text_page(page: Page) -> PageClass:
    """Classify a page by its text; `unknown` unless one candidate clearly wins."""
    script = dominant_script(page.text)
    scored = sorted(
        ((score(page.text, page.top_lines, c), c) for c in _candidates()),
        key=lambda item: item[0][0],
        reverse=True,
    )
    (best, signals, titled), best_candidate = scored[0]
    runner_up = scored[1][0][0] if len(scored) > 1 else 0.0
    continuation = bool(_CONTINUATION.search(page.text))
    layout: dict[str, object] = {
        "label": page_label(page.text),
        "form_reference": form_reference(page.text),
        "edges": edge_lines(page.text),
    }
    if best >= MIN_SCORE and best - runner_up >= MIN_MARGIN:
        confidence = round(min(0.95, 0.55 + 0.05 * best + 0.05 * (best - runner_up)), 3)
        kind = best_candidate if isinstance(best_candidate, SupportingKind) else None
        return PageClass(
            page=page.number,
            document_type=T.SUPPORTING_DOCUMENT if kind is not None else T(best_candidate),
            confidence=confidence,
            method="rules",
            signals=tuple(signals),
            titled=titled,
            continuation=continuation,
            script=script,
            kind=kind,
            **layout,  # type: ignore[arg-type]
        )
    return PageClass(
        page=page.number,
        document_type=T.UNKNOWN,
        confidence=0.0,
        method="rules",
        signals=tuple(signals),
        continuation=continuation,
        script=script,
        **layout,  # type: ignore[arg-type]
    )


def classify_body(text: str) -> list[tuple[DocumentType, tuple[str, ...]]]:
    """The pseudo-documents an email body holds (share code, bank details, emergency contact)."""
    found: list[tuple[DocumentType, tuple[str, ...]]] = []
    for document_type in BODY_TYPES:
        total, signals, _ = score(text, "", document_type)
        if total >= BODY_MIN_SCORE:
            found.append((document_type, tuple(signals)))
    return found


def _same(group: DocumentGroup, page: PageClass) -> bool:
    return page.document_type is group.document_type and page.kind == group.kind


def _shares_edge(last: PageClass, page: PageClass) -> bool:
    """A running header (first line) or footer (last line) both pages print."""
    if last.edges is None or page.edges is None:
        return False
    return last.edges[0] == page.edges[0] or last.edges[1] == page.edges[1]


def _merges(group: DocumentGroup, page: PageClass) -> bool:
    last = group.classes[-1]
    label, before = page.label, last.label
    # A page labelled as a document's first page, or after one labelled as its last, starts a
    # new document; a label past its total ("Page 3 of 2") proves nothing.
    if label is not None and (label.first or not label.valid):
        return False
    if before is not None and before.valid and before.last:
        return False
    if page.form_reference and last.form_reference and page.form_reference != last.form_reference:
        return False
    if label is not None and before is not None and before.valid:
        # Both pages are labelled: only the next page of the same total joins; a label that
        # goes backwards, skips or changes its total refuses the join.
        if not label.follows(before):
            return False
        return page.document_type is T.UNKNOWN or _same(group, page) or not page.titled
    if page.document_type is T.UNKNOWN:
        # An untitled continuation page ("Page 2 of 2", "(continued)") belongs to a document
        # that runs over several pages; a running header proves the same for any document.
        if _shares_edge(last, page):
            return group.document_type is not T.UNKNOWN or page.continuation
        return page.continuation and (
            group.document_type in MULTI_PAGE or group.document_type is T.UNKNOWN
        )
    if not _same(group, page):
        return False
    if group.document_type not in MULTI_PAGE:
        return not page.titled and _shares_edge(last, page)
    return page.continuation or not page.titled or not _same_class(last, page)


def _same_class(last: PageClass, page: PageClass) -> bool:
    return last.document_type is page.document_type and last.kind == page.kind


def split(classes: Sequence[PageClass]) -> list[DocumentGroup]:
    """Group consecutive pages into documents (one PDF holding several documents, PRD C9)."""
    groups: list[DocumentGroup] = []
    for page in classes:
        if groups and _merges(groups[-1], page):
            group = groups[-1]
            group.pages.append(page.page)
            group.classes.append(page)
            if group.document_type is T.UNKNOWN and page.document_type is not T.UNKNOWN:
                # Only a page label joins a typed page to an unknown one ("Page 2 of 6" after
                # "Page 1 of 6"): the label proves one document, and the typed page what it is.
                group.document_type, group.kind = page.document_type, page.kind
        else:
            groups.append(DocumentGroup(page.document_type, [page.page], [page], page.kind))
    return groups


NameConflict = Callable[[str, str], bool]


def join_photos(
    classes: Sequence[PageClass], conflict: NameConflict | None = None
) -> list[DocumentGroup]:
    """Join the photos of one upload into documents (SPEC-37). `classes` holds one page per
    photo, numbered in file order.

    A photo joins another only when its page label continues that photo's label ("Page 2 of 2"
    after "Page 1 of 2") and something else on the pages proves they are one document: the same
    form reference, or the same known type. A label alone may join an unknown page, but only
    when exactly one document is waiting for that page. Photos are never joined because they
    are next to each other; the labels decide the order. A photo whose name conflicts with the
    document it would join stays its own document.
    """
    used: set[int] = set()
    chains: list[list[PageClass]] = []
    for start in classes:
        label = start.label
        if start.page in used or label is None or not label.valid or not label.first:
            continue
        chain = [start]
        used.add(start.page)
        for number in range(2, label.total + 1):
            wanted = PageLabel(number, label.total)
            options = [
                c
                for c in classes
                if c.page not in used and c.label == wanted and _photo_fits(chain, c, conflict)
            ]
            proven = [c for c in options if _proven(chain, c)]
            if len(proven) == 1:
                pick = proven[0]
            elif not proven and len(options) == 1 and options[0].document_type is T.UNKNOWN:
                # Only the label says so: enough when this is the one page that fits, and no
                # other document of the upload is waiting for a page of that number.
                rivals = [
                    c
                    for c in classes
                    if c is not start
                    and c.label is not None
                    and c.label.first
                    and c.label.total == label.total
                ]
                if rivals:
                    break
                pick = options[0]
            else:
                break
            chain.append(pick)
            used.add(pick.page)
        chains.append(chain)
    groups: list[DocumentGroup] = []
    by_first = {chain[0].page: chain for chain in chains}
    for page in classes:
        if page.page in by_first:
            chain = by_first[page.page]
            typed = next((c for c in chain if c.document_type is not T.UNKNOWN), chain[0])
            groups.append(
                DocumentGroup(typed.document_type, [c.page for c in chain], list(chain), typed.kind)
            )
        elif page.page not in used:
            groups.append(DocumentGroup(page.document_type, [page.page], [page], page.kind))
    return groups


def _photo_fits(chain: Sequence[PageClass], page: PageClass, conflict: NameConflict | None) -> bool:
    head = chain[0]
    ref = next((c.form_reference for c in chain if c.form_reference), None)
    if ref and page.form_reference and ref != page.form_reference:
        return False
    known = next((c for c in chain if c.document_type is not T.UNKNOWN), None)
    if (
        known is not None
        and page.document_type is not T.UNKNOWN
        and not (page.document_type is known.document_type and page.kind == known.kind)
    ):
        return False
    name = next((c.holder_name for c in chain if c.holder_name), head.holder_name)
    return not (conflict and name and page.holder_name and conflict(name, page.holder_name))


def _proven(chain: Sequence[PageClass], page: PageClass) -> bool:
    ref = next((c.form_reference for c in chain if c.form_reference), None)
    if ref and page.form_reference == ref:
        return True
    known = next((c for c in chain if c.document_type is not T.UNKNOWN), None)
    return known is not None and page.document_type is known.document_type


def filename_hint(filename: str) -> DocumentType | None:
    """The one type a file name suggests, or None when it suggests none or several."""
    name = filename.lower().rsplit(".", 1)[0]
    hits = {t for t, pattern in _FILENAME_HINTS if pattern.search(name)}
    return hits.pop() if len(hits) == 1 else None
