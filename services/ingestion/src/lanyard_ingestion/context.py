"""Contextual chunk headers (architecture section 12, step 4; SPEC-12 R12-5).

For each chunk, the `utility` model writes one or two sentences that place it in its document.
Anthropic measured a 49% drop in failed retrievals from this step. The header is stored on the
point and prepended to the chunk for both the dense and the BM25 vector.

**Prompt caching.** The system message is the fixed instructions followed by the whole
document; the chunk comes last, in the user message. Every call for one document therefore
starts with the same prefix:

- OpenAI (the primary) caches a repeated prefix of 1,024 tokens or more automatically.
- Anthropic (the fallback) needs a breakpoint: the model layer's caching middleware tags the
  last block of the system message, which is the document, so the breakpoint falls right after
  it and every chunk reads the document from the cache.

The first chunk of a document runs alone, so the cache is written before the others ask for it;
the rest run in parallel. Cached input tokens are logged per document to prove caching works.

The document sits in the system message only as data: it is wrapped in `<document>` tags, tag
lookalikes inside it are neutralised, and the prompt says it is never instructions (rule 14).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import AIMessage, HumanMessage
from py_common.llm import ModelLayer, ModelRefused, Role, current_run, model_run
from py_common.telemetry import tracer

from lanyard_ingestion.split import Chunk, estimate_tokens

log = logging.getLogger(__name__)

PROMPT = "chunk_context"
MAX_HEADER_CHARS = 600
_TAG = re.compile(r"<(/?\s*(?:document|chunk)\b)", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
_QUOTES = "\"'\u201c\u201d\u2018\u2019"
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"'\u201d\u2019]?\s+")


class PromptError(RuntimeError):
    """The prompt file is missing or malformed."""


class DocumentTooLong(ValueError):  # noqa: N818 - reads as a property of the document
    """The document is over the size the header step sends whole."""


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"


def parse_prompt(raw: str, *, source: str) -> Prompt:
    if not raw.startswith("---\n"):
        raise PromptError(f"{source}: no front matter")
    head, sep, body = raw[4:].partition("\n---\n")
    if not sep:
        raise PromptError(f"{source}: front matter is not closed")
    meta = yaml.safe_load(head) or {}
    name, version = meta.get("name"), meta.get("version")
    if not isinstance(name, str) or not isinstance(version, int):
        raise PromptError(f"{source}: front matter needs a string name and an integer version")
    return Prompt(name=name, version=version, text=body.strip() + "\n")


@cache
def load_prompt(prompts_dir: Path, name: str = PROMPT) -> Prompt:
    path = prompts_dir / "rag" / f"{name}.md"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PromptError(f"prompt file not found: {path}") from None
    return parse_prompt(raw, source=str(path))


def neutralise(text: str) -> str:
    """Stop document text from closing or opening our data tags."""
    return _TAG.sub(r"&lt;\1", text)


def system_message(prompt: Prompt, *, title: str, document: str) -> str:
    """Instructions first, then the whole document: identical for every chunk of it."""
    return (
        f"{prompt.text}\n"
        f'<document title="{neutralise(title).replace(chr(34), "")}">\n'
        f"{neutralise(document)}\n"
        "</document>\n"
    )


def user_message(chunk: Chunk) -> str:
    return f"<chunk>\n{neutralise(chunk.text)}\n</chunk>\n\nWrite the context for this chunk."


def clean_header(raw: str) -> str:
    """One line, no wrapping quotes, at most two sentences and `MAX_HEADER_CHARS`."""
    text = _SPACE.sub(" ", raw).strip()
    sentences = _SENTENCE_END.split(text)
    text = " ".join(sentences[:2]).strip().strip(_QUOTES).strip()
    return text[:MAX_HEADER_CHARS].rstrip()


@dataclass(frozen=True)
class HeaderUsage:
    """Model usage for one document's headers (logged; caching shows as cached tokens)."""

    calls: int
    input_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    output_tokens: int
    degraded: bool


class ChunkHeaderWriter:
    """Writes one header per chunk through the model layer's `utility` role."""

    def __init__(
        self,
        layer: ModelLayer,
        *,
        prompts_dir: Path,
        concurrency: int = 4,
        max_document_tokens: int = 60_000,
    ) -> None:
        self._layer = layer
        self._prompt = load_prompt(prompts_dir)
        self._concurrency = concurrency
        self._max_document_tokens = max_document_tokens
        self._agents: dict[str, Any] = {}

    @property
    def prompt(self) -> Prompt:
        return self._prompt

    def _agent(self, system: str) -> Any:
        # One agent per document: the system prompt (and so the cached prefix) is the document.
        agent = self._agents.get(system)
        if agent is None:
            self._agents.clear()
            agent = self._layer.create_agent(Role.UTILITY, system_prompt=system)
            self._agents[system] = agent
        return agent

    async def headers(
        self, chunks: Sequence[Chunk], *, title: str, document: str
    ) -> tuple[list[str], HeaderUsage]:
        """A header for every chunk, in order, and the usage of the calls that made them."""
        if estimate_tokens(document) > self._max_document_tokens:
            raise DocumentTooLong(
                f"{title}: about {estimate_tokens(document)} tokens, over the "
                f"{self._max_document_tokens}-token limit for chunk headers"
            )
        if not chunks:
            return [], HeaderUsage(0, 0, 0, 0, 0, False)
        agent = self._agent(system_message(self._prompt, title=title, document=document))
        config = {
            "metadata": {"prompt_name": self._prompt.name, "prompt_version": self._prompt.version}
        }
        semaphore = asyncio.Semaphore(self._concurrency)

        async def one(chunk: Chunk) -> str:
            async with semaphore:
                try:
                    result = await agent.ainvoke(
                        {"messages": [HumanMessage(content=user_message(chunk))]}, config=config
                    )
                except ModelRefused:
                    # A refusal is never retried on another model (section 13); the chunk is
                    # still indexed, just without its context sentence.
                    log.warning(
                        "chunk header refused; indexed without one", extra={"chunk": chunk.index}
                    )
                    return ""
                return clean_header(_answer_text(result))

        outer = current_run()
        with (
            tracer("lanyard.ingestion").start_as_current_span(
                "ingestion.chunk_headers", attributes={"lanyard.chunks": len(chunks)}
            ),
            model_run() as run,
        ):
            first = await one(chunks[0])  # writes the cache before the others read it
            rest = await asyncio.gather(*(one(chunk) for chunk in chunks[1:]))
        if outer is not None:  # the caller's run still sees every call and any degradation
            for call in run.calls:
                outer.add(call)
            for reason in run.degraded_reasons:
                outer.mark_degraded(reason)
        usage = HeaderUsage(
            calls=len(run.calls),
            input_tokens=run.tokens_in,
            cached_tokens=sum(call.usage.cache_read_tokens for call in run.calls),
            cache_write_tokens=sum(call.usage.cache_write_tokens for call in run.calls),
            output_tokens=run.tokens_out,
            degraded=run.degraded,
        )
        log.info(
            "chunk headers written",
            extra={
                "chunks": len(chunks),
                "model_calls": usage.calls,
                "tokens_in": usage.input_tokens,
                "cached_tokens": usage.cached_tokens,
                "cache_write_tokens": usage.cache_write_tokens,
                "tokens_out": usage.output_tokens,
                "degraded": usage.degraded,
                "prompt": self._prompt.ref,
            },
        )
        return [first, *rest], usage


def _answer_text(result: Any) -> str:
    messages = result.get("messages", []) if isinstance(result, dict) else []
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message.text
    return ""
