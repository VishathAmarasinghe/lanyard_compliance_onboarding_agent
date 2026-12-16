"""Structured model calls for the reader: provider-native structured output, one repair attempt.

Every call goes through the model layer's `reader` role (SPEC-10): retry, fallback to the
Anthropic snapshot on infrastructure errors, the shared rate limit and usage accounting. The
caller is `py_common.llm.structured.StructuredCaller`, shared with the second check before Ready
(SPEC-34); this module gives it the reader's repair wording and span name. When the answer does
not validate, the model gets one repair attempt with the validation error; a second failure
raises `ReaderOutputInvalid` and the document's fields become `unreadable`. Nothing is ever
guessed to fill a broken answer.
"""

from __future__ import annotations

import base64
import re
from typing import Any

from py_common.llm import ModelLayer, Role
from py_common.llm.structured import StructuredCaller as SharedStructuredCaller
from py_common.llm.structured import StructuredOutputInvalid

_TAG = re.compile(r"<(/?\s*(?:document|page|email_body)\b)", re.IGNORECASE)
REPAIR_INSTRUCTION = (
    "Your previous answer did not match the required schema. The validation error was:\n"
    "{error}\n"
    "Answer again with one JSON object that matches the schema exactly. Do not add fields. "
    "Use status not_found or unreadable, with null value and quote, for anything you cannot read."
)

ReaderOutputInvalid = StructuredOutputInvalid
"""The model's answer failed validation twice (the shared caller's error, by its reader name)."""


def neutralise(text: str) -> str:
    """Stop document text from closing or opening our data tags (`</document>` and so on)."""
    return _TAG.sub(r"&lt;\1", text)


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def image_block(data: bytes, mime: str) -> dict[str, Any]:
    return {"type": "image", "base64": base64.b64encode(data).decode("ascii"), "mime_type": mime}


class StructuredCaller(SharedStructuredCaller):
    """The shared structured caller with the reader's role, repair wording and span name."""

    def __init__(self, layer: ModelLayer, *, role: Role | str = Role.READER) -> None:
        super().__init__(
            layer,
            role=role,
            repair_instruction=REPAIR_INSTRUCTION,
            span_name="read_document.model_call",
            tracer_name="lanyard.read_document",
        )
