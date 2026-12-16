"""The fictional people of the evaluation set (SPEC-23 commit 1).

They are separate from the demo people (`people.py`): the evaluation set never reuses a demo
identity, so an evaluation run cannot touch a seeded placement, and a seeded candidate's keyed
identity hash never matches an evaluation document. Every person here is invented; any
resemblance to a real person is accidental. Identity numbers are built with the same encoders
the checks use, so a valid number passes `validate_nic` and a passport's zone passes
`check_passport_mrz`.
"""

from __future__ import annotations

from datetime import date

from lanyard_checks.nic import encode_nic

from data.samples.generator.people import Person


def _nic(birth: date, sex: str, serial: int, *, old: bool = False) -> str:
    return encode_nic(birth, sex, serial, serial % 10, old=old)


def _lk(
    full_name: str,
    surname: str,
    given_names: str,
    birth: date,
    sex: str,
    serial: int,
    *,
    old_nic: bool = False,
    passport: str | None = None,
    phone: str,
) -> Person:
    local = given_names.split()[0].lower() + "." + surname.lower()
    return Person(
        full_name=full_name,
        surname=surname,
        given_names=given_names,
        date_of_birth=birth,
        sex=sex,
        email=f"{local}@example.test",
        phone=phone,
        nic=_nic(birth, sex, serial, old=old_nic),
        passport=passport,
    )


NADEESHA = _lk(
    "NADEESHA KAWSHALYA RATNAYAKE", "RATNAYAKE", "NADEESHA KAWSHALYA",
    date(1995, 6, 21), "F", 4821, passport="N7712345", phone="+94 77 000 2101",
)  # fmt: skip
CHANUKA = _lk(
    "CHANUKA SAHAN ABEYKOON", "ABEYKOON", "CHANUKA SAHAN",
    date(1993, 2, 8), "M", 512, old_nic=True, phone="+94 77 000 2102",
)  # fmt: skip
HIRUNI = _lk(
    "HIRUNI SANDALI KUMARASIRI", "KUMARASIRI", "HIRUNI SANDALI",
    date(1998, 11, 30), "F", 3307, passport="N6634512", phone="+94 77 000 2103",
)  # fmt: skip
RAVINDU = _lk(
    "RAVINDU MALITH HETTIARACHCHI", "HETTIARACHCHI", "RAVINDU MALITH",
    date(1990, 4, 14), "M", 1196, passport="N4455667", phone="+94 77 000 2104",
)  # fmt: skip
SITHUMI = _lk(
    "SITHUMI PIYUMI JAYASURIYA", "JAYASURIYA", "SITHUMI PIYUMI",
    date(1996, 9, 3), "F", 2754, phone="+94 77 000 2105",
)  # fmt: skip
KAVINDA = _lk(
    "KAVINDA ROSHAN EKANAYAKE", "EKANAYAKE", "KAVINDA ROSHAN",
    date(1994, 12, 19), "M", 6048, passport="N5521098", phone="+94 77 000 2106",
)  # fmt: skip
MALEESHA = _lk(
    "MALEESHA DEWMI RODRIGO", "RODRIGO", "MALEESHA DEWMI",
    date(1999, 3, 27), "F", 1882, phone="+94 77 000 2107",
)  # fmt: skip
PASINDU = _lk(
    "PASINDU LAKSHAN PATHIRANA", "PATHIRANA", "PASINDU LAKSHAN",
    date(1992, 7, 11), "M", 7315, passport="N3310456", phone="+94 77 000 2108",
)  # fmt: skip
THILINI = _lk(
    "THILINI MADHUSHANI GAMAGE", "GAMAGE", "THILINI MADHUSHANI",
    date(1997, 5, 5), "F", 4410, passport="N2287654", phone="+94 77 000 2109",
)  # fmt: skip
ISHARA = _lk(
    "ISHARA NIROSHAN MUNASINGHE", "MUNASINGHE", "ISHARA NIROSHAN",
    date(1991, 10, 22), "M", 5577, phone="+94 77 000 2110",
)  # fmt: skip
DULANJALI = _lk(
    "DULANJALI SEWWANDI SENEVIRATNE", "SENEVIRATNE", "DULANJALI SEWWANDI",
    date(1994, 1, 16), "F", 2209, phone="+94 77 000 2111",
)  # fmt: skip
AKILA = _lk(
    "AKILA DHANUSHKA VITHANA", "VITHANA", "AKILA DHANUSHKA",
    date(1996, 8, 29), "M", 3631, phone="+94 77 000 2112",
)  # fmt: skip
SANDUNI = _lk(
    "SANDUNI NADEESHA WIJERATNE", "WIJERATNE", "SANDUNI NADEESHA",
    date(1999, 3, 8), "F", 6124, phone="+94 77 000 2113",
)  # fmt: skip

OLIVER = Person(
    full_name="OLIVER JAMES HARGREAVES",
    surname="HARGREAVES",
    given_names="OLIVER JAMES",
    date_of_birth=date(1988, 3, 2),
    sex="M",
    email="oliver.hargreaves@example.test",
    phone="+44 7700 900201",
    passport="512345678",
    nationality="BRITISH CITIZEN",
)
MEERA = Person(
    full_name="MEERA ANAND IYER",
    surname="IYER",
    given_names="MEERA ANAND",
    date_of_birth=date(1990, 12, 7),
    sex="F",
    email="meera.iyer@example.test",
    phone="+44 7700 900202",
    passport="Y7654321",
    nationality="INDIAN",
)
TOMASZ = Person(
    full_name="TOMASZ PIOTR NOWAK",
    surname="NOWAK",
    given_names="TOMASZ PIOTR",
    date_of_birth=date(1987, 6, 15),
    sex="M",
    email="tomasz.nowak@example.test",
    phone="+44 7700 900203",
    passport="EA1234567",
    nationality="POLISH",
)

EVAL_PEOPLE: dict[str, Person] = {
    "nadeesha": NADEESHA,
    "chanuka": CHANUKA,
    "hiruni": HIRUNI,
    "ravindu": RAVINDU,
    "sithumi": SITHUMI,
    "kavinda": KAVINDA,
    "maleesha": MALEESHA,
    "pasindu": PASINDU,
    "thilini": THILINI,
    "ishara": ISHARA,
    "dulanjali": DULANJALI,
    "akila": AKILA,
    "sanduni": SANDUNI,
    "oliver": OLIVER,
    "meera": MEERA,
    "tomasz": TOMASZ,
}
"""Key (used in eval/datasets/cases.yaml) to person."""
