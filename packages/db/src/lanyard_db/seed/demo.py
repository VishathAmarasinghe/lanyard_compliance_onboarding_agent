"""The agency records for the demo acts (review addition R03-5). All people are fictional.

Start dates are computed from the seed date, so the demo never goes stale. Candidate and
client-contact addresses come from the environment (`DEMO_*_EMAIL`), with `example.test`
defaults; set them to real test inboxes for a recording, so sender matching finds the placement.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

TENANT_ID = "talentbridge"
TENANT_NAME = "TalentBridge"
CASE_PREFIX = "TB"
MIN_PASSWORD_LENGTH = 12


class DemoSettingsError(ValueError):
    """A demo setting from the environment is missing or unsafe."""


@dataclass(frozen=True)
class DemoUser:
    email: str
    display_name: str
    role: str
    password_env: str
    client_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class DemoContact:
    client_id: str
    email: str
    name: str
    kind: str


@dataclass(frozen=True)
class DemoCandidate:
    external_ref: str
    full_name: str
    email: str
    phone: str | None
    nic: str | None
    passport: str | None


@dataclass(frozen=True)
class DemoPlacement:
    external_ref: str
    candidate_ref: str
    client_id: str
    role: str
    contract_type: str
    country: str
    location: str
    start_date: date
    end_date: date | None
    status: str


@dataclass(frozen=True)
class DemoData:
    users: tuple[DemoUser, ...]
    contacts: tuple[DemoContact, ...]
    candidates: tuple[DemoCandidate, ...]
    placements: tuple[DemoPlacement, ...]


USERS: tuple[DemoUser, ...] = (
    DemoUser(
        "dilini@talentbridge.example.test",
        "Dilini Jayasekara",
        "coordinator",
        "DEMO_DILINI_PASSWORD",
        ("lumio", "orbit"),
    ),
    DemoUser(
        "tom@talentbridge.example.test",
        "Tom Ashworth",
        "coordinator",
        "DEMO_LONDON_COORDINATOR_PASSWORD",
        ("northbank",),
    ),
    DemoUser(
        "anjali@talentbridge.example.test",
        "Anjali Mendis",
        "compliance_lead",
        "DEMO_COMPLIANCE_LEAD_PASSWORD",
    ),
    DemoUser("admin@talentbridge.example.test", "Lanyard Admin", "admin", "DEMO_ADMIN_PASSWORD"),
)


def next_weekday(day: date) -> date:
    """The same day if it is Monday to Friday, otherwise the following Monday."""
    return day + timedelta(days=(7 - day.weekday()) % 7 if day.weekday() >= 5 else 0)


def next_monday(today: date) -> date:
    """The first Monday after today (never today itself)."""
    return today + timedelta(days=7 - today.weekday())


def _email(env: Mapping[str, str], name: str, default: str) -> str:
    return env.get(name) or default


def user_passwords(env: Mapping[str, str]) -> dict[str, str]:
    """Each demo user's password from the environment, checked for a minimum length."""
    passwords: dict[str, str] = {}
    for user in USERS:
        value = env.get(user.password_env, "")
        if len(value) < MIN_PASSWORD_LENGTH:
            raise DemoSettingsError(
                f"{user.password_env} must be set to at least {MIN_PASSWORD_LENGTH} characters"
            )
        passwords[user.email] = value
    return passwords


BOOTSTRAP_ROLES = (("PROD_ADMIN", "admin"), ("PROD_LEAD", "compliance_lead"))


