"""Settings, telemetry helpers and tenant guarding: no database needed."""

from __future__ import annotations

import asyncio

import pytest
from py_common.db import Database, MissingTenantError, current_tenant, tenant_context
from py_common.settings import (
    PostgresSettings,
    RabbitMQSettings,
    ServiceSettings,
    postgres_url,
    rabbitmq_url,
    s3_credentials,
)
from py_common.telemetry import continue_trace, current_trace_ids, current_traceparent


def test_postgres_url_uses_the_roles_own_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    monkeypatch.setenv("POSTGRES_DB", "lanyard")
    monkeypatch.setenv("POSTGRES_WORKFLOW_USER", "lanyard_workflow")
    monkeypatch.setenv("POSTGRES_WORKFLOW_PASSWORD", "wf-secret")
    url = postgres_url("WORKFLOW")
    assert url.render_as_string(hide_password=False) == (
        "postgresql+psycopg://lanyard_workflow:wf-secret@postgres:5432/lanyard"
    )


def test_the_local_host_port_is_used_when_no_internal_port_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.setenv("POSTGRES_HOST_PORT", "5433")
    assert PostgresSettings().port == 5433
    monkeypatch.setenv("RABBITMQ_AMQP_HOST_PORT", "5673")
    monkeypatch.delenv("RABBITMQ_PORT", raising=False)
    assert RabbitMQSettings().port == 5673


def test_rabbitmq_url_uses_the_service_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RABBITMQ_HOST", "rabbitmq")
    monkeypatch.setenv("RABBITMQ_PORT", "5672")
    monkeypatch.setenv("RABBITMQ_VHOST", "lanyard")
    monkeypatch.setenv("RABBITMQ_RELAY_PASSWORD", "p@ss/word")
    monkeypatch.delenv("RABBITMQ_RELAY_USER", raising=False)
    assert rabbitmq_url("relay") == "amqp://lanyard_relay:p%40ss%2Fword@rabbitmq:5672/lanyard"


def test_missing_credentials_fail_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("POSTGRES_INGESTION_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="password"):
        postgres_url("INGESTION")


def test_s3_credentials_and_service_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_SCAN_ACCESS_KEY", "scan-key")
    monkeypatch.setenv("S3_SCAN_SECRET_KEY", "scan-secret")
    credentials = s3_credentials("scan")
    assert credentials.access_key.get_secret_value() == "scan-key"
    assert "scan-secret" not in repr(credentials)
    monkeypatch.setenv("LANYARD_TENANTS", "talentbridge, rival")
    monkeypatch.setenv("LANYARD_LOG_LEVEL", "debug")
    settings = ServiceSettings()
    assert settings.tenant_ids() == ["talentbridge", "rival"]
    assert settings.log_level == "DEBUG"


def test_database_calls_without_a_tenant_raise_before_connecting() -> None:
    db = Database("postgresql+psycopg://nobody:nothing@127.0.0.1:1/none")

    async def call() -> None:
        async with db.transaction():
            pass

    with pytest.raises(MissingTenantError, match="no tenant context"):
        asyncio.run(call())
    with pytest.raises(MissingTenantError, match="invalid tenant"):
        asyncio.run(_open(db, "Robert'); DROP TABLE cases;--"))
    asyncio.run(db.dispose())


async def _open(db: Database, tenant: str) -> None:
    async with db.transaction(tenant):
        pass


def test_tenant_context_binds_and_unbinds() -> None:
    with pytest.raises(MissingTenantError):
        current_tenant()
    with tenant_context("talentbridge"):
        assert current_tenant() == "talentbridge"
        with tenant_context("rival"):
            assert current_tenant() == "rival"
        assert current_tenant() == "talentbridge"
    with pytest.raises(MissingTenantError):
        current_tenant()


def test_telemetry_is_a_no_op_but_carries_traceparent() -> None:
    assert current_trace_ids() == (None, None)
    assert current_traceparent() is None
    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    with continue_trace(parent):
        assert current_trace_ids() == ("4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7")
        assert current_traceparent() == parent
    assert current_trace_ids() == (None, None)
