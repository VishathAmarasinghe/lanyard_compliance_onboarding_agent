"""Reference data: recognised universities (scope A5, SPEC-12 R12-2).

`data/reference/universities.yaml` is the one list. `entities__institutions` is built from it,
and `check_university` (SPEC-14) matches by the same rule as `match_university` here: the exact
canonical name or an alternative name, compared after normalising case, punctuation, spacing and
a leading "The". No fuzzy matching: a near miss is for a person to judge, not a code check.
"""

from __future__ import annotations

import re
import unicodedata
from functools import cache
from pathlib import Path

import yaml
from lanyard_contracts.knowledge import University, UniversityList

_NON_WORD = re.compile(r"[^\w\s]")
_SPACE = re.compile(r"\s+")


def default_reference_dir() -> Path:
    """`data/reference/` at the repository root, found by walking up from this file."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "data" / "reference"
        if (candidate / "universities.yaml").is_file():
            return candidate
    return Path("data/reference")


def normalise_name(name: str) -> str:
    """'The University of Moratuwa.' and 'university  of moratuwa' compare equal."""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = _NON_WORD.sub(" ", text)
    text = _SPACE.sub(" ", text).strip()
    return text.removeprefix("the ").strip()


@cache
def load_universities(path: Path | None = None) -> UniversityList:
    location = path or default_reference_dir() / "universities.yaml"
    data = yaml.safe_load(location.read_text(encoding="utf-8"))
    universities = UniversityList.model_validate(data)
    _index(universities)  # fails here, at load, on an ambiguous name
    return universities


def _index(universities: UniversityList) -> dict[str, University]:
    index: dict[str, University] = {}
    for university in universities.universities:
        for name in (university.name, *university.alternative_names):
            key = normalise_name(name)
            other = index.get(key)
            if other is not None and other.id != university.id:
                raise ValueError(f"name {name!r} belongs to both {other.id} and {university.id}")
            index[key] = university
    return index


def match_university(name: str, universities: UniversityList | None = None) -> University | None:
    """The university with this exact name or alternative name, or None."""
    listing = universities or load_universities()
    return _index(listing).get(normalise_name(name))


def university_names(university: University) -> list[str]:
    """Canonical name first, then each alternative name once."""
    return list(dict.fromkeys([university.name, *university.alternative_names]))
