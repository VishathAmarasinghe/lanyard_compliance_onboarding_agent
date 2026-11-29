"""What a model response says, read the same way for every provider (SPEC-33).

    parts = message_parts(ai_message)
    parts.reasoning      # summaries of the model's thinking (OpenAI `reasoning`, Anthropic
                         # `thinking`), through LangChain's standard `content_blocks`
    parts.text           # visible text next to the tool calls

Never read `content[i]["summary"]` or `thinking` directly: `AIMessage.content_blocks` already
translates both providers' blocks into `{"type": "reasoning", "reasoning": ...}` and
`{"type": "text", "text": ...}`, so one path serves the primary and the fallback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage


@dataclass(frozen=True)
class MessageParts:
    reasoning: list[str] = field(default_factory=list)
    text: list[str] = field(default_factory=list)

    @property
    def reasoning_text(self) -> str:
        return "\n\n".join(r for r in self.reasoning if r.strip()).strip()

    @property
    def visible_text(self) -> str:
        return "\n\n".join(t for t in self.text if t.strip()).strip()


def message_parts(message: BaseMessage | None) -> MessageParts:
    """The reasoning and visible text of a model response; empty for anything unusual."""
    if message is None:
        return MessageParts()
    try:
        blocks: list[Any] = list(message.content_blocks)
    except Exception:  # an unusual content shape carries nothing we show
        content = getattr(message, "content", "")
        return MessageParts(text=[content] if isinstance(content, str) and content else [])
    reasoning: list[str] = []
    text: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "reasoning":
            value = block.get("reasoning")
            if isinstance(value, str) and value.strip():
                reasoning.append(value.strip())
        elif kind == "text":
            value = block.get("text")
            if isinstance(value, str) and value.strip():
                text.append(value.strip())
    return MessageParts(reasoning=reasoning, text=text)


__all__ = ["MessageParts", "message_parts"]
