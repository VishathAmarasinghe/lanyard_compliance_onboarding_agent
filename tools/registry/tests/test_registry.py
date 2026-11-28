"""The typed registry: declarations, the context-only client, timeouts and the manifest."""

from __future__ import annotations

import asyncio

import pytest
from lanyard_contracts.api import ToolRisk
from lanyard_contracts.settings import ApprovalMode
from lanyard_tool_registry import (
    FORBIDDEN_ARGUMENTS,
    RetryPolicy,
    ToolContext,
    ToolRegistry,
    ToolSpec,
    ToolTimeout,
)
from pydantic import BaseModel

DOC = "A test tool that does one thing; use it in tests only, never in production runs."


class In(BaseModel):
    query: str


class Out(BaseModel):
    client: str
    query: str


class Leaky(BaseModel):
    query: str
    client_id: str


def _ctx() -> ToolContext:
    return ToolContext(
        tenant_id="talentbridge", client_id="lumio", case_id="TB-2026-0001", case_version=1
    )


def test_register_reads_schemas_from_annotations() -> None:
    registry = ToolRegistry()

    @registry.register(name="echo", risk=ToolRisk.READ, timeout_s=2, version="1.0.0")
    async def echo(args: In, ctx: ToolContext) -> Out:
        """Echo the query with the server-side client; a test tool for the registry suite."""
        return Out(client=ctx.client_id, query=args.query)

    spec = registry.get("echo")
    assert spec.input_model is In and spec.output_model is Out
    assert spec.description.startswith("Echo the query")
    assert registry.names() == ["echo"]


@pytest.mark.parametrize("field", sorted(FORBIDDEN_ARGUMENTS))
def test_a_client_or_case_argument_is_refused(field: str) -> None:
    model = type(f"With_{field}", (BaseModel,), {"__annotations__": {field: str}})
    registry = ToolRegistry()

    async def bad(args: BaseModel, ctx: ToolContext) -> Out:
        raise AssertionError

    bad.__annotations__ = {"args": model, "ctx": ToolContext, "return": Out}
    decorate = registry.register(
        name="bad", risk=ToolRisk.READ, timeout_s=1, version="1.0.0", description=DOC
    )
    with pytest.raises(ValueError, match="server-side context"):
        decorate(bad)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": "Bad-Name"}, "lower snake case"),
        ({"version": "1"}, "semantic"),
        ({"timeout_s": 0}, "timeout"),
        ({"risk": ToolRisk.WRITE}, "write tools"),
        ({"risk": ToolRisk.DRAFT, "retry": RetryPolicy(max_retries=1)}, "only read-only"),
        ({"description": "too short"}, "prompt"),
    ],
)
def test_declarations_are_validated(kwargs: dict[str, object], message: str) -> None:
    registry = ToolRegistry()
    options: dict[str, object] = {
        "name": "ok",
        "risk": ToolRisk.READ,
        "timeout_s": 1,
        "version": "1.0.0",
        "description": DOC,
        **kwargs,
    }
    with pytest.raises(ValueError, match=message):

        @registry.register(**options)  # type: ignore[arg-type]
        async def tool(args: In, ctx: ToolContext) -> Out:
            raise AssertionError


def test_a_name_registered_twice_is_refused() -> None:
    registry = ToolRegistry()

    @registry.register(
        name="dup", risk=ToolRisk.READ, timeout_s=1, version="1.0.0", description=DOC
    )
    async def one(args: In, ctx: ToolContext) -> Out:
        raise AssertionError

    with pytest.raises(ValueError, match="twice"):

        @registry.register(
            name="dup", risk=ToolRisk.READ, timeout_s=1, version="1.0.0", description=DOC
        )
        async def two(args: In, ctx: ToolContext) -> Out:
            raise AssertionError


async def test_timeouts_and_recording() -> None:
    registry = ToolRegistry()
    calls: list[tuple[str, str]] = []

    class Recorder:
        def tool_called(self, name: str, version: str, outcome: str, duration_ms: int) -> None:
            calls.append((name, outcome))

    @registry.register(
        name="slow", risk=ToolRisk.READ, timeout_s=0.05, version="1.0.0", description=DOC
    )
    async def slow(args: In, ctx: ToolContext) -> Out:
        await asyncio.sleep(1)
        raise AssertionError

    ctx = _ctx()
    ctx.run = Recorder()
    with pytest.raises(ToolTimeout):
        await registry.call("slow", {"query": "x"}, ctx)
    assert calls == [("slow", "timeout")]


def test_enablement_settings_and_overrides() -> None:
    registry = ToolRegistry()

    @registry.register(
        name="core", risk=ToolRisk.READ, timeout_s=1, version="1.0.0", description=DOC
    )
    async def core(args: In, ctx: ToolContext) -> Out:
        raise AssertionError

    @registry.register(
        name="optional",
        risk=ToolRisk.CODE_CHECK,
        timeout_s=1,
        version="1.0.0",
        description=DOC,
        always_on=False,
    )
    async def optional(args: In, ctx: ToolContext) -> Out:
        raise AssertionError

    @registry.register(
        name="lumio_only",
        risk=ToolRisk.READ,
        timeout_s=1,
        version="1.0.0",
        description=DOC,
        enabled_for=["lumio"],
    )
    async def lumio_only(args: In, ctx: ToolContext) -> Out:
        raise AssertionError

    def names(specs: list[ToolSpec]) -> list[str]:
        return [s.name for s in specs]

    assert names(registry.enabled("orbit")) == ["core"]
    assert names(registry.enabled("lumio", ["optional"])) == ["core", "lumio_only", "optional"]
    assert names(registry.enabled("lumio", ["optional"], {"optional": False})) == [
        "core",
        "lumio_only",
    ]
    # An admin switch cannot enable a tool the code limits to other clients.
    assert "lumio_only" not in names(registry.enabled("orbit", [], {"lumio_only": True}))
    infos = registry.tool_infos({"lumio": ["optional"], "orbit": []})
    assert {i.name: i.enabled_for for i in infos}["optional"] == ["lumio"]
    assert registry.manifest()["tools"][0]["name"] == "core"
    assert registry.manifest_json().endswith("\n")
    assert registry.get("core").approval is ApprovalMode.AUTOMATIC
