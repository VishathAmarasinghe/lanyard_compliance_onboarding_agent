"""The knowledge agent's citation check: the case agent's rule, applied to a written answer.

The model ends every sentence that states a rule with the tag of what it rests on (`[P2]` for a
passage from `search_policy`, `[R1]` for a line of the checklist). A sentence is kept only when
it cites at least one tag this turn produced and every phrase it quotes appears in the text it
cites (`quoted_phrases`, the case agent's guard, SPEC-14). Anything else is removed, never
guessed at. When nothing survives, or the model said `NO_ANSWER`, the turn answers that the
selected documents hold no rule for the question (the same `no_rule_found` rule as a case).

Kept tags are renumbered `[1]`, `[2]`… in the order they first appear, matching the citation
list the person sees.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from lanyard_agent_tools.proposal import quoted_phrases

NO_ANSWER = "NO_ANSWER"
NOT_FOUND = "I could not find a rule for that in the selected documents."

_TAG = re.compile(r"\[([PR]\d{1,3})\]")
_TAGS_AFTER = re.compile(r"(?:\s*\[[PR]\d{1,3}\])+")
_SPACE = re.compile(r"\s+")
_NORMAL = re.compile(r"[^\w]+")


def _normal(value: str) -> str:
    """The case agent's normalisation (`proposal._normal`): case and punctuation ignored."""
    return " ".join(_NORMAL.sub(" ", value.casefold()).split())


def sentences(text: str) -> list[tuple[str, bool]]:
    """(sentence, ends a line) pairs. A full stop between digits ("section 4.2") does not end a
    sentence; tags right after the full stop belong to the sentence before it."""
    out: list[tuple[str, bool]] = []
    buf = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\n":
            if buf.strip():
                out.append((buf.strip(), True))
            elif out:
                out[-1] = (out[-1][0], True)
            buf = ""
            i += 1
            continue
        buf += ch
        if ch in ".!?" and not (i + 1 < len(text) and text[i + 1].isdigit()):
            j = i + 1
            tags = _TAGS_AFTER.match(text, j)
            if tags:
                buf += tags.group(0)
                j = tags.end()
            if j >= len(text) or text[j].isspace():
                out.append((buf.strip(), False))
                buf = ""
                i = j
                continue
        i += 1
    if buf.strip():
        out.append((buf.strip(), False))
    return out


@dataclass
class Checked:
    answer: str | None
    """None when nothing grounded survives (the "could not find" answer)."""
    cited: list[str] = field(default_factory=list)
    """The kept tags, in the order of their new numbers."""
    kept: int = 0
    removed: int = 0


def check_answer(text: str, sources: dict[str, str]) -> Checked:
    """Keep only grounded sentences; `sources` maps each tag of this turn to its text."""
    raw = text.strip()
    if not raw or raw.upper().strip(" .") == NO_ANSWER or raw.upper().startswith(NO_ANSWER):
        return Checked(answer=None)
    numbers: dict[str, int] = {}
    kept: list[tuple[str, bool]] = []
    removed = 0
    for sentence, line_end in sentences(raw):
        tags = [t for t in _TAG.findall(sentence) if t in sources]
        if not tags:
            # An uncited claim (or a tag this turn never produced) is removed.
            if _TAG.sub("", sentence).strip(" .:-*"):
                removed += 1
            continue
        cited_text = _normal(" ".join(sources[t] for t in tags))
        if any(_normal(phrase) not in cited_text for phrase in quoted_phrases(sentence)):
            removed += 1
            continue
        for tag in tags:
            numbers.setdefault(tag, len(numbers) + 1)

        def renumber(match: re.Match[str]) -> str:
            tag = match.group(1)
            return f"[{numbers[tag]}]" if tag in numbers else ""

        kept.append((_SPACE.sub(" ", _TAG.sub(renumber, sentence)).strip(), line_end))
    if not kept:
        return Checked(answer=None, removed=removed)
    parts: list[str] = []
    for index, (sentence, line_end) in enumerate(kept):
        parts.append(sentence)
        if index < len(kept) - 1:
            parts.append("\n" if line_end else " ")
    return Checked(
        answer="".join(parts).strip(),
        cited=sorted(numbers, key=lambda t: numbers[t]),
        kept=len(kept),
        removed=removed,
    )
