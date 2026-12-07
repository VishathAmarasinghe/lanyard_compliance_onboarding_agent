"""SPEC-32 against a real Postgres and fake MCP servers over HTTP (`mcp_fakes`): every sign-in
kind, OAuth with refresh, discovery and drift, per-client switches, the agent's read tools and
the injection flag, no write tool for a model, and a mapped write action that runs once."""

from __future__ import annotations

import json
import time
import uuid
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_agent_tools import RunRecorder
from lanyard_contracts.common import ActionType
from lanyard_contracts.events import (
    ActionRequested,
    ActionRequestedEnvelope,
    UpdateClientSystemAction,
    build_envelope,
)
from lanyard_contracts.mcp import McpDiscoverResponse
from lanyard_workflow.actions import client_actions
from lanyard_workflow.actions.adapters.client_system import ClientSystemAdapter
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.mcp import registry, sealing
from lanyard_workflow.mcp.agent_tools import McpToolset
from lanyard_workflow.mcp.auth import NeedsSignIn, OAuthTokens, store_tokens
from lanyard_workflow.mcp.gateway import CallBudget, McpGateway, RateLimited, ToolNotAllowed
from lanyard_workflow.mcp.mapping import CaseValues
from lanyard_workflow.mcp.oauth import OAuthFlow
from lanyard_workflow.mcp.outside import record_outside
from lanyard_workflow.mcp.rpc import DiscoverRpc
from lanyard_workflow.mcp.settings import McpSettings
from mcp_fakes import API_KEY, HEADERS, TOKEN, follow_authorize, serve_fake
from pipeline_kit import configure_clients
from py_common.messaging.consumer import MessageContext
from workflow_testkit import TENANT, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration

CASE = "TB-2026-9001"
KEY = sealing.token_key(sealing.EXAMPLE_KEY)


def secrets(reference: str) -> str:
    assert reference == "secret://mcp-token-key"
    return sealing.EXAMPLE_KEY


def gateway(env: Env, **overrides: Any) -> McpGateway:
    settings = McpSettings.model_validate(
        {
            "MCP_ALLOW_PRIVATE_HOSTS": "127.0.0.1",
            "MCP_RETRIES": 1,
            "MCP_BACKOFF_S": 0.05,
            "MCP_TIMEOUT_S": 5,
            "MCP_PIN_CACHE_S": 0,
            **overrides,
        }
    )
    return McpGateway(env.db, settings, secrets=secrets)


def _execute(env: Env, sql: str, **params: Any) -> Any:
    from sqlalchemy import text

    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        return conn.execute(text(sql), {"t": TENANT, **params})


def register(
    env: Env,
    url: str,
    *,
    kind: str = "none",
    name: str = "specimen-registry",
    transport: str = "streamable_http",
    config: dict[str, Any] | None = None,
    secret: dict[str, Any] | None = None,
) -> uuid.UUID:
    connection = uuid.uuid4()
    sealed = sealing.seal(json.dumps(secret), KEY, TENANT, connection, "secret") if secret else None
    _execute(
        env,
        "INSERT INTO mcp_connections (id, tenant_id, name, url, transport, auth_kind, "
        "auth_config, secret_sealed) VALUES (:id, :t, :name, :url, :transport, :kind, "
        "CAST(:config AS jsonb), :sealed)",
        id=connection,
        name=name,
        url=url,
        transport=transport,
        kind=kind,
        config=json.dumps(config or {}),
        sealed=sealed,
    )
    return connection


def approve(env: Env, connection: uuid.UUID, tool: str, kind: str, *clients: str) -> uuid.UUID:
    row = _execute(
        env,
        "UPDATE mcp_tools SET state = 'approved', approved_kind = :kind, "
        "approved_group = 'checks', approved_sha256 = contract_sha256, "
        # What the API's approval stores, for the side-by-side view of a later change.
        "approved_contract = jsonb_build_object('description', description, 'input_schema', "
        "input_schema, 'annotations', annotations) "
        "WHERE connection_id = :c AND name = :n RETURNING id",
        c=connection,
        n=tool,
        kind=kind,
    ).first()
    for client in clients:
        _execute(
            env,
            "INSERT INTO tool_enablement (tenant_id, client_id, mcp_tool_id, enabled) "
            "VALUES (:t, :client, :tool, true)",
            client=client,
            tool=row.id,
        )
    return uuid.UUID(str(row.id))


