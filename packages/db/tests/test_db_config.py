"""Seed config, demo data and identity encryption: no database needed."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
from lanyard_db.identity import IdentityCipher, IdentityKeyError, normalise
from lanyard_db.seed.config import SeedConfigError, load_seed_config
from lanyard_db.seed.demo import (
    DemoSettingsError,
    build_demo,
    next_monday,
    next_weekday,
    user_passwords,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def config_copy(tmp_path: Path) -> Path:
    """A writable copy of the repository's config folder."""
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    return tmp_path


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {path}"
    path.write_text(text.replace(old, new), encoding="utf-8")


# ------------------------------------------------------------------------------ config folders


def test_the_repository_config_is_valid() -> None:
    config = load_seed_config(REPO_ROOT, env={})
    assert [c.settings.client_id for c in config.clients] == ["lumio", "northbank", "orbit"]
    layers = {
        (rs.layer.value, rs.country.value if rs.country else None) for rs in config.shared_rule_sets
    }
    assert layers == {("country", "LK"), ("country", "GB"), ("agency", None)}
    northbank = next(c for c in config.clients if c.settings.client_id == "northbank")
    assert northbank.settings.signoff.required
    assert not northbank.settings.auto_approval_allowed
    orbit = next(c for c in config.clients if c.settings.client_id == "orbit")
    nda = next(r for r in orbit.rule_sets[0].requirements if r.requirement_id == "orbit.nda")
    assert nda.conditions.pending_allowed_until_day == 14


def test_demo_addresses_come_from_the_environment() -> None:
    config = load_seed_config(REPO_ROOT, env={"DEMO_NORTHBANK_HR_EMAIL": "hr.test@example.test"})
    northbank = next(c for c in config.clients if c.settings.client_id == "northbank")
    assert northbank.settings.signoff.hr_contact == "hr.test@example.test"


def test_an_unknown_destination_names_the_file_and_the_field(config_copy: Path) -> None:
    _edit(
        config_copy / "config/clients/lumio/settings.yaml",
        "handoff_destinations: [sheet, slack]",
        "handoff_destinations: [sheet, fax]",
    )
    with pytest.raises(SeedConfigError) as caught:
        load_seed_config(config_copy, env={})
    message = str(caught.value)
    assert "config/clients/lumio/settings.yaml" in message
    assert "handoff_destinations[1]" in message
    assert "'sheet', 'mcp_ticket', 'email' or 'slack'" in message


def test_a_cross_field_rule_names_the_file(config_copy: Path) -> None:
    _edit(
        config_copy / "config/clients/northbank/settings.yaml",
        "auto_approval_allowed: false",
        "auto_approval_allowed: true",
    )
    expected = r"(?s)northbank/settings\.yaml.*cannot allow automatic"
    with pytest.raises(SeedConfigError, match=expected):
        load_seed_config(config_copy, env={})


def test_client_id_must_match_the_folder(config_copy: Path) -> None:
    _edit(config_copy / "config/clients/orbit/settings.yaml", "client_id: orbit", "client_id: orb")
    with pytest.raises(SeedConfigError, match="must match the folder name"):
        load_seed_config(config_copy, env={})


def test_a_missing_template_is_reported(config_copy: Path) -> None:
    (config_copy / "config/clients/orbit/templates/welcome.txt").unlink()
    with pytest.raises(SeedConfigError, match=r"orbit/templates is missing welcome\.txt"):
        load_seed_config(config_copy, env={})


def test_an_unknown_template_placeholder_is_reported(config_copy: Path) -> None:
    _edit(
        config_copy / "config/clients/lumio/templates/reminder.txt",
        "{start_date}",
        "{salary}",
    )
    with pytest.raises(SeedConfigError, match=r"reminder\.txt: unknown placeholder \{salary\}"):
        load_seed_config(config_copy, env={})


def test_a_template_needs_a_subject_line(config_copy: Path) -> None:
    path = config_copy / "config/clients/lumio/templates/welcome.txt"
    path.write_text("Hello there\n", encoding="utf-8")
    with pytest.raises(SeedConfigError, match=r"first line must be 'Subject: \.\.\.'"):
        load_seed_config(config_copy, env={})


def test_client_rules_cannot_go_in_the_shared_file(config_copy: Path) -> None:
    path = config_copy / "config/shared/rules.yaml"
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n- scope: lumio\n  layer: client\n  version: 1\n  effective_date: 2026-01-01\n"
        "  requirements:\n    - {requirement_id: lumio.x, title: X, document_type: nic}\n",
        encoding="utf-8",
    )
    with pytest.raises(SeedConfigError, match="client rule sets belong in config/clients"):
        load_seed_config(config_copy, env={})


