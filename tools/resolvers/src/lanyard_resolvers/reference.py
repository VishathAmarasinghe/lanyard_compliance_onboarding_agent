"""The recognised-university list (`data/reference/universities.yaml`, scope A5).

`check_university` matches a name on a degree by the exact canonical name or an alternative
name, after normalisation, and nothing looser: a near miss is for a person to judge, not a code
check. The list is the same file `entities__institutions` is built from (SPEC-12).
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import yaml
from lanyard_contracts.knowledge import University, UniversityList

from lanyard_resolvers.names import normalise_name


def default_reference_dir() -> Path:
    """`REFERENCE_DIR`, else `data/reference/` found by walking up from this file."""
    import os

    explicit = os.environ.get("REFERENCE_DIR")
    if explicit:
        return Path(explicit)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "data" / "reference"
        if (candidate / "universities.yaml").is_file():
            return candidate
    return Path("data/reference")


@cache
def load_universities(path: Path | None = None) -> UniversityList:
    location = path or default_reference_dir() / "universities.yaml"
    data = yaml.safe_load(location.read_text(encoding="utf-8"))
    universities = UniversityList.model_validate(data)
    _index(universities)  # fails at load on a name that belongs to two universities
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
    """The university with exactly this name or alternative name, or None."""
    listing = universities or load_universities()
    return _index(listing).get(normalise_name(name))