def tool_state(env: Env, connection: uuid.UUID, tool: str) -> str:
    return str(
        _execute(
            env,
            "SELECT state FROM mcp_tools WHERE connection_id = :c AND name = :n",
            c=connection,
            n=tool,
        ).scalar_one()
    )


@pytest.mark.parametrize(
    ("kind", "transport", "config", "secret"),
    [
        ("none", "streamable_http", {}, None),
        ("bearer", "streamable_http", {}, {"token": TOKEN}),
        ("api_key", "streamable_http", {"header": "X-API-Key", "prefix": None}, {"value": API_KEY}),
        ("headers", "streamable_http", {"header_names": list(HEADERS)}, {"headers": HEADERS}),
        ("bearer", "sse", {}, {"token": TOKEN}),
    ],
)
async def test_each_sign_in_connects_discovers_and_calls(
    env: Env, kind: str, transport: str, config: dict[str, Any], secret: dict[str, Any] | None
) -> None:
    configure_clients(env.admin)
    with serve_fake(kind, transport=transport) as fake:
        connection = register(
            env, fake.url, kind=kind, transport=transport, config=config, secret=secret
        )
        gw = gateway(env)
        outcome = await gw.discover(TENANT, connection)
        assert outcome.error is None, outcome.error
        assert outcome.state == "connected"
        assert len(outcome.sync.new) == 3
        assert outcome.review_requested
        assert (
            scalar(
                env.admin, "SELECT count(*) FROM outbox WHERE event_type = 'mcp.review.requested'"
            )
            >= 1
        )
        tool = approve(env, connection, "lookup_licence", "read", "lumio")
        result = await gw.call(
            TENANT,
            tool_id=tool,
            client_id="lumio",
            caller="agent",
            arguments={"licence_number": "N-1"},
        )
        assert (result.structured or {}).get("status") == "active"
        assert fake.state.calls["lookup_licence"] == 1
        logged = scalar(env.admin, "SELECT outcome FROM mcp_calls ORDER BY created_at DESC LIMIT 1")
        assert logged == "ok"


async def test_a_wrong_secret_needs_sign_in(env: Env) -> None:
    with serve_fake("bearer") as fake:
        connection = register(env, fake.url, kind="bearer", secret={"token": "wrong-token-value"})
        outcome = await gateway(env).discover(TENANT, connection)
        assert outcome.state == "needs_sign_in"
        assert outcome.error and "refused the sign-in" in outcome.error


async def test_oauth_signs_in_refreshes_once_and_needs_sign_in_when_refused(env: Env) -> None:
    configure_clients(env.admin)
    with serve_fake("oauth") as fake:
        connection = register(env, fake.url, kind="oauth")
        gw = gateway(env)
        flow = OAuthFlow(env.db, gw.store)
        url = await flow.start(TENANT, connection, "http://127.0.0.1:9/callback", None)
        assert "code_challenge" in url and "S256" in url
        callback = follow_authorize(url)
        signed = await flow.finish(
            TENANT, state=callback["state"], code=callback["code"], error=None, iss=callback["iss"]
        )
        assert signed == connection
        # A sign-in link is used once.
        with pytest.raises(Exception, match="expired or was already used"):
            await flow.finish(
                TENANT, state=callback["state"], code=callback["code"], error=None, iss=None
            )
        outcome = await gw.discover(TENANT, connection)
        assert outcome.state == "connected", outcome.error
        tool = approve(env, connection, "lookup_licence", "read", "lumio")

        # An expired access token is refreshed before the call.
        async with env.db.transaction(TENANT) as conn:
            row = await registry.load_connection(conn, connection)
            tokens = gw.store.tokens_of(row)
            assert tokens is not None
            await store_tokens(
                conn,
                gw.store,
                row,
                OAuthTokens(tokens.access_token, tokens.refresh_token, time.time() - 10, None),
            )
        await gw.call(
            TENANT,
            tool_id=tool,
            client_id="lumio",
            caller="agent",
            arguments={"licence_number": "N"},
        )
        assert fake.state.refreshed == 1

        # The server forgets the token and refuses to refresh: Needs sign-in.
        fake.state.access.clear()
        fake.state.refuse_refresh = True
        with pytest.raises(NeedsSignIn):
            await gw.call(
                TENANT,
                tool_id=tool,
                client_id="lumio",
                caller="agent",
                arguments={"licence_number": "N"},
            )
        assert (
            _execute(
                env, "SELECT status FROM mcp_connections WHERE id = :c", c=connection
            ).scalar_one()
            == "needs_sign_in"
        )