def bootstrap_users(env: Mapping[str, str]) -> tuple[tuple[DemoUser, ...], dict[str, str]]:
    """The two production users (SPEC-31 build 6) from `PROD_ADMIN_*` and `PROD_LEAD_*`.

    Each needs `_EMAIL`, `_NAME` and `_PASSWORD` (at least 12 characters); the two emails differ.
    """
    users: list[DemoUser] = []
    passwords: dict[str, str] = {}
    for prefix, role in BOOTSTRAP_ROLES:
        email = env.get(f"{prefix}_EMAIL", "").strip()
        name = env.get(f"{prefix}_NAME", "").strip()
        password = env.get(f"{prefix}_PASSWORD", "")
        if "@" not in email:
            raise DemoSettingsError(f"{prefix}_EMAIL must be set to an email address")
        if not name:
            raise DemoSettingsError(f"{prefix}_NAME must be set")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise DemoSettingsError(
                f"{prefix}_PASSWORD must be set to at least {MIN_PASSWORD_LENGTH} characters"
            )
        if email.lower() in (key.lower() for key in passwords):
            raise DemoSettingsError("PROD_ADMIN_EMAIL and PROD_LEAD_EMAIL must differ")
        users.append(DemoUser(email, name, role, f"{prefix}_PASSWORD"))
        passwords[email] = password
    return tuple(users), passwords


def build_demo(
    today: date, *, twist: bool = False, env: Mapping[str, str] | None = None
) -> DemoData:
    """Demo records with dates relative to `today`. `twist` adds Kasun's Northbank placement."""
    env = os.environ if env is None else env
    kasun_start = next_weekday(today + timedelta(days=14))
    priya_start = next_monday(today)
    last_year = today - timedelta(days=365)

    contacts = (
        DemoContact(
            "lumio",
            _email(env, "DEMO_LUMIO_CONTACT_EMAIL", "hiring@lumio.example.test"),
            "Lumio hiring manager",
            "hiring_manager",
        ),
        DemoContact(
            "orbit",
            _email(env, "DEMO_ORBIT_CONTACT_EMAIL", "delivery@orbit.example.test"),
            "Orbit Telecom delivery manager",
            "delivery_manager",
        ),
        DemoContact(
            "northbank",
            _email(env, "DEMO_NORTHBANK_HR_EMAIL", "hr@northbank.example.test"),
            "Northbank HR",
            "hr",
        ),
    )
    candidates = (
        DemoCandidate(
            "CA-0001",
            "Kasun Perera",
            _email(env, "DEMO_KASUN_EMAIL", "kasun.perera@example.test"),
            "+94 77 000 0101",
            nic="199701234567",
            passport=None,
        ),
        DemoCandidate(
            "CA-0002",
            "Priya Suresh Nair",
            _email(env, "DEMO_PRIYA_EMAIL", "priya.nair@example.test"),
            "+44 7700 900101",
            nic=None,
            passport="Z1234567",
        ),
        DemoCandidate(
            "CA-0003",
            "Nimal Silva",
            _email(env, "DEMO_ORBIT_RETURNING_EMAIL", "nimal.silva@example.test"),
            "+94 77 000 0303",
            nic="199234501234",
            passport=None,
        ),
    )
    placements = [
        DemoPlacement(
            "PL-0001",
            "CA-0001",
            "lumio",
            "Associate Software Engineer",
            "contractor",
            "LK",
            "Colombo",
            kasun_start,
            kasun_start + timedelta(days=364),
            "active",
        ),
        DemoPlacement(
            "PL-0002",
            "CA-0002",
            "northbank",
            "QA Lead",
            "fixed_term",
            "GB",
            "London",
            priya_start,
            priya_start + timedelta(days=364),
            "active",
        ),
        DemoPlacement(
            "PL-0003",
            "CA-0003",
            "lumio",
            "DevOps Engineer",
            "contractor",
            "LK",
            "Colombo",
            last_year - timedelta(days=60),
            last_year + timedelta(days=120),
            "completed",
        ),
    ]
    if twist:
        placements.append(
            DemoPlacement(
                "PL-0004",
                "CA-0001",
                "northbank",
                "Software Engineer",
                "fixed_term",
                "GB",
                "London",
                kasun_start,
                kasun_start + timedelta(days=364),
                "active",
            )
        )
    return DemoData(USERS, contacts, candidates, tuple(placements))
