"""Document control block and the section splitter (architecture section 12, step 3).

**Document control.** Every policy states, near its top, what it is:

    Version: 1.0
    Effective date: 2026-01-01
    Document type: onboarding_policy
    Country: GB
    Contract types: any

Real policy documents carry such a block; reading it from the text means the same file gives
the same registry row whether it arrives by upload or by `make ingest-demo`, with no side
channel. The title is the document's own title. A policy without a version or an effective date
is refused: a rule with no date cannot be filtered by start date, and guessing one is worse.

**Sections.** A chunk is one section: a heading and the text under it, down to the next heading.
Numbered headings ("2.1 Background-check consent") give the clause and the section path, so a
citation names the exact clause (R12-1); unnumbered headings use Docling's heading level. A
heading with no text of its own (a parent such as "2. Additional checks") produces no chunk but
stays in its children's section path. A section over the token cap is split at block, then
sentence, boundaries; every part repeats the heading line and keeps the clause.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date

from lanyard_contracts.knowledge import ANY, KnowledgeDocumentKind

from lanyard_ingestion.parse import Block, ParsedDocument

_KEYS = {
    "version": "version",
    "effective date": "effective_date",
    "document type": "document_type",
    "country": "country",
    "countries": "country",
    "contract type": "contract_type",
    "contract types": "contract_type",
}
_KEY_ALT = "|".join(sorted((re.escape(k) for k in _KEYS), key=len, reverse=True))
_CONTROL = re.compile(
    rf"(?i)(?:^|\s|\|)(?P<key>{_KEY_ALT})\s*[:|]\s*(?P<value>.+?)"
    rf"(?=\s*\|?\s*(?:{_KEY_ALT})\s*[:|]|\s*\|?\s*$)",
    re.MULTILINE,
)
_CONTROL_LINE = re.compile(rf"(?i)^\s*\|?\s*(?:{_KEY_ALT})\s*[:|]")
_NUMBERED = re.compile(r"^(?P<clause>[0-9]{1,3}(?:\.[0-9]{1,3}){0,5})\.?\s+(?P<title>\S.*)$")
_SENTENCE = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z0-9(\"'])")
_COUNTRIES = {"LK", "GB"}
_CONTRACT_TYPES = {"contractor", "fixed_term", "permanent"}


class PolicyMetadataError(ValueError):
    """The document control block is missing a field or has a value Lanyard cannot use."""


def estimate_tokens(text: str) -> int:
    """About four characters per token, the model layer's estimate; good enough for a cap."""
    return math.ceil(len(text) / 4) if text else 0


@dataclass(frozen=True)
class DocumentControl:
    """What a policy says about itself."""

    title: str
    version: str
    effective_date: date
    document_type: KnowledgeDocumentKind
    country: tuple[str, ...]
    contract_type: tuple[str, ...]


def _scoped_list(
    raw: str | None, allowed: set[str], *, upper: bool, field_name: str
) -> tuple[str, ...]:
    if raw is None or raw.strip().lower() in {"any", "all", ""}:
        return (ANY,)
    values = []
    for part in re.split(r"[,/;]|\band\b", raw):
        value = part.strip().upper() if upper else part.strip().lower().replace("-", "_")
        value = value.replace(" ", "_") if not upper else value
        if not value:
            continue
        if value not in allowed:
            raise PolicyMetadataError(
                f"{field_name} {part.strip()!r} is not one of {sorted(allowed)}"
            )
        values.append(value)
    return tuple(dict.fromkeys(values)) or (ANY,)


def read_control(parsed: ParsedDocument, *, fallback_title: str) -> DocumentControl:
    """Read the document control block from the first part of the document."""
    head = "\n".join(block.text for block in parsed.blocks[:40])
    found: dict[str, str] = {}
    for match in _CONTROL.finditer(head):
        name = _KEYS[match["key"].lower()]
        found.setdefault(name, match["value"].strip().strip("|").strip())
    missing = [k for k in ("version", "effective_date") if k not in found]
    if missing:
        raise PolicyMetadataError(f"document control block has no {' or '.join(missing)}")
    try:
        effective = date.fromisoformat(found["effective_date"][:10])
    except ValueError as exc:
        raise PolicyMetadataError(
            f"effective date {found['effective_date']!r} is not YYYY-MM-DD"
        ) from exc
    raw_type = found.get("document_type", KnowledgeDocumentKind.ONBOARDING_POLICY.value)
    try:
        kind = KnowledgeDocumentKind(raw_type.strip().lower().replace(" ", "_").replace("-", "_"))
    except ValueError as exc:
        allowed = [k.value for k in KnowledgeDocumentKind]
        raise PolicyMetadataError(f"document type {raw_type!r} is not one of {allowed}") from exc
    version = found["version"].split()[0]
    if len(version) > 50:
        raise PolicyMetadataError("version is longer than 50 characters")
    title = (parsed.title or fallback_title).strip()[:200]
    return DocumentControl(
        title=title,
        version=version,
        effective_date=effective,
        document_type=kind,
        country=_scoped_list(found.get("country"), _COUNTRIES, upper=True, field_name="country"),
        contract_type=_scoped_list(
            found.get("contract_type"), _CONTRACT_TYPES, upper=False, field_name="contract type"
        ),
    )


