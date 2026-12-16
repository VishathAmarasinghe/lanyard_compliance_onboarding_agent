"""One structured model call through the model layer, with one repair attempt.

    caller = StructuredCaller(layer, role=Role.VERIFIER, strict=True)
    verdict = await caller.call(system=..., content=[...], schema=Verdict, purpose="verify")
    answer = await caller.answer(...)        # the parsed value and the model's own message

Every call goes through the role's model layer (SPEC-10): retry, the fallback to the second
provider on infrastructure errors (never on a schema error), the shared rate limit and usage
accounting. The schema is requested with `ProviderStrategy` (OpenAI `json_schema`, Anthropic
structured output), `strict` when asked. When the answer does not validate, the model gets one
repair attempt with the validation error; a second failure raises `StructuredOutputInvalid`.
Nothing is ever guessed to fill a broken answer. A refusal raises the model layer's
`ModelRefused`, unchanged.

This is a direct model call, not an agent loop: a one-shot `create_agent` with no tools, so the
layer's middleware wraps it. Shared by the document reader (SPEC-11) and the second check before
Ready (SPEC-34); `answer()` also returns the final `AIMessage`, whose `content_blocks` carry the
model's reasoning when the role asks for it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from langchain.agents.structured_output import ProviderStrategy, StructuredOutputValidationError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel

from py_common.llm.config import Role
from py_common.llm.factory import ModelLayer
from py_common.llm.ledger import META_PROMPT_NAME, META_PROMPT_VERSION
from py_common.telemetry import genai
from py_common.telemetry.spans import tracer

log = logging.getLogger(__name__)

REPAIR_INSTRUCTION = (
    "Your previous answer did not match the required schema. The validation error was:\n"
    "{error}\n"
    "Answer again with one JSON object that matches the schema exactly. Do not add fields."
)


class StructuredOutputInvalid(RuntimeError):  # noqa: N818 - reads as a state of the output
    """The model's answer failed validation twice."""


@dataclass(frozen=True)
class StructuredAnswer[S: BaseModel]:
    value: S
    message: AIMessage | None
    """The model's own final message: its reasoning blocks, model name and usage."""


class StructuredCaller:
    """Runs one structured call through the model layer, with one repair attempt."""

    def __init__(
        self,
        layer: ModelLayer,
        *,
        role: Role | str,
        strict: bool | None = None,
        repair_instruction: str = REPAIR_INSTRUCTION,
        span_name: str = "structured.model_call",
        tracer_name: str = "lanyard.llm",
    ) -> None:
        self._layer = layer
        self._role = Role(role)
        self._strict = strict
        self._repair = repair_instruction
        self._span_name = span_name
        self._tracer_name = tracer_name
        self._agents: dict[tuple[str, str], Any] = {}

    @property
    def role(self) -> Role:
        return self._role

    def strategy(self, schema: type[BaseModel]) -> ProviderStrategy[Any]:
        return ProviderStrategy(schema, strict=self._strict)

    def _agent(self, system: str, schema: type[BaseModel]) -> Any:
        key = (system, schema.__name__)
        if key not in self._agents:
            self._agents[key] = self._layer.create_agent(
                self._role, system_prompt=system, response_format=self.strategy(schema)
            )
        return self._agents[key]

    async def call[S: BaseModel](
        self,
        *,
        system: str,
        content: Sequence[Mapping[str, Any]],
        schema: type[S],
        purpose: str,
        prompt: Any = None,
    ) -> S:
        """One answer matching `schema`, after at most one repair attempt. `prompt` (a
        `py_common.prompts.Prompt`) names the prompt on the model's `chat` span."""
        answer = await self.answer(
            system=system, content=content, schema=schema, purpose=purpose, prompt=prompt
        )
        return answer.value

    async def answer[S: BaseModel](
        self,
        *,
        system: str,
        content: Sequence[Mapping[str, Any]],
        schema: type[S],
        purpose: str,
        prompt: Any = None,
    ) -> StructuredAnswer[S]:
        """Like `call`, with the model's final message beside the parsed value."""
        agent = self._agent(system, schema)
        messages: list[BaseMessage] = [HumanMessage(content=cast("Any", list(content)))]
        config: dict[str, Any] = {}
        if prompt is not None:
            config["metadata"] = {
                META_PROMPT_NAME: prompt.name,
                META_PROMPT_VERSION: prompt.version,
            }
        with tracer(self._tracer_name).start_as_current_span(
            self._span_name,
            attributes={**genai.LANGFUSE_STEP, "lanyard.purpose": purpose},
        ):
            try:
                return await self._invoke(agent, messages, schema, config)
            except StructuredOutputValidationError as first:
                log.warning(
                    "structured output failed validation; one repair attempt",
                    extra={"purpose": purpose, "schema": schema.__name__, "role": self._role},
                )
                repair: list[BaseMessage] = [
                    *messages,
                    first.ai_message
                    if isinstance(first.ai_message, AIMessage)
                    else AIMessage(content=""),
                    HumanMessage(content=self._repair.format(error=error_text(first))),
                ]
                try:
                    return await self._invoke(agent, repair, schema, config)
                except StructuredOutputValidationError as second:
                    raise StructuredOutputInvalid(
                        f"{schema.__name__}: invalid after one repair attempt"
                    ) from second

    @staticmethod
    async def _invoke[S: BaseModel](
        agent: Any, messages: list[BaseMessage], schema: type[S], config: dict[str, Any]
    ) -> StructuredAnswer[S]:
        result = await agent.ainvoke({"messages": messages}, config=config or None)
        structured = result.get("structured_response")
        value = structured if isinstance(structured, schema) else schema.model_validate(structured)
        final = next(
            (m for m in reversed(result.get("messages") or []) if isinstance(m, AIMessage)),
            None,
        )
        return StructuredAnswer(value=value, message=final)


def error_text(error: StructuredOutputValidationError) -> str:
    """The validation error without the model's own text (it may quote a document)."""
    source = error.source
    text = str(source)
    if hasattr(source, "errors"):
        try:
            parts = [
                f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
                for e in source.errors()
            ]
            text = "\n".join(parts)
        except (TypeError, AttributeError):
            pass
    return text[:2000]


__all__ = [
    "REPAIR_INSTRUCTION",
    "StructuredAnswer",
    "StructuredCaller",
    "StructuredOutputInvalid",
    "error_text",
]
