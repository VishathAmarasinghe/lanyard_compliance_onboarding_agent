"""The agent's tool calls on the activity board (SPEC-29): a step when a call starts, finished
when it returns, with only the tool's name and whether it worked; a no-op outside a pass."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from lanyard_workflow import activity
from lanyard_workflow.agent.middleware import ActivityStepsMiddleware, build_middleware
from lanyard_workflow.agent.settings import AgentSettings


class FakeLive:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[tuple[bool, str | None]] = []

    async def started_(self, tool: str) -> list[uuid.UUID]:
        self.started.append(tool)
        return [uuid.uuid4()]

    async def finished_(self, steps: list[uuid.UUID], *, ok: bool, detail: str | None) -> None:
        self.finished.append((ok, detail))


def live() -> tuple[FakeLive, Any]:
    fake = FakeLive()
    return fake, SimpleNamespace(started=fake.started_, finished=fake.finished_)


def request(name: str, args: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(tool_call={"id": "call-1", "name": name, "args": args or {}})


def message(status: str = "success") -> ToolMessage:
    return ToolMessage(content="secret document text", tool_call_id="call-1", status=status)


async def test_a_tool_call_is_a_step_that_starts_and_finishes() -> None:
    fake, sink = live()
    token = activity.LIVE_STEPS.set(sink)
    try:

        async def handler(_: Any) -> ToolMessage:
            assert fake.started == ["read_document"]  # shown before the tool runs
            return message()

        result = await ActivityStepsMiddleware().awrap_tool_call(
            request("read_document", {"passport": "N1234567"}), handler
        )
    finally:
        activity.LIVE_STEPS.reset(token)
    assert isinstance(result, ToolMessage)
    assert fake.finished == [(True, None)]


async def test_an_error_result_or_an_exception_finishes_the_step_as_a_warning() -> None:
    fake, sink = live()
    token = activity.LIVE_STEPS.set(sink)
    try:

        async def failing(_: Any) -> ToolMessage:
            return message("error")

        async def raising(_: Any) -> ToolMessage:
            raise TimeoutError("slow")

        await ActivityStepsMiddleware().awrap_tool_call(request("search_policy"), failing)
        with pytest.raises(TimeoutError):
            await ActivityStepsMiddleware().awrap_tool_call(request("search_policy"), raising)
    finally:
        activity.LIVE_STEPS.reset(token)
    assert fake.finished == [
        (False, "The tool reported a problem"),
        (False, "The tool failed"),
    ]


async def test_outside_a_checking_pass_it_does_nothing() -> None:
    async def handler(_: Any) -> ToolMessage:
        return message()

    assert activity.LIVE_STEPS.get() is None
    result = await ActivityStepsMiddleware().awrap_tool_call(request("read_document"), handler)
    assert isinstance(result, ToolMessage)


def test_it_is_the_outermost_middleware_so_retries_count_once() -> None:
    stack = build_middleware(
        settings=AgentSettings(),
        tenant_id="talentbridge",
        client_id="lumio",
        case_id="TB-2026-0001",
        read_only_tools=["read_document"],
        all_tools=["read_document"],
    )
    assert isinstance(stack[0], ActivityStepsMiddleware)


def test_tool_labels_say_what_the_agent_is_doing_and_fall_back_to_the_name() -> None:
    assert activity.tool_label("read_document") == "Reading a document"
    assert activity.tool_label("check_dates") == "Checking the document dates"
    assert activity.tool_label("orbit_lookup_employee") == "Tool: orbit lookup employee"