def test_an_unset_variable_without_a_default_is_reported(config_copy: Path) -> None:
    _edit(
        config_copy / "config/clients/lumio/settings.yaml",
        "${LUMIO_SHEET_ID:-dummy-sheet-id}",
        "${LUMIO_SHEET_ID}",
    )
    with pytest.raises(SeedConfigError, match=r"\$\{LUMIO_SHEET_ID\} is not set"):
        load_seed_config(config_copy, env={})


def test_a_fourth_client_is_a_new_folder(config_copy: Path) -> None:
    shutil.copytree(config_copy / "config/clients/lumio", config_copy / "config/clients/acme")
    _edit(config_copy / "config/clients/acme/settings.yaml", "client_id: lumio", "client_id: acme")
    config = load_seed_config(config_copy, env={})
    assert "acme" in [c.settings.client_id for c in config.clients]


# --------------------------------------------------------------------------------- demo data


def test_start_dates_are_relative_to_the_seed_date() -> None:
    friday = date(2026, 11, 27)
    assert next_monday(friday) == date(2026, 11, 30)
    assert next_monday(date(2026, 11, 30)) == date(2026, 12, 7)
    assert next_weekday(date(2026, 11, 28)) == date(2026, 11, 30)
    assert next_weekday(friday) == friday

    demo = build_demo(friday, env={})
    by_ref = {p.external_ref: p for p in demo.placements}
    assert by_ref["PL-0001"].start_date == date(2026, 12, 11)  # Kasun: two weeks out
    assert by_ref["PL-0002"].start_date == date(2026, 11, 30)  # Priya: next Monday
    assert by_ref["PL-0003"].status == "completed"  # the returning contractor's past placement
    assert by_ref["PL-0003"].start_date < friday
    assert "PL-0004" not in by_ref


def test_the_twist_adds_kasuns_northbank_placement() -> None:
    demo = build_demo(date(2026, 11, 27), twist=True, env={})
    twist = next(p for p in demo.placements if p.external_ref == "PL-0004")
    assert (twist.candidate_ref, twist.client_id) == ("CA-0001", "northbank")


def test_demo_emails_come_from_the_environment() -> None:
    demo = build_demo(date(2026, 11, 27), env={"DEMO_PRIYA_EMAIL": "priya.test@example.test"})
    priya = next(c for c in demo.candidates if c.external_ref == "CA-0002")
    assert priya.email == "priya.test@example.test"


def test_user_passwords_must_be_set_and_long_enough() -> None:
    env = {
        "DEMO_DILINI_PASSWORD": "long-enough-one",
        "DEMO_LONDON_COORDINATOR_PASSWORD": "long-enough-two",
        "DEMO_COMPLIANCE_LEAD_PASSWORD": "long-enough-three",
        "DEMO_ADMIN_PASSWORD": "short",
    }
    with pytest.raises(DemoSettingsError, match="DEMO_ADMIN_PASSWORD"):
        user_passwords(env)
    env["DEMO_ADMIN_PASSWORD"] = "long-enough-four"  # noqa: S105 - test value
    assert len(user_passwords(env)) == 4


# -------------------------------------------------------------------------- identity numbers


def test_identity_numbers_round_trip_and_hash_stably() -> None:
    cipher = IdentityCipher.from_secrets("test-encryption-secret", "test-hash-secret-value")
    first, second = cipher.encrypt("1997 0123 4567"), cipher.encrypt("199701234567")
    assert first != second  # random nonce: equal numbers give different ciphertexts
    assert cipher.decrypt(first) == "199701234567"
    assert b"199701234567" not in first
    assert cipher.keyed_hash("1997 0123 4567") == cipher.keyed_hash("199701234567")
    assert cipher.keyed_hash("199701234567") != cipher.keyed_hash("199701234568")
    other = IdentityCipher.from_secrets("other-encryption-secret", "other-hash-secret-value")
    assert other.keyed_hash("199701234567") != cipher.keyed_hash("199701234567")


def test_identity_numbers_are_normalised() -> None:
    assert normalise("991234567v") == "991234567V"
    assert normalise("Z 123-4567") == "Z1234567"


@pytest.mark.parametrize(
    ("encryption", "hashing", "message"),
    [
        ("short", "test-hash-secret-value", "at least 16"),
        ("same-secret-value!", "same-secret-value!", "must differ"),
    ],
)
def test_identity_keys_are_checked(encryption: str, hashing: str, message: str) -> None:
    with pytest.raises(IdentityKeyError, match=message):
        IdentityCipher.from_secrets(encryption, hashing)