@dataclass(frozen=True)
class Section:
    """A heading path and the blocks under its last heading."""

    path: tuple[str, ...]
    clause: str | None
    heading: str | None
    blocks: tuple[Block, ...]


@dataclass(frozen=True)
class Chunk:
    """One citable piece of a document, ready for its header and vectors."""

    index: int
    text: str
    section_path: tuple[str, ...]
    clause: str | None
    page: int | None
    tokens: int = field(compare=False)


def _render(block: Block) -> str:
    return f"- {block.text}" if block.kind == "list" else block.text


def _is_noise(block: Block) -> bool:
    """Control-block lines and bare document titles are not policy text."""
    if block.kind == "title":
        return True
    if block.kind in ("text", "table") and _CONTROL_LINE.match(block.text):
        # A paragraph that is only control fields (one per line, or a control table).
        lines = [line for line in block.text.splitlines() if line.strip()]
        meaningful = [ln for ln in lines if not _CONTROL_LINE.match(ln) and set(ln) - set("|-: ")]
        return not meaningful
    return False


def sections(parsed: ParsedDocument) -> list[Section]:
    """Group blocks under their headings, keeping the numbered path."""
    found: list[Section] = []
    stack: list[tuple[int, str, str | None]] = []  # (depth, heading text, clause)
    current: list[Block] = []

    def close() -> None:
        body = tuple(b for b in current if not _is_noise(b))
        if body:
            found.append(
                Section(
                    path=tuple(h for _, h, _ in stack),
                    clause=stack[-1][2] if stack else None,
                    heading=stack[-1][1] if stack else None,
                    blocks=body,
                )
            )
        current.clear()

    for block in parsed.blocks:
        if block.kind != "heading":
            current.append(block)
            continue
        close()
        numbered = _NUMBERED.match(block.text)
        if numbered:
            clause = numbered["clause"]
            depth = clause.count(".") + 1
        else:
            clause = None
            depth = block.level or 1
        while stack and stack[-1][0] >= depth:
            stack.pop()
        stack.append((depth, block.text, clause))
    close()
    return found


def _split_long(text: str, cap: int) -> list[str]:
    """Split one over-long block at sentence boundaries, then hard-wrap as a last resort."""
    pieces: list[str] = []
    buffer = ""
    for sentence in _SENTENCE.split(text):
        candidate = f"{buffer} {sentence}".strip() if buffer else sentence
        if estimate_tokens(candidate) <= cap:
            buffer = candidate
            continue
        if buffer:
            pieces.append(buffer)
        while estimate_tokens(sentence) > cap:
            cut = cap * 4
            pieces.append(sentence[:cut])
            sentence = sentence[cut:]
        buffer = sentence
    if buffer:
        pieces.append(buffer)
    return pieces


def split(parsed: ParsedDocument, *, max_tokens: int) -> list[Chunk]:
    """Every section as one chunk, or several under the token cap."""
    chunks: list[Chunk] = []
    for section in sections(parsed):
        heading = section.heading or ""
        budget = max(16, max_tokens - estimate_tokens(heading) - 1)
        parts: list[list[str]] = [[]]
        used = 0
        for block in section.blocks:
            rendered = _render(block)
            pieces = (
                [rendered] if estimate_tokens(rendered) <= budget else _split_long(rendered, budget)
            )
            for piece in pieces:
                size = estimate_tokens(piece) + 1
                if parts[-1] and used + size > budget:
                    parts.append([])
                    used = 0
                parts[-1].append(piece)
                used += size
        page = next((b.page for b in section.blocks if b.page is not None), None)
        for part in parts:
            if not part:
                continue
            body = "\n".join(part)
            text = f"{heading}\n\n{body}" if heading else body
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=text,
                    section_path=section.path,
                    clause=section.clause,
                    page=page,
                    tokens=estimate_tokens(text),
                )
            )
    return chunks
