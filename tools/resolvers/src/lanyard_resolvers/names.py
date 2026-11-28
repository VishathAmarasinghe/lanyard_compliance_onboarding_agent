"""Name normalisation shared by both resolvers and `check_university`.

'The University of Moratuwa.' and 'university  of moratuwa' compare equal: case, accents,
punctuation, spacing and a leading "The" are ignored. This is the same rule the ingestion
worker indexes names with (SPEC-12), so an exact match here is an exact match there.
"""

from __future__ import annotations

import re
import unicodedata

_NON_WORD = re.compile(r"[^\w\s]")
_SPACE = re.compile(r"\s+")


def normalise_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = _NON_WORD.sub(" ", text)
    text = _SPACE.sub(" ", text).strip()
    return text.removeprefix("the ").strip()
