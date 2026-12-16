"""From what the model read to typed contract fields: parse, verify the quote, find its box.

Rules that keep values honest (architecture section 11, PRD C13):

- A field the model calls `found` needs a value and a quote; without both it is `unreadable`.
- On a text page (digital PDF, DOCX, email body) the quote must be on the page. A quote that is
  not there, for a value that is not there either, may be invented: the field is `unreadable`.
  When the value is on the page but the quote is not exact, the field keeps the value with an
  unverified-quote cap.
- The page is corrected when the quote is on another page of the same document; the box comes
  from PyMuPDF's word positions (photos have no box; the viewer falls back to the page).
- A value that does not parse as its type (a date that is not a date) is `unreadable`.
- A presence field (`PRESENCE_FIELDS`: is a part such as an e-signature certificate there?)
  answered `no` is `not_found`, quote or not: an absence has nothing to quote, and calling it
  unreadable sent hand-signed contracts to review (dry run H3, 2026-12-15).
- Bank account numbers are masked before they are stored, in the value and in the quote.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID

from lanyard_checks.dates import DateParseError, ParsedDate, parse_date
from lanyard_contracts.common import ContractType
from lanyard_contracts.documents import (
    AwardStatus,
    ClearanceResult,
    Evidence,
    EvidenceSource,
    FieldStatus,
    NicSides,
    Pay,
    PayPeriod,
    RtwEvidenceKind,
    Sex,
)

from lanyard_read_document.pages import BBox, Page, compact, locate, quote_on_page
from lanyard_read_document.schemas import FieldKind, RawField

_MAX_QUOTE = 2000
MASKED_FIELDS = frozenset({"account_number"})
_UPPER_COMPACT = frozenset(
    {"nic_number", "passport_number", "brp_number", "identity_number", "share_code"}
)
_MRZ_FIELDS = frozenset({"mrz_line_1", "mrz_line_2"})
PRESENCE_FIELDS = frozenset({"esign_certificate"})
"""Yes/no fields that say whether a part is present, so `no` means absent, not unread."""
_NO_WORDS = frozenset({"no", "n", "false", "none", "absent", "not present", "0"})


@dataclass(frozen=True)
class EvidenceScope:
    """Where quotes can be checked: the document's pages, or an email body."""

    file_id: UUID
    pages: Sequence[Page] = ()
    email_body: str | None = None
    text_pages: frozenset[int] = frozenset()  # pages whose text layer the reader saw
    origin: Mapping[int, tuple[UUID, int]] | None = None
    """Where each page really is when a reading spans several photos (SPEC-37): the page
    numbers the model saw run across the set, and evidence points at each photo's own file."""

    @property
    def is_email(self) -> bool:
        return self.email_body is not None

    def page(self, number: int) -> Page | None:
        return next((p for p in self.pages if p.number == number), None)


@dataclass
class ConvertedField:
    """A field ready to become an `ExtractedField`: checks and confidence are added later."""

    name: str
    kind: FieldKind
    status: FieldStatus
    value: Any = None
    evidence: Evidence | None = None
    model_confidence: float = 0.0
    handwritten: bool = False
    quote_verified: bool = True
    parsed_date: ParsedDate | None = None
    raw_value: str | None = None
    notes: list[str] = field(default_factory=list)


def unreadable(name: str, kind: FieldKind, note: str | None = None) -> ConvertedField:
    converted = ConvertedField(name=name, kind=kind, status=FieldStatus.UNREADABLE)
    if note:
        converted.notes.append(note)
    return converted


# ------------------------------------------------------------------------------- value parsing


def _bool(text: str) -> bool:
    word = text.strip().casefold()
    if word in {"yes", "y", "true", "signed", "1"}:
        return True
    if word in {"no", "n", "false", "unsigned", "not signed", "0"}:
        return False
    raise ValueError("not yes or no")


