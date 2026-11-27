"""Which writing system a text is mainly in (R11-3).

Documents mainly in Sinhala or Tamil script are not extracted at launch: their fields become
`unreadable` and the case goes to review with a "language not supported" note, because a reader
that cannot check its own reading must not produce values.
"""

from __future__ import annotations

from enum import StrEnum


class Script(StrEnum):
    LATIN = "latin"
    SINHALA = "sinhala"
    TAMIL = "tamil"
    OTHER = "other"
    NONE = "none"


UNSUPPORTED = frozenset({Script.SINHALA, Script.TAMIL})

_RANGES: tuple[tuple[int, int, Script], ...] = (
    (0x0D80, 0x0DFF, Script.SINHALA),
    (0x0B80, 0x0BFF, Script.TAMIL),
)


def _script_of(char: str) -> Script | None:
    """The script of a letter or of a vowel sign in an Indic block; None for anything else."""
    code = ord(char)
    for low, high, script in _RANGES:
        if low <= code <= high:
            return script
    if not char.isalpha():
        return None
    if code < 0x0250 or 0x1E00 <= code <= 0x1EFF:
        return Script.LATIN
    return Script.OTHER


def dominant_script(text: str) -> Script:
    """The script most letters are written in; `none` when there are no letters."""
    counts: dict[Script, int] = {}
    for char in text:
        script = _script_of(char)
        if script is not None:
            counts[script] = counts.get(script, 0) + 1
    if not counts:
        return Script.NONE
    return max(counts.items(), key=lambda item: (item[1], item[0] == Script.LATIN))[0]


def is_supported(script: Script) -> bool:
    return script not in UNSUPPORTED
