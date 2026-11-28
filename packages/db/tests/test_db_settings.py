"""Database connection settings from the environment: no database needed."""

from __future__ import annotations

import pytest
from lanyard_db.settings import DatabaseSettings, SettingsMissingError, service_role_passwords


def test_database_settings_come_from_the_environment() -> None:
    env = {
        "POSTGRES_DB": "lanyard",
        "POSTGRES_ADMIN_USER": "lanyard_admin",
        "POSTGRES_ADMIN_PASSWORD": "pw",
        "POSTGRES_HOST_PORT": "5433",
    }
    settings = DatabaseSettings.from_env(env)
    assert settings.url().render_as_string(hide_password=False) == (
        "postgresql+psycopg://lanyard_admin:pw@127.0.0.1:5433/lanyard"
    )
    assert settings.url("lanyard_api", "x").username == "lanyard_api"
    with pytest.raises(SettingsMissingError, match="POSTGRES_DB"):
        DatabaseSettings.from_env({})


def test_service_role_names_are_fixed_by_the_migrations() -> None:
    env = {
        "POSTGRES_API_PASSWORD": "a",
        "POSTGRES_WORKFLOW_PASSWORD": "b",
        "POSTGRES_INGESTION_PASSWORD": "c",
    }
    assert service_role_passwords(env)["lanyard_api"] == "a"
    with pytest.raises(SettingsMissingError, match="migrations create the role 'lanyard_api'"):
        service_role_passwords({**env, "POSTGRES_API_USER": "api"})


def test_the_mcp_role_password_is_optional() -> None:
    env = {
        "POSTGRES_API_PASSWORD": "a",
        "POSTGRES_WORKFLOW_PASSWORD": "b",
        "POSTGRES_INGESTION_PASSWORD": "c",
    }
    assert "lanyard_mcp" not in service_role_passwords(env)
    assert service_role_passwords({**env, "POSTGRES_MCP_PASSWORD": "d"})["lanyard_mcp"] == "d"