def _sex(text: str) -> Sex:
    word = text.strip().upper()
    mapping = {"M": Sex.M, "MALE": Sex.M, "F": Sex.F, "FEMALE": Sex.F, "X": Sex.X}
    if word in mapping:
        return mapping[word]
    raise ValueError("not a sex marker")


def _contract_type(text: str) -> ContractType:
    word = re.sub(r"[\s_-]+", " ", text.strip().casefold())
    if word in {"contractor", "contract", "independent contractor", "consultant"}:
        return ContractType.CONTRACTOR
    if word in {"fixed term", "fixed term contract", "temporary"}:
        return ContractType.FIXED_TERM
    if word in {"permanent", "permanent full time", "full time permanent"}:
        return ContractType.PERMANENT
    raise ValueError("not a contract type")


def _rtw_kind(text: str) -> RtwEvidenceKind:
    word = re.sub(r"[\s-]+", "_", text.strip().casefold())
    try:
        return RtwEvidenceKind(word)
    except ValueError:
        if "share" in word:
            return RtwEvidenceKind.SHARE_CODE
        if "residence" in word or "brp" in word:
            return RtwEvidenceKind.BRP
        raise


def _clearance(text: str) -> ClearanceResult:
    word = text.strip().casefold().replace("-", "_").replace(" ", "_")
    if word in {"no_record", "no_criminal_record", "clear", "nil"}:
        return ClearanceResult.NO_RECORD
    if word in {"record_found", "record", "convicted"}:
        return ClearanceResult.RECORD_FOUND
    raise ValueError("not a clearance result")


_NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
    )
}


def _int(text: str) -> int:
    """'6', '6 pages', 'six' or 'all 6 pages' as 6."""
    word = text.strip().casefold()
    if match := re.search(r"\d+", word):
        return int(match.group(0))
    for name, number in _NUMBER_WORDS.items():
        if re.search(rf"\b{name}\b", word):
            return number
    raise ValueError("not a whole number")


def _nic_sides(text: str) -> NicSides:
    word = text.strip().casefold()
    if word in {"both", "front and back", "back and front", "both sides"}:
        return NicSides.BOTH
    if word in {"front", "front only", "front side"}:
        return NicSides.FRONT
    if word in {"back", "back only", "back side", "reverse"}:
        return NicSides.BACK
    raise ValueError("not a side of the card")


def _award_status(text: str) -> AwardStatus:
    word = re.sub(r"[\s_-]+", " ", text.strip().casefold())
    if word in {"final", "final certificate", "degree certificate", "awarded"}:
        return AwardStatus.FINAL
    if word in {"provisional", "provisional certificate"}:
        return AwardStatus.PROVISIONAL
    if word in {"completion letter", "registrar's letter", "registrar letter", "letter"}:
        return AwardStatus.COMPLETION_LETTER
    raise ValueError("not an award status")


_CURRENCIES = {"rs": "LKR", "rs.": "LKR", "£": "GBP", "$": "USD", "€": "EUR"}
_PERIODS = {
    "hour": PayPeriod.HOUR,
    "hr": PayPeriod.HOUR,
    "day": PayPeriod.DAY,
    "month": PayPeriod.MONTH,
    "year": PayPeriod.YEAR,
    "annum": PayPeriod.YEAR,
    "annual": PayPeriod.YEAR,
}


def _pay(text: str) -> Pay:
    """'250000 LKR per month', 'LKR 250,000 per month' or '£450 per day'."""
    raw = text.strip()
    amount_match = re.search(r"\d[\d,]*(?:\.\d+)?", raw)
    if amount_match is None:
        raise ValueError("no amount")
    amount = amount_match.group(0).replace(",", "")
    currency = None
    if code := re.search(r"\b([A-Z]{3})\b", raw):
        currency = code.group(1)
    else:
        for symbol, iso in _CURRENCIES.items():
            if symbol in raw.casefold():
                currency = iso
                break
    period = next(
        (p for word, p in _PERIODS.items() if re.search(rf"\b{word}", raw.casefold())), None
    )
    if currency is None or period is None:
        raise ValueError("pay needs a currency and a period")
    return Pay(amount=amount, currency=currency, period=period)


