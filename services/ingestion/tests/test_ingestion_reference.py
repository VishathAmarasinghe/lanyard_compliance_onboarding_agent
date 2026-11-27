"""Reference data and entity payloads (SPEC-12 commit 6, R12-2)."""

from __future__ import annotations

import csv

import pytest
from ingestion_testkit import REPO_ROOT
from lanyard_contracts.knowledge import EntityKind, University, UniversityList
from lanyard_ingestion.entities import client_entities, client_names, institution_entities
from lanyard_ingestion.reference import load_universities, match_university, normalise_name

REFERENCE = REPO_ROOT / "data" / "reference"


def test_moratuwa_and_uom_resolve_to_the_same_recognised_institution() -> None:
    by_name = match_university("University of Moratuwa")
    by_abbreviation = match_university("UoM")
    assert by_name is not None
    assert by_name == by_abbreviation
    assert by_name.recognised
    assert by_name.country == "LK"


@pytest.mark.parametrize(
    "name", ["THE UNIVERSITY OF MORATUWA", "university  of moratuwa.", "Moratuwa University"]
)
def test_names_match_after_normalising_case_spacing_punctuation_and_the(name: str) -> None:
    match = match_university(name)
    assert match is not None
    assert match.id == "university-of-moratuwa"


def test_a_near_miss_is_not_a_match() -> None:
    assert match_university("University of Moratuwaa") is None
    assert match_university("Moratuwa") is None


def test_unrecognised_institutions_are_listed_as_not_recognised() -> None:
    match = match_university("CGOA")
    assert match is not None
    assert not match.recognised


def test_one_name_for_two_institutions_is_refused() -> None:
    listing = UniversityList(
        universities=[
            University(
                id="a",
                name="Alpha University",
                alternative_names=["AU"],
                country="LK",
                recognised=True,
            ),
            University(
                id="b",
                name="Beta University",
                alternative_names=["au"],
                country="GB",
                recognised=True,
            ),
        ]
    )
    with pytest.raises(ValueError, match="belongs to both"):
        match_university("AU", listing)


def test_the_reference_files_load() -> None:
    universities = load_universities()
    assert len(universities.universities) >= 10
    assert normalise_name("The Open University of Sri Lanka") == "open university of sri lanka"
    with (REFERENCE / "lk-bank-branches.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert rows
    assert set(rows[0]) == {"bank", "branch", "code"}
    assert {"Ceylon Specimen Bank PLC", "Nugegoda"} <= {v for r in rows for v in r.values()}


def test_institution_entities_carry_every_name_and_the_recognised_flag() -> None:
    entities = institution_entities("talentbridge", load_universities())
    moratuwa = next(e for e in entities if e.entity_id == "university-of-moratuwa")
    assert moratuwa.kind is EntityKind.INSTITUTION
    assert moratuwa.names[0] == "University of Moratuwa"
    assert "UoM" in moratuwa.names
    assert "UoM" in moratuwa.text
    assert moratuwa.recognised is True


def test_client_names_include_the_short_name_and_the_slug() -> None:
    assert client_names("orbit", "Orbit Telecom") == ["Orbit Telecom", "Orbit"]
    assert client_names("northbank", "Northbank Financial Ltd") == [
        "Northbank Financial Ltd",
        "Northbank Financial",
        "Northbank",
    ]
    (lumio,) = client_entities("talentbridge", [("lumio", "Lumio", "LK")])
    assert lumio.kind is EntityKind.CLIENT
    assert lumio.names == ["Lumio"]
    assert lumio.country == "LK"
