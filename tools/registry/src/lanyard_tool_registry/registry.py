"""The typed tool registry (architecture sections 9 and 19, SPEC-14 commit 1).

    registry = ToolRegistry()

    @registry.register(
        name="check_dates", risk=ToolRisk.CODE_CHECK, approval=ApprovalMode.AUTOMATIC,
        timeout_s=5, version="1.0.0", always_on=False,
    )
    async def check_dates(args: CheckDatesInput, ctx: ToolContext) -> CheckDatesOutput:
        \"\"\"When to use it, when not to, and an example: the description is a prompt.\"\"\"

    tools = registry.langchain_tools(client_id="lumio", switched_on=settings.enabled_tools)
    agent = create_agent(model, tools=tools, context_schema=ToolContext)
    await agent.ainvoke(..., context=ToolContext(...))     # injected server-side, every call

A tool is one module plus this decorator; adding one needs no other change (section 19).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypeVar

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool
from lanyard_contracts.api import ToolInfo, ToolRisk
from lanyard_contracts.settings import ApprovalMode
from py_common.telemetry import genai as g
from py_common.telemetry import set_attributes, set_error, set_io, tool_span
from pydantic import BaseModel, ValidationError

from lanyard_tool_registry.context import ToolContext
from lanyard_tool_registry.errors import ToolError, ToolNotEnabled, ToolTimeout
from lanyard_tool_registry.spec import RetryPolicy, ToolFunc, ToolSpec

log = logging.getLogger(__name__)

F = TypeVar("F", bound=ToolFunc)


class _ContextTool(StructuredTool):
    """A structured tool that always receives its injected `runtime`.

    LangChain passes no keyword arguments at all to a tool whose schema has no fields, which
    would drop the server-side context of `list_attachments` and `get_client_rules`.
    """

    def _to_args_and_kwargs(
        self, tool_input: str | dict[str, Any], tool_call_id: str | None
    ) -> tuple[tuple[str, ...], dict[str, Any]]:
        schema = self.args_schema
        if (
            isinstance(tool_input, dict)
            and isinstance(schema, type)
            and issubclass(schema, BaseModel)
            and not schema.model_fields
        ):
            injected: frozenset[str] = getattr(self, "_injected_args_keys", frozenset())
            return (), {k: v for k, v in tool_input.items() if k in injected}
        return super()._to_args_and_kwargs(tool_input, tool_call_id)


def _annotations(func: Callable[..., Any]) -> tuple[type[BaseModel], type[BaseModel]]:
    """The input and output models from the function's annotations."""
    import inspect
    import typing

    hints = typing.get_type_hints(func)
    params = list(inspect.signature(func).parameters)
    if len(params) != 2:
        raise TypeError(f"{func.__name__}: a tool takes (args, ctx)")
    arg, result = hints.get(params[0]), hints.get("return")
    if not (isinstance(arg, type) and issubclass(arg, BaseModel)):
        raise TypeError(f"{func.__name__}: the first argument must be a Pydantic model")
    if not (isinstance(result, type) and issubclass(result, BaseModel)):
        raise TypeError(f"{func.__name__}: the return type must be a Pydantic model")
    return arg, result


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    # ----------------------------------------------------------------------------- declare

    def register(
        self,
        *,
        name: str,
        risk: ToolRisk,
        approval: ApprovalMode = ApprovalMode.AUTOMATIC,
        timeout_s: float,
        version: str,
        retry: RetryPolicy | None = None,
        enabled_for: Iterable[str] | None = None,
        always_on: bool = True,
        terminal: bool = False,
        description: str | None = None,
    ) -> Callable[[F], F]:
        """Declare a tool. The description defaults to the function's docstring."""

        def decorate(func: F) -> F:
            if name in self._tools:
                raise ValueError(f"tool {name!r} is registered twice")
            input_model, output_model = _annotations(func)
            text = description or (func.__doc__ or "")
            spec = ToolSpec(
                name=name,
                description=" ".join(line.strip() for line in text.strip().splitlines()).strip(),
                input_model=input_model,
                output_model=output_model,
                func=func,
                risk=risk,
                approval=approval,
                timeout_s=timeout_s,
                version=version,
                retry=retry or RetryPolicy(),
                enabled_for=frozenset(enabled_for) if enabled_for is not None else None,
                always_on=always_on,
                terminal=terminal,
            )
            self._tools[name] = spec
            return func

        return decorate

    # ----------------------------------------------------------------------------- look up

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self) -> Any:
        return iter(sorted(self._tools.values(), key=lambda s: s.name))

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError:
            raise KeyError(f"no tool {name!r} in the registry") from None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def enabled(
        self,
        client_id: str,
        switched_on: Iterable[str] = (),
        overrides: Mapping[str, bool] | None = None,
    ) -> list[ToolSpec]:
        """The tools this client may use: always-on tools, the client's `enabled_tools`, then
        per-client switches from admin (`tool_enablement`, SPEC-20) on top."""
        on = set(switched_on)
        return [spec for spec in self if spec.effective_state(client_id, on, overrides)[0]]

    # ----------------------------------------------------------------------------- run

    async def call(self, name: str, args: BaseModel | Mapping[str, Any], ctx: ToolContext) -> Any:
        """Run one tool with its timeout and the server-side context (also used by tests)."""
        spec = self.get(name)
        parsed = (
            args
            if isinstance(args, spec.input_model)
            else spec.input_model.model_validate(dict(args) if isinstance(args, Mapping) else args)
        )
        with tool_span(
            name,
            version=spec.version,
            arguments=parsed.model_dump(mode="json"),
            client_id=ctx.client_id,
        ) as span:
            return await self._call(spec, parsed, ctx, span)

    async def _call(self, spec: ToolSpec, parsed: BaseModel, ctx: ToolContext, span: Any) -> Any:
        name = spec.name
        recorder = ctx.run
        started = time.monotonic()
        outcome = "ok"
        try:
            async with asyncio.timeout(spec.timeout_s):
                result = await spec.func(parsed, ctx)
        except TimeoutError:
            outcome = "timeout"
            timeout = ToolTimeout(f"{name} did not answer within {spec.timeout_s:g}s")
            set_error(span, timeout)
            raise timeout from None
        except Exception as error:
            outcome = type(error).__name__
            _record_failure(span, error)
            raise
        finally:
            duration_ms = int((time.monotonic() - started) * 1000)
            set_attributes(span, {"lanyard.tool.status": outcome, "lanyard.tool.ms": duration_ms})
            if recorder is not None and hasattr(recorder, "tool_called"):
                recorder.tool_called(name, spec.version, outcome, duration_ms)
            log.info(
                "tool call",
                extra={"tool": name, "outcome": outcome, "duration_ms": duration_ms},
            )
        if not isinstance(result, spec.output_model):
            raise TypeError(f"{name} returned {type(result).__name__}, not its output model")
        # What the tool gave back, as the model will read it (masked): the tool's output in
        # Langfuse, beside the arguments the span already carries.
        set_io(span, output=result.model_dump(mode="json", exclude_none=True))
        return result

    def langchain_tool(self, spec: ToolSpec) -> BaseTool:
        """A LangChain tool whose schema is exactly the input model; the context is injected."""
        registry = self

        async def _run(runtime: ToolRuntime[ToolContext, Any], **kwargs: Any) -> str:
            ctx = runtime.context
            if not isinstance(ctx, ToolContext):
                raise ToolError("no server-side tool context; the harness must pass one")
            try:
                args = spec.input_model.model_validate(kwargs)
            except ValidationError as error:
                raise ToolError(f"invalid arguments for {spec.name}: {error}") from None
            result = await registry.call(spec.name, args, ctx)
            return str(result.model_dump_json(exclude_none=True))

        return _ContextTool.from_function(
            coroutine=_run,
            name=spec.name,
            description=spec.description,
            args_schema=spec.input_model,
            infer_schema=False,
            return_direct=spec.terminal,
        )

    def langchain_tools(
        self,
        client_id: str,
        switched_on: Iterable[str] = (),
        overrides: Mapping[str, bool] | None = None,
    ) -> list[BaseTool]:
        return [self.langchain_tool(s) for s in self.enabled(client_id, switched_on, overrides)]

    def guard(self, name: str, client_id: str, switched_on: Iterable[str]) -> None:
        """Raise `ToolNotEnabled` unless the tool is enabled for the client."""
        if name not in [s.name for s in self.enabled(client_id, switched_on)]:
            raise ToolNotEnabled(f"{name} is not enabled for this client")

    # ----------------------------------------------------------------------------- export

    def manifest(self) -> dict[str, Any]:
        """The tool manifest exported to `exports/tool-manifest.json` (SPEC-14 commit 7)."""
        return {
            "schema_version": 1,
            "tools": [
                {
                    "name": s.name,
                    "version": s.version,
                    "description": s.description,
                    "risk": s.risk.value,
                    "approval": s.approval.value,
                    "timeout_s": s.timeout_s,
                    "retry": {
                        "max_retries": s.retry.max_retries,
                        "initial_delay_s": s.retry.initial_delay_s,
                        "backoff_factor": s.retry.backoff_factor,
                        "max_delay_s": s.retry.max_delay_s,
                    },
                    "always_on": s.always_on,
                    "enabled_for": sorted(s.enabled_for) if s.enabled_for is not None else None,
                    "terminal": s.terminal,
                    "input_schema": s.input_model.model_json_schema(),
                    "output_schema": s.output_model.model_json_schema(),
                }
                for s in self
            ],
        }

    def manifest_json(self) -> str:
        return json.dumps(self.manifest(), indent=2, sort_keys=True) + "\n"

    def tool_infos(self, enabled_by_client: Mapping[str, Iterable[str]]) -> list[ToolInfo]:
        """`GET /admin/tools` rows: each tool with the clients it is enabled for (SPEC-20)."""
        infos = []
        for spec in self:
            clients = sorted(
                client
                for client, switched in enabled_by_client.items()
                if spec.enabled_for_client(client, switched)
            )
            infos.append(
                ToolInfo(
                    name=spec.name,
                    description=spec.description[:2000],
                    version=spec.version,
                    risk=spec.risk,
                    approval=spec.approval,
                    timeout_s=spec.timeout_s,
                    locked=spec.locked,
                    enabled_for=clients,
                )
            )
        return infos


def risk_of(registry: ToolRegistry, name: str) -> ToolRisk:
    return registry.get(name).risk


def approval_of(registry: ToolRegistry, name: str) -> ApprovalMode:
    return registry.get(name).approval


def _record_failure(span: Any, error: Exception) -> None:
    """A refused call (the model's mistake, `ToolError`) is a warning the model reads and fixes;
    anything else is an error. Either way Langfuse shows the message as the tool's output."""
    if type(error) is ToolError or isinstance(error, ToolNotEnabled):
        if span is not None and span.is_recording():
            span.set_attribute(g.LF_LEVEL, "WARNING")
        set_io(span, output={"refused": f"{type(error).__name__}: {error}"})
    else:
        set_error(span, error)