def mask_account(number: str) -> str:
    digits = re.sub(r"\s", "", number)
    if len(digits) <= 4:
        return "*" * len(digits)
    return "*" * (len(digits) - 4) + digits[-4:]


def _normalise_text(name: str, value: str) -> str:
    text = value.strip()
    if name in _UPPER_COMPACT:
        return re.sub(r"[\s-]", "", text).upper()
    if name in _MRZ_FIELDS:
        return re.sub(r"\s", "", text).upper()
    if name in MASKED_FIELDS:
        return mask_account(text)
    return re.sub(r"\s+", " ", text)


def parse_value(
    name: str, kind: FieldKind, text: str, *, country: str | None, today: date
) -> tuple[Any, ParsedDate | None]:
    """The typed value of a field's text; raises ValueError when it does not parse."""
    if kind is FieldKind.TEXT:
        value = _normalise_text(name, text)
        if not value:
            raise ValueError("empty")
        return value, None
    if kind is FieldKind.DATE:
        parsed = parse_date(text, country=country, today=today)
        return parsed.value, parsed
    if kind is FieldKind.BOOL:
        return _bool(text), None
    if kind is FieldKind.SEX:
        return _sex(text), None
    if kind is FieldKind.CONTRACT_TYPE:
        return _contract_type(text), None
    if kind is FieldKind.RTW_KIND:
        return _rtw_kind(text), None
    if kind is FieldKind.CLEARANCE:
        return _clearance(text), None
    if kind is FieldKind.INT:
        return _int(text), None
    if kind is FieldKind.NIC_SIDES:
        return _nic_sides(text), None
    if kind is FieldKind.AWARD_STATUS:
        return _award_status(text), None
    return _pay(text), None


# ----------------------------------------------------------------------------------- evidence


def _masked_quote(quote: str, raw_value: str) -> str:
    """The quote with the account number masked, whatever spacing the page used."""
    digits = re.sub(r"\D", "", raw_value)

    def mask_run(match: re.Match[str]) -> str:
        run = match.group(0)
        total = sum(c.isdigit() for c in run)
        seen, out = 0, []
        for char in run:
            if char.isdigit():
                seen += 1
                out.append(char if seen > total - 4 else "*")
            else:
                out.append(char)
        return "".join(out)

    if digits:
        spaced = r"[\s-]?".join(re.escape(d) for d in digits)
        quote = re.sub(spaced, mask_run, quote)
    # Any other long digit run left in the quote is masked the same way.
    return re.sub(r"\d(?:[\s-]?\d){5,}", mask_run, quote)


def _evidence(
    scope: EvidenceScope, raw: RawField, name: str, quote: str
) -> tuple[Evidence | None, bool, str | None]:
    """The evidence for a quote, whether it was verified on the page, and a note."""
    quote = quote.strip()[:_MAX_QUOTE]
    if scope.is_email:
        body = scope.email_body or ""
        verified = bool(compact(quote)) and compact(quote) in compact(body)
        evidence = Evidence(
            source=EvidenceSource.EMAIL_BODY, file_id=str(scope.file_id), quote=quote
        )
        return evidence, verified, None if verified else "quote not found in the email body"
    numbers = [p.number for p in scope.pages]
    page_number = raw.page if raw.page in numbers else (numbers[0] if numbers else 1)
    page = scope.page(page_number)
    bbox: BBox | None = None
    verified = True
    note = None
    text_pages = [p for p in scope.pages if p.number in scope.text_pages]
    if text_pages:
        hit = next(
            (p for p in text_pages if p.number == page_number and quote_on_page(p, quote)), None
        )
        if hit is None:
            hit = next((p for p in text_pages if quote_on_page(p, quote)), None)
            if hit is not None and hit.number != page_number:
                note = f"page corrected from {page_number} to {hit.number}"
        if hit is not None:
            page_number, page = hit.number, hit
            bbox = locate(hit, quote)
        elif page is not None and page.number in scope.text_pages:
            verified = False
    file_id = scope.file_id
    if scope.origin is not None and page_number in scope.origin:
        file_id, page_number = scope.origin[page_number]
    evidence = Evidence(
        source=EvidenceSource.FILE,
        file_id=str(file_id),
        page=page_number,
        quote=quote,
        bbox=bbox,
    )
    return evidence, verified, note