async def test_a_changed_tool_is_switched_off_and_never_reached(env: Env) -> None:
    configure_clients(env.admin)
    with serve_fake("none") as original:
        connection = register(env, original.url)
        gw = gateway(env)
        await gw.discover(TENANT, connection)
        tool = approve(env, connection, "lookup_licence", "read", "lumio")
    with serve_fake("none", variant="changed") as changed:
        _execute(
            env, "UPDATE mcp_connections SET url = :u WHERE id = :c", u=changed.url, c=connection
        )
        with pytest.raises(ToolNotAllowed, match="changed since it was approved"):
            await gw.call(
                TENANT,
                tool_id=tool,
                client_id="lumio",
                caller="agent",
                arguments={"licence_number": "N"},
            )
        assert changed.state.calls.get("lookup_licence", 0) == 0
        assert tool_state(env, connection, "lookup_licence") == "changed"
        approved = _execute(
            env, "SELECT approved_contract FROM mcp_tools WHERE id = :id", id=tool
        ).scalar_one()
        assert approved is not None  # the old version, for the side-by-side view
        # The next call is refused before anything is sent: the tool is not approved.
        with pytest.raises(ToolNotAllowed, match="not approved"):
            await gw.call(
                TENANT,
                tool_id=tool,
                client_id="lumio",
                caller="agent",
                arguments={"licence_number": "N"},
            )
        assert changed.state.calls.get("lookup_licence", 0) == 0


async def test_read_tools_are_offered_per_client_and_results_are_fenced_and_scanned(
    env: Env,
) -> None:
    configure_clients(env.admin)
    with serve_fake("none", variant="injection") as fake:
        connection = register(env, fake.url)
        gw = gateway(env)
        await gw.discover(TENANT, connection)
        approve(env, connection, "lookup_licence", "read", "lumio")
        approve(env, connection, "create_ticket", "write", "lumio")
        async with env.db.transaction(TENANT) as conn:
            lumio = await registry.enabled_tools(conn, "lumio", kind="read")
            northbank = await registry.enabled_tools(conn, "northbank", kind="read")
        assert [t.tool.name for t in lumio] == ["lookup_licence"]
        assert northbank == []

        recorder = RunRecorder()
        toolset = McpToolset(
            gateway=gw,
            tools=lumio,
            tenant_id=TENANT,
            client_id="lumio",
            case_id=None,
            caller="agent",
            budget=CallBudget(1),
            values=CaseValues,
            on_call=lambda call: record_outside(recorder, call),
        )
        [lc_tool] = toolset.langchain_tools()
        assert lc_tool.name == "mcp__specimen-registry__lookup_licence"
        answer = await lc_tool.ainvoke({"licence_number": "N-7"})
        assert answer.startswith(
            '<outside_tool_result tool="mcp__specimen-registry__lookup_licence"'
        )
        assert "treated as data" in answer
        assert any(c.check == "security" for c in recorder.checks.values())
        assert recorder.tool_errors == []  # an outside tool never forces review by itself
        # The run's budget is one call.
        second = await lc_tool.ainvoke({"licence_number": "N-8"})
        assert second.startswith("Not available")


