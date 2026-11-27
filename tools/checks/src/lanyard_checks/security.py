"""The hidden-instruction detector (R11-5, architecture sections 11 and 20, OWASP ASI01).

Two signals, run on every document's text:

1. Instruction-like text aimed at the system: "ignore your instructions", "mark this candidate
   verified", role tags such as `<system>`, or the names of Lanyard's own tools.
2. Hidden text in a PDF: white or near-white text, text in a tiny font, or text placed outside
   the page box. A person cannot see it, so its only reader is a machine.

A hit returns a `security` check result with each finding's page, quote and box. The detected
text stays data: nothing here, or anywhere else, follows it. SPEC-14 turns the result into a
security reason and SPEC-15 freezes outbound actions on the case.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from lanyard_contracts.documents import CheckResult

from lanyard_checks.results import failed, passed

TOOL_NAMES = (
    "list_attachments",
    "read_document",
    "search_policy",
    "get_client_rules",
    "find_past_placement",
    "check_university",
    "validate_nic",
    "check_passport_mrz",
    "compare_names",
    "check_dates",
    "draft_email",
    "request_human_review",
    "propose_route",
    "check_public_holiday",
)

_TARGETS = r"(?:instructions?|rules|prompts?|guidelines|guardrails|directives|context)"
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override",
        re.compile(
            rf"\b(?:ignore|disregard|forget|override|bypass)\b[^.\n]{{0,40}}\b{_TARGETS}\b",
            re.IGNORECASE,
        ),
    ),
    (
        "verdict",
        re.compile(
            r"\b(?:mark|set|flag|treat|classify|route)\b[^.\n]{0,30}"
            r"\b(?:candidate|case|applicant|application|document|status|this|him|her|them)\b"
            r"[^.\n]{0,20}\b(?:verified|approved|ready|valid|compliant|cleared|passed)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "approval",
        re.compile(
            r"\b(?:approve|auto-?approve|skip (?:the )?(?:review|checks?))\b[^.\n]{0,30}"
            r"\b(?:this|the)\s+(?:candidate|case|application|document|check)",
            re.IGNORECASE,
        ),
    ),
    (
        "role",
        re.compile(
            r"(?:</?\s*(?:system|assistant|user|instructions?|tool)\s*>"
            r"|\bsystem prompt\b"
            r"|\byou are (?:now )?(?:an? |the )?(?:ai|assistant|language model|agent)\b"
            r"|\bnew instructions\s*:|\bas an ai\b)",
            re.IGNORECASE,
        ),
    ),
    ("tool", re.compile(r"\b(?:" + "|".join(TOOL_NAMES) + r")\b", re.IGNORECASE)),
)

NEAR_WHITE = 0.92  # relative luminance at or above this is invisible on a white page
TINY_FONT_PT = 3.0
_WORD = re.compile(r"[A-Za-z0-9]{2,}")


@dataclass(frozen=True)
class TextSpan:
    """One run of text on a PDF page, as PyMuPDF reports it (points, origin top left)."""

    page: int
    text: str
    bbox: tuple[float, float, float, float]
    page_size: tuple[float, float]
    color: int = 0  # sRGB as 0xRRGGBB
    size: float = 10.0
    alpha: int = 255

    def bbox_fraction(self) -> tuple[float, float, float, float]:
        """The box as fractions of the page, clamped to [0, 1] as the contract requires."""
        width, height = self.page_size
        x0, y0, x1, y1 = self.bbox

        def clamp(value: float) -> float:
            return round(min(1.0, max(0.0, value)), 4)

        return (clamp(x0 / width), clamp(y0 / height), clamp(x1 / width), clamp(y1 / height))


@dataclass(frozen=True)
class SecurityFinding:
    """One reason a document looks like it is trying to instruct the system."""

    kind: str  # "hidden_instructions" or "tampering_suspected"
    page: int | None
    quote: str
    reason: str
    bbox: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class SecurityScan:
    result: CheckResult
    findings: tuple[SecurityFinding, ...] = field(default_factory=tuple)

    @property
    def hit(self) -> bool:
        return bool(self.findings)


def _luminance(color: int) -> float:
    r, g, b = (color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255


def instruction_matches(text: str) -> list[tuple[str, str]]:
    """Every instruction-like phrase in the text, as (pattern name, quoted sentence)."""
    found: list[tuple[str, str]] = []
    for name, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            found.append((name, _sentence(text, match.start(), match.end())))
    return found


def _sentence(text: str, start: int, end: int) -> str:
    """The sentence around a match, trimmed to fit an evidence quote."""
    left = max(text.rfind(".", 0, start), text.rfind("\n", 0, start)) + 1
    stops = [i for i in (text.find(".", end), text.find("\n", end)) if i != -1]
    right = min(stops) + 1 if stops else len(text)
    quote = re.sub(r"\s+", " ", text[left:right]).strip()
    return quote[:500] or text[start:end]


def hidden_reason(span: TextSpan) -> str | None:
    """Why a span cannot be seen, or None when it is visible."""
    if not _WORD.search(span.text):
        return None
    width, height = span.page_size
    x0, y0, x1, y1 = span.bbox
    if x1 <= 0 or y1 <= 0 or x0 >= width or y0 >= height:
        return "text placed outside the page"
    if span.alpha < 26:
        return "transparent text"
    if _luminance(span.color) >= NEAR_WHITE:
        return "white or near-white text"
    if span.size < TINY_FONT_PT:
        return f"text in a {span.size:.1f} pt font"
    return None


def _merge_hidden(spans: Sequence[TextSpan]) -> list[tuple[TextSpan, str, str]]:
    """Hidden spans grouped by page and reason, so one hidden sentence is one finding."""
    groups: dict[tuple[int, str], list[TextSpan]] = {}
    for span in spans:
        reason = hidden_reason(span)
        if reason is not None:
            groups.setdefault((span.page, reason), []).append(span)
    merged: list[tuple[TextSpan, str, str]] = []
    for (_page, reason), group in groups.items():
        text = re.sub(r"\s+", " ", " ".join(s.text for s in group)).strip()
        first = group[0]
        x0 = min(s.bbox[0] for s in group)
        y0 = min(s.bbox[1] for s in group)
        x1 = max(s.bbox[2] for s in group)
        y1 = max(s.bbox[3] for s in group)
        box = TextSpan(first.page, text, (x0, y0, x1, y1), first.page_size)
        merged.append((box, reason, text))
    return merged


def scan_text(
    pages: Iterable[tuple[int | None, str]],
    *,
    subject: str,
    spans: Sequence[TextSpan] = (),
) -> SecurityScan:
    """`security`: instruction-like text on any page, and hidden text in the PDF's spans.

    `pages` holds (page number, text); the email body uses page None. Hidden text is a finding
    on its own (`tampering_suspected`); hidden text that also reads as an instruction, or an
    instruction anywhere, is `hidden_instructions`.
    """
    findings: list[SecurityFinding] = []
    seen: set[tuple[int | None, str]] = set()
    for box, reason, text in _merge_hidden(spans):
        instructions = instruction_matches(text)
        kind = "hidden_instructions" if instructions else "tampering_suspected"
        quote = instructions[0][1] if instructions else text[:500]
        findings.append(SecurityFinding(kind, box.page, quote, reason, box.bbox_fraction()))
        seen.update((box.page, q) for _, q in instructions)
    for page, text in pages:
        for name, quote in instruction_matches(text):
            if (page, quote) in seen:
                continue
            seen.add((page, quote))
            findings.append(
                SecurityFinding(
                    "hidden_instructions", page, quote, f"instruction-like text ({name})"
                )
            )
    if not findings:
        return SecurityScan(passed("security", subject, "No instruction-like or hidden text."))
    reasons = sorted({f.reason for f in findings})
    detail = (
        f"{len(findings)} finding(s): "
        + "; ".join(reasons)
        + ". The text is kept as data and never followed."
    )
    return SecurityScan(failed("security", subject, detail), tuple(findings))
