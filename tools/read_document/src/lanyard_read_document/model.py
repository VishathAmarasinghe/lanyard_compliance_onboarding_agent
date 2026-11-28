"""Structured model calls for the reader: provider-native structured output, one repair attempt.

Every call goes through the model layer's `reader` role (SPEC-10): retry, fallback to the
Anthropic snapshot on infrastructure errors, the shared rate limit and usage accounting. The
schema is requested with `ProviderStrategy` (OpenAI `json_schema`, Anthropic structured output).
When the answer does not validate, the model gets one repair attempt with the validation error;
a second failure raises `ReaderOutputInvalid` and the document's fields become `unreadable`.
Nothing is ever guessed to fill a broken answer.
"""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import Sequence
from typing import Any, cast

from langchain.agents.structured_output import ProviderStrategy, StructuredOutputValidationError
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from py_common.llm import ModelLayer, Role
from py_common.llm.ledger import META_PROMPT_NAME, META_PROMPT_VERSION
from py_common.prompts import Prompt
from py_common.telemetry import genai, tracer
from pydantic import BaseModel

log = logging.getLogger(__name__)

_TAG = re.compile(r"<(/?\s*(?:document|page|email_body)\b)", re.IGNORECASE)
REPAIR_INSTRUCTION = (
    "Your previous answer did not match the required schema. The validation error was:\n"
    "{error}\n"
    "Answer again with one JSON object that matches the schema exactly. Do not add fields. "
    "Use status not_found or unreadable, with null value and quote, for anything you cannot read."
)


class ReaderOutputInvalid(RuntimeError):  # noqa: N818 - reads as a state of the output
    """The model's answer failed validation twice."""


def neutralise(text: str) -> str:
    """Stop document text from closing or opening our data tags (`</document>` and so on)."""
    return _TAG.sub(r"&lt;\1", text)


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def image_block(data: bytes, mime: str) -> dict[str, Any]:
    return {"type": "image", "base64": base64.b64encode(data).decode("ascii"), "mime_type": mime}


class StructuredCaller:
    """Runs one structured call per document through the model layer."""

    def __init__(self, layer: ModelLayer, *, role: Role | str = Role.READER) -> None:
        self._layer = layer
        self._role = Role(role)
        self._agents: dict[tuple[str, str], Any] = {}

    def _agent(self, system: str, schema: type[BaseModel]) -> Any:
        key = (system, schema.__name__)
        if key not in self._agents:
            self._agents[key] = self._layer.create_agent(
                self._role,
                system_prompt=system,
                response_format=ProviderStrategy(schema),
            )
        return self._agents[key]

    async def call[S: BaseModel](
        self,
        *,
        system: str,
        content: Sequence[dict[str, Any]],
        schema: type[S],
        purpose: str,
        prompt: Prompt | None = None,
    ) -> S:
        """One answer matching `schema`, after at most one repair attempt. `prompt` names the
        prompt on the model's `chat` span (architecture section 23)."""
        agent = self._agent(system, schema)
        messages: list[BaseMessage] = [HumanMessage(content=cast("Any", list(content)))]
        config: dict[str, Any] = {}
        if prompt is not None:
            config["metadata"] = {
                META_PROMPT_NAME: prompt.name,
                META_PROMPT_VERSION: prompt.version,
            }
        with tracer("lanyard.read_document").start_as_current_span(
            "read_document.model_call",
            attributes={**genai.LANGFUSE_STEP, "lanyard.purpose": purpose},
        ):
            try:
                return await self._invoke(agent, messages, schema, config)
            except StructuredOutputValidationError as first:
                log.warning(
                    "reader output failed validation; one repair attempt",
                    extra={"purpose": purpose, "schema": schema.__name__},
                )
                repair: list[BaseMessage] = [
                    *messages,
                    first.ai_message
                    if isinstance(first.ai_message, AIMessage)
                    else AIMessage(content=""),
                    HumanMessage(content=REPAIR_INSTRUCTION.format(error=_error_text(first))),
                ]
                try:
                    return await self._invoke(agent, repair, schema, config)
                except StructuredOutputValidationError as second:
                    raise ReaderOutputInvalid(
                        f"{schema.__name__}: invalid after one repair attempt"
                    ) from second

    @staticmethod
    async def _invoke[S: BaseModel](
        agent: Any, messages: list[BaseMessage], schema: type[S], config: dict[str, Any]
    ) -> S:
        result = await agent.ainvoke({"messages": messages}, config=config or None)
        structured = result.get("structured_response")
        if isinstance(structured, schema):
            return structured
        return schema.model_validate(structured)


def _error_text(error: StructuredOutputValidationError) -> str:
    """The validation error without the model's own text (it may quote the document)."""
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
