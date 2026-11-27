"""Act 3: Orbit Telecom's roster of 25 contractors in 27 rows, with the PRD's messes (REVIEW C16).

- mixed date formats (six of them);
- two duplicate rows: one exact copy, one with the email in capitals and another date format;
- one missing email address;
- one invalid NIC number (day 370 does not exist);
- one returning contractor: Nimal Silva, placed at Lumio last year (seeded);
- one formula cell, which must stay plain text and never be evaluated.

The roster is read by the roster import (SPEC-19), not by the document reader.
"""

from __future__ import annotations

import csv
import io
import random
from datetime import date

from lanyard_checks.nic import encode_nic

from data.samples.generator.common import SEED, WATERMARK
from data.samples.generator.people import NIMAL, ORBIT_START

FILENAME = "orbit-roster.csv"
HEADER = [
    "Name",
    "Email",
    "Phone",
    "Role",
    "Start Date",
    "NIC / Passport",
    "Contract Type",
    "Notes",
]

FIRST = (
    "Amaya", "Chamara", "Dinesh", "Harini", "Isuru", "Janaki", "Lahiru", "Malsha", "Nuwan",
    "Oshadi", "Pradeep", "Rashmi", "Sachith", "Tharindu", "Udari", "Vihanga", "Yasas",
    "Anjali", "Buddhika", "Chathura", "Dilan", "Erandi", "Gayan", "Hasitha", "Imesha",
)  # fmt: skip
LAST = (
    "Wijesinghe", "Jayawardena", "Fernando", "Gunasekara", "Rajapaksha", "Bandara",
    "Herath", "Karunaratne", "Liyanage", "Senanayake", "Weerasinghe", "Dissanayake",
)  # fmt: skip
ROLES = (
    "Network Engineer", "Field Technician", "NOC Analyst", "RF Engineer",
    "Project Coordinator", "Fibre Splicer", "Site Supervisor", "Test Engineer",
)  # fmt: skip
DATE_FORMATS = ("%d/%m/%Y", "%Y-%m-%d", "%-d %b %Y", "%b %-d, %Y", "%d.%m.%Y", "%-d-%b-%y")

RETURNING, MISSING_EMAIL, INVALID_NIC, FORMULA = 7, 12, 18, 21
EXACT_DUPLICATE, NEAR_DUPLICATE = 3, 15
FORMULA_CELL = '=HYPERLINK("https://example.test/orbit","Network Engineer")'


def _date(day: date, index: int) -> str:
    fmt = DATE_FORMATS[index % len(DATE_FORMATS)]
    # %-d is not portable; build the day without padding by hand.
    return day.strftime(fmt.replace("%-d", str(day.day)))


def contractors() -> list[list[str]]:
    """The 25 contractors' rows, before duplicates are added."""
    rng = random.Random(SEED + 3)  # noqa: S311 - reproducible sample data, not security
    rows: list[list[str]] = []
    for index in range(25):
        first, last = FIRST[index], LAST[rng.randrange(len(LAST))]
        birth = date(rng.randint(1985, 2001), rng.randint(1, 12), rng.randint(1, 28))
        sex = "F" if first in {"Amaya", "Harini", "Janaki", "Malsha", "Oshadi", "Rashmi",
                               "Udari", "Anjali", "Erandi", "Imesha"} else "M"  # fmt: skip
        nic = encode_nic(birth, sex, rng.randint(1000, 9999), rng.randint(0, 9))
        name = f"{first} {last}"
        email = f"{first}.{last}@example.test".lower()
        phone = f"+94 7{rng.randint(0, 8)} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
        role = ROLES[rng.randrange(len(ROLES))]
        if index == RETURNING:
            name, email, phone, nic = "Nimal Silva", NIMAL.email, NIMAL.phone, NIMAL.nic or ""
        if index == MISSING_EMAIL:
            email = ""
        if index == INVALID_NIC:
            nic = nic[:4] + "370" + nic[7:]  # day 370: no such day of the year
        if index == FORMULA:
            role = FORMULA_CELL
        rows.append(
            [name, email, phone, role, _date(ORBIT_START, index), nic, "Contractor", WATERMARK]
        )
    return rows


def rows() -> list[list[str]]:
    """27 rows: the 25 contractors with an exact and a near duplicate inserted."""
    base = contractors()
    out: list[list[str]] = []
    for index, row in enumerate(base):
        out.append(row)
        if index == EXACT_DUPLICATE:
            out.append(list(row))
    near = list(base[NEAR_DUPLICATE])
    near[1] = near[1].upper()
    near[4] = _date(ORBIT_START, NEAR_DUPLICATE + 1)
    out.insert(22, near)
    return out


def build() -> dict[str, bytes]:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows(rows())
    return {FILENAME: buffer.getvalue().encode("utf-8")}