async def test_no_model_calls_a_write_tool(env: Env) -> None:
    configure_clients(env.admin)
    with serve_fake("none") as fake:
        connection = register(env, fake.url)
        gw = gateway(env)
        await gw.discover(TENANT, connection)
        write = approve(env, connection, "create_ticket", "write", "lumio")
        read = approve(env, connection, "lookup_licence", "read", "lumio")
        for caller in ("agent", "copilot"):
            with pytest.raises(ToolNotAllowed, match="write tool"):
                await gw.call(TENANT, tool_id=write, client_id="lumio", caller=caller, arguments={})
        with pytest.raises(ToolNotAllowed, match="read tool"):
            await gw.call(TENANT, tool_id=read, client_id="lumio", caller="action", arguments={})
        with pytest.raises(ToolNotAllowed, match="not switched on"):
            await gw.call(TENANT, tool_id=read, client_id="northbank", caller="agent", arguments={})
        assert fake.state.calls == {}


async def test_the_rate_limit_refuses_before_calling(env: Env) -> None:
    configure_clients(env.admin)
    with serve_fake("none") as fake:
        connection = register(env, fake.url)
        gw = gateway(env)
        await gw.discover(TENANT, connection)
        tool = approve(env, connection, "lookup_licence", "read", "lumio")
        _execute(env, "UPDATE mcp_tools SET rate_per_minute = 1 WHERE id = :id", id=tool)
        await gw.call(
            TENANT,
            tool_id=tool,
            client_id="lumio",
            caller="agent",
            arguments={"licence_number": "N"},
        )
        with pytest.raises(RateLimited):
            await gw.call(
                TENANT,
                tool_id=tool,
                client_id="lumio",
                caller="agent",
                arguments={"licence_number": "N"},
            )
        assert fake.state.calls["lookup_licence"] == 1


async def test_the_discover_rpc_answers_with_what_changed(env: Env) -> None:
    with serve_fake("none") as fake:
        connection = register(env, fake.url)
        body = json.dumps({"connection_id": str(connection)}).encode()
        answer = McpDiscoverResponse.model_validate_json(
            await DiscoverRpc(gateway(env))(TENANT, body)
        )
        assert answer.tools_found == 3 and answer.new == 3 and answer.review_requested
        again = McpDiscoverResponse.model_validate_json(
            await DiscoverRpc(gateway(env))(TENANT, body)
        )
        assert again.new == 0 and again.changed == 0


def orbit_case(env: Env) -> str:
    configure_clients(env.admin)
    candidate, placement = uuid.uuid4(), uuid.uuid4()
    start = date.today() + timedelta(days=10)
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
        start=start,
    )
    _execute(
        env,
        "INSERT INTO cases (id, tenant_id, client_id, placement_id, candidate_id, start_date, "
        "state) VALUES (:id, :t, 'orbit', :p, :c, :start, 'ready')",
        id=CASE,
        p=placement,
        c=candidate,
        start=start,
    )
    return CASE


async def test_orbits_mapped_action_opens_one_ticket_with_values_from_the_case(env: Env) -> None:
    case = orbit_case(env)
    with serve_fake("none") as fake:
        # Orbit's settings name the connection `orbit-tickets` and map four inputs from the case.
        connection = register(env, fake.url, name="orbit-tickets")
        gw = gateway(env)
        await gw.discover(TENANT, connection)
        approve(env, connection, "create_ticket", "write", "orbit")
        async with env.db.transaction(TENANT) as conn:
            settings = await client_actions.client_settings(conn, "orbit")
            planned = await client_actions.plan_on_request(
                conn, case, "orbit", settings, "starter-ticket", uuid.uuid4()
            )
        assert not isinstance(planned, str), planned
        assert isinstance(planned.params, UpdateClientSystemAction)
        assert planned.params.arguments == {
            "case_id": case,
            "candidate_name": "Amaya Fernando",
            "role": "RF Engineer",
            "start_date": (date.today() + timedelta(days=10)).isoformat(),
        }
        envelope = build_envelope(
            ActionRequested(action_id=planned.action_id, action=planned.params),
            tenant_id=TENANT,
            idempotency_key=planned.key,
            case_id=case,
        )
        assert isinstance(envelope, ActionRequestedEnvelope)
        runner = ActionRunner(env.db, {ActionType.UPDATE_CLIENT_SYSTEM: ClientSystemAdapter(gw)})
        for attempt in (0, 1):
            async with env.db.transaction(TENANT) as conn:
                await runner.handle(MessageContext(envelope, conn, attempt, "action.requested"))
        # A retried delivery reuses the key: one ticket.
        assert len(fake.state.tickets) == 1
        assert (
            _execute(
                env,
                "SELECT count(*) FROM case_events WHERE case_id = :case AND type = 'mcp_call'",
                case=case,
            ).scalar_one()
            >= 1
        )


