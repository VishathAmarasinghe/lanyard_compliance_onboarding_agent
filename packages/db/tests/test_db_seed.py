"""The demo seed (SPEC-03 acceptance, R03-4, R03-5; needs Docker)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from lanyard_db.identity import IdentityCipher
from lanyard_db.seed.__main__ import main as seed_main
from lanyard_db.seed.config import load_seed_config
from lanyard_db.seed.demo import build_demo
from lanyard_db.seed.writer import SeedConflictError, seed_database
from lanyard_db.settings import DatabaseSettings
from sqlalchemy import Engine, text

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
TODAY = date(2026, 11, 27)
PASSWORDS = {
    "dilini@talentbridge.example.test": "test-password-dilini",
    "tom@talentbridge.example.test": "test-password-tom",
    "anjali@talentbridge.example.test": "test-password-anjali",
    "admin@talentbridge.example.test": "test-password-admin",
}
CIPHER = IdentityCipher.from_secrets("test-encryption-secret", "test-hash-secret-value")
SEEDED_TABLES = (
    "tenants",
    "clients",
    "client_settings_versions",
    "client_contacts",
    "rule_sets",
    "requirements",
    "email_templates",
    "users",
    "user_client_assignments",
    "candidates",
    "placements",
)


def _seed(engine: Engine, root: Path = REPO_ROOT, *, twist: bool = False) -> None:
    config = load_seed_config(root, env={})
    demo = build_demo(TODAY, twist=twist, env={})
    with engine.begin() as connection:
        seed_database(connection, config, demo, cipher=CIPHER, passwords=PASSWORDS)


def _counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608
            for table in SEEDED_TABLES
        }


def test_seeding_twice_leaves_one_copy_of_everything(connect: Callable[..., Engine]) -> None:
    engine = connect()
    _seed(engine)
    first = _counts(engine)
    assert first == {
        "tenants": 1,
        "clients": 3,
        "client_settings_versions": 3,
        "client_contacts": 3,
        "rule_sets": 5,
        "requirements": 10,
        "email_templates": 11,
        "users": 4,
        "user_client_assignments": 3,
        "candidates": 3,
        "placements": 3,
    }
    _seed(engine)
    assert _counts(engine) == first


def test_the_seed_holds_the_demo_placements(connect: Callable[..., Engine]) -> None:
    engine = connect()
    _seed(engine)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.full_name, p.client_id, p.start_date, p.status FROM placements p "
                "JOIN candidates c ON c.id = p.candidate_id ORDER BY p.external_ref"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        ("Kasun Perera", "lumio", date(2026, 12, 11), "active"),
        ("Priya Suresh Nair", "northbank", date(2026, 11, 30), "active"),
        ("Nimal Silva", "lumio", date(2025, 9, 28), "completed"),
    ]


def test_the_twist_scenario_adds_kasun_at_northbank(connect: Callable[..., Engine]) -> None:
    engine = connect()
    _seed(engine)
    _seed(engine, twist=True)
    with engine.connect() as connection:
        clients = (
            connection.execute(
                text(
                    "SELECT p.client_id FROM placements p "
                    "JOIN candidates c ON c.id = p.candidate_id "
                    "WHERE c.external_ref = 'CA-0001' ORDER BY p.client_id"
                )
            )
            .scalars()
            .all()
        )
    assert clients == ["lumio", "northbank"]


def test_passwords_are_argon2id_and_identity_numbers_are_encrypted(
    connect: Callable[..., Engine],
) -> None:
    engine = connect()
    _seed(engine)
    with engine.connect() as connection:
        password_hash = connection.execute(
            text("SELECT password_hash FROM users WHERE email = 'dilini@talentbridge.example.test'")
        ).scalar_one()
        kasun = connection.execute(
            text("SELECT nic_ciphertext, nic_hmac FROM candidates WHERE external_ref = 'CA-0001'")
        ).one()
    assert password_hash.startswith("$argon2id$")
    assert PasswordHasher().verify(password_hash, "test-password-dilini")
    assert b"199701234567" not in bytes(kasun.nic_ciphertext)
    assert CIPHER.decrypt(bytes(kasun.nic_ciphertext)) == "199701234567"
    assert bytes(kasun.nic_hmac) == CIPHER.keyed_hash("1997 0123 4567")


def test_a_reseed_keeps_password_hashes_and_ciphertexts(connect: Callable[..., Engine]) -> None:
    engine = connect()
    query = text(
        "SELECT u.password_hash, c.nic_ciphertext FROM users u, candidates c "
        "WHERE u.email = 'dilini@talentbridge.example.test' AND c.external_ref = 'CA-0001'"
    )
    _seed(engine)
    with engine.connect() as connection:
        before = tuple(connection.execute(query).one())
    _seed(engine)
    with engine.connect() as connection:
        assert tuple(connection.execute(query).one()) == before


def test_changed_settings_get_a_new_version(connect: Callable[..., Engine], tmp_path: Path) -> None:
    engine = connect()
    _seed(engine)
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    path = tmp_path / "config/clients/lumio/settings.yaml"
    path.write_text(path.read_text().replace("chase_limit: 3", "chase_limit: 4"))
    _seed(engine, tmp_path)
    with engine.connect() as connection:
        version = connection.execute(
            text(
                "SELECT settings_version, settings ->> 'chase_limit' "
                "FROM clients WHERE id = 'lumio'"
            )
        ).one()
        history = (
            connection.execute(
                text(
                    "SELECT version FROM client_settings_versions "
                    "WHERE client_id = 'lumio' ORDER BY 1"
                )
            )
            .scalars()
            .all()
        )
    assert tuple(version) == (2, "4")
    assert history == [1, 2]


def test_a_changed_rule_set_needs_a_new_version(
    connect: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = connect()
    _seed(engine)
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    path = tmp_path / "config/clients/orbit/rules.yaml"
    path.write_text(path.read_text().replace("max_age_days: 183", "max_age_days: 90"))
    with pytest.raises(
        SeedConflictError, match=r"orbit/rules\.yaml: rule set orbit/client version 1"
    ):
        _seed(engine, tmp_path)
    path.write_text(path.read_text().replace("version: 1", "version: 2"))
    _seed(engine, tmp_path)
    with engine.connect() as connection:
        versions = (
            connection.execute(
                text("SELECT version FROM rule_sets WHERE scope = 'orbit' ORDER BY 1")
            )
            .scalars()
            .all()
        )
    assert versions == [1, 2]


def test_an_unknown_destination_fails_the_seed_and_writes_nothing(
    migrated_database: DatabaseSettings,
    connect: Callable[..., Engine],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    shutil.copytree(REPO_ROOT / "config", tmp_path / "config")
    path = tmp_path / "config/clients/orbit/settings.yaml"
    path.write_text(path.read_text().replace("[mcp_ticket, slack]", "[mcp_ticket, fax]"))
    env = {
        "POSTGRES_HOST": migrated_database.host,
        "POSTGRES_HOST_PORT": str(migrated_database.port),
        "POSTGRES_DB": migrated_database.database,
        "POSTGRES_ADMIN_USER": migrated_database.admin_user,
        "POSTGRES_ADMIN_PASSWORD": migrated_database.admin_password,
        "IDENTITY_ENCRYPTION_KEY": "test-encryption-secret",
        "IDENTITY_HASH_KEY": "test-hash-secret-value",
        "DEMO_DILINI_PASSWORD": "test-password-dilini",
        "DEMO_LONDON_COORDINATOR_PASSWORD": "test-password-tom",
        "DEMO_COMPLIANCE_LEAD_PASSWORD": "test-password-anjali",
        "DEMO_ADMIN_PASSWORD": "test-password-admin",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert seed_main(["--root", str(tmp_path), "--today", TODAY.isoformat()]) == 1
    error = capsys.readouterr().err
    assert "nothing written" in error
    assert "config/clients/orbit/settings.yaml" in error
    assert "handoff_destinations[1]" in error
    assert all(count == 0 for count in _counts(connect()).values())

    path.write_text(path.read_text().replace("[mcp_ticket, fax]", "[mcp_ticket, slack]"))
    assert seed_main(["--root", str(tmp_path), "--today", TODAY.isoformat()]) == 0
    assert _counts(connect())["placements"] == 3