def convert_field(
    name: str,
    kind: FieldKind,
    raw: RawField,
    *,
    scope: EvidenceScope,
    country: str | None,
    today: date,
) -> ConvertedField:
    """One raw field to a typed one, applying the rules in the module docstring."""
    model_confidence = round(max(0.0, min(1.0, raw.confidence)), 4)
    if raw.status == "not_found":
        return ConvertedField(name=name, kind=kind, status=FieldStatus.NOT_FOUND)
    if raw.status == "unreadable":
        converted = unreadable(name, kind)
        converted.model_confidence = model_confidence
        return converted
    value_text = (raw.value or "").strip()
    quote = (raw.quote or "").strip()
    if name in PRESENCE_FIELDS and value_text.casefold() in _NO_WORDS:
        return ConvertedField(name=name, kind=kind, status=FieldStatus.NOT_FOUND)
    if not value_text or not quote:
        return unreadable(name, kind, "found without a value and a quote")
    evidence, verified, note = _evidence(scope, raw, name, quote)
    if not verified:
        # The quote is not on the page. Keep the value only if the value itself is there.
        haystack = scope.email_body if scope.is_email else _document_text(scope)
        value_key = compact(value_text)
        if not value_key or value_key not in compact(haystack or ""):
            return unreadable(name, kind, "the quoted text is not on the page")
    date_note = None
    try:
        value, parsed = parse_value(name, kind, value_text, country=country, today=today)
    except (ValueError, DateParseError):
        value, parsed = None, None
    if kind is FieldKind.DATE:
        # The quote is the printed text: a date read from it wins over the model's normalised
        # value, and the issuing country's convention decides day and month order.
        printed = date_in_quote(quote, country=country, today=today)
        if printed is not None:
            if value is not None and printed.value != value:
                date_note = (
                    f"model value {value.isoformat()} differs from the printed date; "
                    "the printed date is used"
                )
            value, parsed = printed.value, printed
    if value is None:
        return unreadable(name, kind, f"{kind.value} value could not be parsed")
    if name in MASKED_FIELDS and evidence is not None:
        evidence = evidence.model_copy(update={"quote": _masked_quote(evidence.quote, value_text)})
    converted = ConvertedField(
        name=name,
        kind=kind,
        status=FieldStatus.FOUND,
        value=value,
        evidence=evidence,
        model_confidence=model_confidence,
        handwritten=raw.handwritten,
        quote_verified=verified,
        parsed_date=parsed,
        raw_value=None if name in MASKED_FIELDS else value_text,
    )
    converted.notes.extend(n for n in (note, date_note) if n)
    return converted


_DATE_IN_TEXT = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}"
    r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{1,2}(?:st|nd|rd|th)?[\s-]+[A-Za-z]{3,}[A-Za-z./]*[\s,-]+\d{2,4}"
    r"|[A-Za-z]{3,}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}",
)


def date_in_quote(quote: str, *, country: str | None, today: date) -> ParsedDate | None:
    """The date printed in a quote ("Date of birth: 12/01/1997" -> 1997-01-12), if any."""
    try:
        return parse_date(quote, country=country, today=today)
    except DateParseError:
        pass
    for match in _DATE_IN_TEXT.finditer(quote):
        try:
            return parse_date(match.group(0), country=country, today=today)
        except DateParseError:
            continue
    return None


def _document_text(scope: EvidenceScope) -> str:
    return "\n".join(p.text for p in scope.pages if p.number in scope.text_pages)