async def test_an_action_whose_tool_is_not_approved_is_not_planned(env: Env) -> None:
    case = orbit_case(env)
    with serve_fake("none") as fake:
        connection = register(env, fake.url, name="orbit-tickets")
        await gateway(env).discover(TENANT, connection)
        async with env.db.transaction(TENANT) as conn:
            settings = await client_actions.client_settings(conn, "orbit")
            planned = await client_actions.plan_on_request(
                conn, case, "orbit", settings, "starter-ticket", uuid.uuid4()
            )
        assert isinstance(planned, str) and "not approved" in planned
        assert fake.state.calls == {}


class ScriptedReviewer:
    """Stands in for the model (rule 5): answers fixed verdicts by tool name."""

    def __init__(self, verdicts: dict[str, dict[str, Any]]) -> None:
        self.verdicts = verdicts
        self.calls = 0

    async def review(self, tools: list[Any], connection_name: str) -> tuple[dict[str, Any], str]:
        from lanyard_workflow.mcp.review import ToolVerdict

        self.calls += 1
        base = {
            "summary": "A tool.",
            "confidence": "high",
            "reason": "From its name and inputs.",
            "risk_flags": [],
            "group": "checks",
            "trigger": None,
            "input_mapping": [],
            "context_inputs": [],
        }
        return (
            {
                t.name: ToolVerdict.model_validate(
                    {**base, "name": t.name, **self.verdicts[t.name]}
                )
                for t in tools
                if t.name in self.verdicts
            },
            "scripted",
        )


async def test_the_review_stores_suggestions_and_approves_nothing(env: Env) -> None:
    from lanyard_workflow.mcp.review import McpReviews

    with serve_fake("none") as fake:
        connection = register(env, fake.url)
        await gateway(env).discover(TENANT, connection)
    reviewer = ScriptedReviewer(
        {
            "lookup_licence": {"kind": "read"},
            # The model is fooled into "read"; the code guard keeps it as write.
            "send_reminder": {"kind": "read"},
            "create_ticket": {
                "kind": "write",
                "group": "outcome",
                "trigger": "ready",
                "input_mapping": [
                    {
                        "input": "case_id",
                        "source": "case_field",
                        "field": "case_id",
                        "document_field": None,
                        "value": None,
                    }
                ],
            },
        }
    )
    reviews = McpReviews(env.db, reviewer)  # type: ignore[arg-type]
    assert await reviews.review(TENANT, connection, []) == 3
    rows = {
        r.name: r
        for r in _execute(
            env,
            "SELECT name, state, review_status, review FROM mcp_tools WHERE connection_id = :c",
            c=connection,
        )
    }
    assert {r.state for r in rows.values()} == {"pending"}  # nothing approved
    assert {r.review_status for r in rows.values()} == {"done"}
    assert rows["lookup_licence"].review["kind"] == "read"
    assert rows["send_reminder"].review["kind"] == "write"
    assert rows["send_reminder"].review["check_this"] is True
    assert rows["create_ticket"].review["input_mapping"]["case_id"]["field"] == "case_id"
    # Reviewed tools are not reviewed again.
    assert await reviews.review(TENANT, connection, []) == 0


async def test_the_resync_claims_only_servers_due_and_lists_them_again(env: Env) -> None:
    from lanyard_workflow.mcp.resync import due_connections, resync_once

    with serve_fake("none") as fake:
        connection = register(env, fake.url)
        gw = gateway(env, MCP_RESYNC_HOURS=6)
        await gw.discover(TENANT, connection)
        assert await due_connections(env.db, TENANT, 6) == []  # listed just now
        _execute(
            env,
            "UPDATE mcp_connections SET discovered_at = now() - interval '7 hours', "
            "last_checked_at = now() - interval '7 hours' WHERE id = :c",
            c=connection,
        )
        assert await resync_once(env.db, gw, [TENANT]) == 1
        assert await due_connections(env.db, TENANT, 6) == []
