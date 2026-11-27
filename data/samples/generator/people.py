"""The fictional people of the demo. Identity numbers, names and contacts match the seed data
(`packages/db/src/lanyard_db/seed/demo.py`), so the samples join the seeded placements.
Every person here is invented; any resemblance to a real person is accidental."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Person:
    full_name: str
    surname: str
    given_names: str
    date_of_birth: date
    sex: str
    email: str
    phone: str
    nic: str | None = None
    passport: str | None = None
    nationality: str = "SRI LANKAN"


KASUN = Person(
    full_name="KASUN MADUSHANKA PERERA",
    surname="PERERA",
    given_names="KASUN MADUSHANKA",
    date_of_birth=date(1997, 1, 12),  # encoded in the seeded NIC 199701234567
    sex="M",
    email="kasun.perera@example.test",
    phone="+94 77 000 0101",
    nic="199701234567",
    passport="N1234567",
)

PRIYA = Person(
    full_name="PRIYA SURESH NAIR",
    surname="NAIR",
    given_names="PRIYA SURESH",
    date_of_birth=date(1991, 4, 17),
    sex="F",
    email="priya.nair@example.test",
    phone="+44 7700 900101",
    passport="Z1234567",
    nationality="INDIAN",
)

NIMAL = Person(
    full_name="NIMAL SILVA",
    surname="SILVA",
    given_names="NIMAL",
    date_of_birth=date(1992, 12, 10),  # encoded in the seeded NIC 199234501234
    sex="M",
    email="nimal.silva@example.test",
    phone="+94 77 000 0303",
    nic="199234501234",
)

# Dates the act samples carry. Fixed so the generator is byte-for-byte reproducible; the demo
# reset (SPEC-27) moves the seeded placements, not these files.
KASUN_START = date(2026, 12, 11)
PRIYA_START = date(2026, 11, 30)
ORBIT_START = date(2026, 12, 1)
