"""SPEC-19 commits 4 to 6 against a real Postgres and the fake Orbit MCP server over HTTP:
discovery, allow-lists, description pinning, and Orbit's ticket through the action runner
(R19-3: bounded, audited, exactly once)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_contracts.common import ActionType
from lanyard_contracts.events import (
    ActionRequested,
    ActionRequestedEnvelope,
    UpdateClientSystemAction,
    build_envelope,
)
from lanyard_fake_orbit_mcp.testing import free_port, serve_in_thread
from lanyard_workflow.actions.adapters.base import NotPerformed
from lanyard_workflow.actions.adapters.client_system import ClientSystemAdapter
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.mcp.gateway import GatewaySettings, McpGateway, ToolNotAllowed
from lanyard_workflow.mcp.rpc import DiscoverRpc
from lanyard_workflow.mcp.transport import ServerUnreachable, description_sha256
from pipeline_kit import configure_clients
from py_common.messaging.consumer import MessageContext
from py_common.messaging.topology import RETRY_LIMIT
from workflow_testkit import TENANT, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration

TOKEN = "test-orbit-token"  # noqa: S105 - a test value
CASE = "TB-2026-9001"
FAST = GatewaySettings(timeout_s=3.0, retries=1, backoff_s=0.05)


def _execute(env: Env, sql: str, **params: Any) -> None:
    from sqlalchemy import text

    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(text(sql), {"t": TENANT, **params})


def secrets(reference: str) -> str:
    assert reference == "secret://orbit-mcp"
    return TOKEN


def register(env: Env, url: str) -> uuid.UUID:
    connection = uuid.uuid4()
    _execute(
        env,
        "INSERT INTO mcp_connections (id, tenant_id, name, url, credential_ref) "
        "VALUES (:id, :t, 'orbit-tickets', :url, 'secret://orbit-mcp')",
        id=connection,
        url=url,
    )
    return connection


def grant(env: Env, connection: uuid.UUID, tool: str, sha: str, client: str = "orbit") -> None:
    _execute(
        env,
        "INSERT INTO mcp_tool_grants (tenant_id, connection_id, client_id, tool_name, "
        "description_sha256, approval, enabled) VALUES (:t, :c, :client, :tool, :sha, "
        "'automatic', true)",
        c=connection,
        client=client,
        tool=tool,
        sha=sha,
    )


def orbit_ready_case(env: Env) -> str:
    configure_clients(env.admin)
    candidate, placement = uuid.uuid4(), uuid.uuid4()
    _execute(
        env,
        "INSERT INTO candidates (id, tenant_id, external_ref, full_name, email) "
        "VALUES (:id, :t, 'CA-77', 'Amaya Fernando', 'amaya.fernando@example.test')",
        id=candidate,
    )
    _execute(
        env,
        "INSERT INTO placements (id, tenant_id, external_ref, candidate_id, client_id, role, "
        "contract_type, country, start_date) VALUES (:id, :t, 'PL-77', :c, 'orbit', "
        "'RF Engineer', 'contractor', 'LK', :start)",
        id=placement,
        c=candidate,
        start=date.today() + timedelta(days=10),
    )
    _execute(
        env,
        "INSERT INTO cases (id, tenant_id, client_id, placement_id, candidate_id, start_date, "
        "state) VALUES (:id, :t, 'orbit', :p, :c, :start, 'ready')",
        id=CASE,
        p=placement,
        c=candidate,
        start=date.today() + timedelta(days=10),
    )
    return CASE


def ticket_action(connection: uuid.UUID, key: str) -> ActionRequestedEnvelope:
    action = UpdateClientSystemAction(
        connection_id=connection,
        tool_name="create_ticket",
        arguments={
            "case_id": CASE,
            "candidate_name": "Amaya Fernando",
            "role": "RF Engineer",
            "start_date": "2026-12-01",
        },
    )
    envelope = build_envelope(
        ActionRequested(action_id=uuid.uuid5(uuid.NAMESPACE_URL, key), action=action),
        tenant_id=TENANT,
        idempotency_key=key,
        case_id=CASE,
    )
    assert isinstance(envelope, ActionRequestedEnvelope)
    return envelope


async def deliver(env: Env, runner: ActionRunner, envelope: Any, attempt: int = 0) -> None:
    async with env.db.transaction(TENANT) as conn:
        await runner.handle(MessageContext(envelope, conn, attempt, "action.requested"))


async def test_discovery_stores_every_description_by_hash(env: Env) -> None:
    with serve_in_thread(TOKEN) as orbit:
        connection = register(env, orbit.url)
        gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
        tools = await gateway.discover(TENANT, connection)
    assert {t.name for t in tools} == {"create_ticket", "get_ticket"}
    stored = rows(
        env.admin,
        "SELECT tool_name, description_sha256, description, current, read_only "
        "FROM mcp_tool_descriptions ORDER BY tool_name",
    )
    assert [(s.tool_name, s.current) for s in stored] == [
        ("create_ticket", True),
        ("get_ticket", True),
    ]
    assert all(s.description_sha256 == description_sha256(s.description) for s in stored)
    assert scalar(env.admin, "SELECT status FROM mcp_connections") == "discovered"


async def test_the_discover_rpc_answers_with_the_tools_for_review(env: Env) -> None:
    import json

    with serve_in_thread(TOKEN) as orbit:
        connection = register(env, orbit.url)
        rpc = DiscoverRpc(McpGateway(env.db, settings=FAST, secrets=secrets))
        body = json.loads(
            await rpc(TENANT, json.dumps({"connection_id": str(connection)}).encode())
        )
    assert body["connection_id"] == str(connection)
    assert {t["name"] for t in body["tools"]} == {"create_ticket", "get_ticket"}


async def test_a_tool_that_is_not_allow_listed_is_never_called(env: Env) -> None:
    with serve_in_thread(TOKEN) as orbit:
        connection = register(env, orbit.url)
        gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
        with pytest.raises(ToolNotAllowed):
            await gateway.call(
                TENANT,
                connection_id=connection,
                client_id="orbit",
                tool_name="create_ticket",
                arguments={},
            )
        assert orbit.store.all() == []


async def test_a_changed_description_disables_the_tool_until_approved_again(env: Env) -> None:
    port = free_port()
    with serve_in_thread(TOKEN, port=port) as orbit:
        connection = register(env, orbit.url)
        gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
        tools = {t.name: t for t in await gateway.discover(TENANT, connection)}
        grant(env, connection, "create_ticket", tools["create_ticket"].description_sha256)
    # The server comes back with a different description for the same tool.
    with serve_in_thread(TOKEN, port=port, description_variant="changed") as changed:
        with pytest.raises(ToolNotAllowed, match="description changed"):
            await gateway.call(
                TENANT,
                connection_id=connection,
                client_id="orbit",
                tool_name="create_ticket",
                arguments={"case_id": CASE, "candidate_name": "A", "role": "R", "start_date": "x"},
            )
        assert changed.store.all() == []
    assert scalar(env.admin, "SELECT enabled FROM mcp_tool_grants") is False
    texts = rows(
        env.admin,
        "SELECT current FROM mcp_tool_descriptions WHERE tool_name = 'create_ticket' "
        "ORDER BY first_seen_at",
    )
    assert [t.current for t in texts] == [False, True]  # both kept, for side-by-side review


async def test_orbits_ready_case_creates_exactly_one_ticket(env: Env) -> None:
    orbit_ready_case(env)
    with serve_in_thread(TOKEN) as orbit:
        connection = register(env, orbit.url)
        gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
        tools = {t.name: t for t in await gateway.discover(TENANT, connection)}
        grant(env, connection, "create_ticket", tools["create_ticket"].description_sha256)
        runner = ActionRunner(
            env.db, {ActionType.UPDATE_CLIENT_SYSTEM: ClientSystemAdapter(gateway)}
        )
        key = f"{CASE}:update_client_system:ticket:v1"
        envelope = ticket_action(connection, key)
        await deliver(env, runner, envelope)
        await deliver(env, runner, envelope.model_copy(update={"message_id": uuid.uuid4()}))
        assert len(orbit.store.all()) == 1
        ticket = orbit.store.all()[0]
        assert ticket.idempotency_key == key
    run = rows(
        env.admin, "SELECT status, external_id FROM action_runs WHERE idempotency_key = :k", k=key
    )
    assert [(r.status, r.external_id) for r in run] == [("succeeded", ticket.ticket_id)]
    history = [
        r.type for r in rows(env.admin, "SELECT type FROM case_events WHERE case_id = :c", c=CASE)
    ]
    assert history.count("mcp_call") == 1 and history.count("action_completed") == 1


async def test_with_orbit_down_the_case_goes_to_review_and_a_later_retry_makes_one_ticket(
    env: Env,
) -> None:
    orbit_ready_case(env)
    port = free_port()
    with serve_in_thread(TOKEN, port=port) as orbit:
        connection = register(env, orbit.url)
        gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
        tools = {t.name: t for t in await gateway.discover(TENANT, connection)}
        grant(env, connection, "create_ticket", tools["create_ticket"].description_sha256)
    runner = ActionRunner(env.db, {ActionType.UPDATE_CLIENT_SYSTEM: ClientSystemAdapter(gateway)})
    key = f"{CASE}:update_client_system:ticket:v1"
    envelope = ticket_action(connection, key)
    # The server is stopped: each attempt retries inside the gateway, then the message retries.
    for attempt in range(RETRY_LIMIT):
        with pytest.raises(NotPerformed):
            await deliver(env, runner, envelope, attempt=attempt)
        assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=CASE) == "ready"
    with pytest.raises(NotPerformed):
        await deliver(env, runner, envelope, attempt=RETRY_LIMIT)
    assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=CASE) == "needs_review"
    reasons = scalar(
        env.admin,
        "SELECT reasons FROM decisions WHERE case_id = :c ORDER BY created_at DESC LIMIT 1",
        c=CASE,
    )
    assert [r["code"] for r in reasons] == ["CLIENT_SYSTEM_FAILED"]
    # Orbit is back; the dead-lettered message is replayed: one ticket.
    with serve_in_thread(TOKEN, port=port) as back:
        await deliver(env, runner, envelope.model_copy(update={"message_id": uuid.uuid4()}))
        await deliver(env, runner, envelope.model_copy(update={"message_id": uuid.uuid4()}))
        assert len(back.store.all()) == 1


async def test_an_unreachable_server_is_reported_as_unreachable(env: Env) -> None:
    connection = register(env, f"http://127.0.0.1:{free_port()}/mcp")
    gateway = McpGateway(env.db, settings=FAST, secrets=secrets)
    with pytest.raises(ServerUnreachable):
        await gateway.discover(TENANT, connection)
    assert scalar(env.admin, "SELECT last_error FROM mcp_connections") is not None
