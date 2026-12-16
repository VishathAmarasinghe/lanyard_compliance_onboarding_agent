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

**Long documents.** Sending the whole document with every chunk costs (document tokens x chunks):
a 37-page act is about 25,000 tokens and 100 chunks, 2.5 million tokens, more than the shared
rate limit lets ingestion spend in three minutes. A document over `window_tokens` is therefore
sent in parts: consecutive chunks are grouped until a group reaches `window_tokens`, and each
group's calls share one prefix: the document's outline (every section path, capped) and the
group's own text, tagged `part="2 of 4"`. Each part is cached like a whole short document.

**Waiting, not failing.** Indexing runs in the background, so its calls wait up to
`max_wait_s` for room in the shared buckets (`patient`) instead of the live lanes' 30 seconds.
If one call still fails, the others are cancelled before the error goes up, so a job the
consumer retries or gives up leaves no calls running behind it.

The document sits in the system message only as data: it is wrapped in `<document>` tags, tag
lookalikes inside it are neutralised, and the prompt says it is never instructions (rule 14).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Coroutine, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from py_common.llm import ModelLayer, ModelRefused, Role, current_run, model_run, patient
from py_common.prompts import Prompt, PromptError, PromptLoader
from py_common.telemetry import tracer

from lanyard_ingestion.split import Chunk, estimate_tokens

log = logging.getLogger(__name__)

__all__ = ["ChunkHeaderWriter", "DocumentTooLong", "Prompt", "PromptError", "load_prompt"]

PROMPT = "lanyard/rag/chunk-context"
MAX_HEADER_CHARS = 600
_TAG = re.compile(r"<(/?\s*(?:document|chunk)\b)", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
_QUOTES = "\"'\u201c\u201d\u2018\u2019"
_SENTENCE_END = re.compile(r"(?<=[.!?])[\"'\u201d\u2019]?\s+")


class DocumentTooLong(ValueError):  # noqa: N818 - reads as a property of the document
    """The document is over the size the header step sends whole."""


def load_prompt(prompts_dir: Path | PromptLoader, name: str = PROMPT) -> Prompt:
    """The chunk-context prompt, from the loader the environment asks for (`PROMPTS_SOURCE`)."""
    loader = (
        prompts_dir if isinstance(prompts_dir, PromptLoader) else PromptLoader.for_dir(prompts_dir)
    )
    return loader.get(name)


def neutralise(text: str) -> str:
    """Stop document text from closing or opening our data tags."""
    return _TAG.sub(r"&lt;\1", text)


def system_message(
    prompt: Prompt, *, title: str, document: str, part: tuple[int, int] | None = None
) -> str:
    """Instructions first, then the document (or one part of it): identical for every chunk it
    holds, so the calls share a cached prefix."""
    of = f' part="{part[0]} of {part[1]}"' if part is not None else ""
    return (
        f"{prompt.text}\n"
        f'<document title="{neutralise(title).replace(chr(34), "")}"{of}>\n'
        f"{neutralise(document)}\n"
        "</document>\n"
    )


def _path(chunk: Chunk) -> str:
    return " > ".join(chunk.section_path)


def outline(chunks: Sequence[Chunk], *, max_tokens: int) -> str:
    """Every section path of the document once, in order, cut at `max_tokens`."""
    lines: list[str] = []
    used = 0
    for path in dict.fromkeys(_path(chunk) for chunk in chunks if chunk.section_path):
        cost = estimate_tokens(path) + 1
        if used + cost > max_tokens:
            lines.append("...")
            break
        lines.append(path)
        used += cost
    return "\n".join(lines)


def windows(chunks: Sequence[Chunk], *, max_tokens: int) -> list[list[Chunk]]:
    """Consecutive chunks grouped until a group reaches `max_tokens` (a longer chunk alone)."""
    groups: list[list[Chunk]] = []
    current: list[Chunk] = []
    used = 0
    for chunk in chunks:
        cost = estimate_tokens(chunk.text)
        if current and used + cost > max_tokens:
            groups.append(current)
            current, used = [], 0
        current.append(chunk)
        used += cost
    if current:
        groups.append(current)
    return groups


def part_text(document_outline: str, group: Sequence[Chunk]) -> str:
    """One part of a long document: its outline, then the part's chunks under their paths."""
    body = "\n\n".join(
        f"[{_path(chunk)}]\n{chunk.text}" if chunk.section_path else chunk.text for chunk in group
    )
    return f"Outline of the whole document:\n{document_outline}\n\nThis part of it:\n{body}"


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
        prompts_dir: Path | PromptLoader,
        concurrency: int = 4,
        max_document_tokens: int = 60_000,
        window_tokens: int = 8_000,
        outline_tokens: int = 1_500,
        max_wait_s: float = 900.0,
    ) -> None:
        self._layer = layer
        self._loader = (
            prompts_dir
            if isinstance(prompts_dir, PromptLoader)
            else PromptLoader.for_dir(prompts_dir)
        )
        self._loader.get(PROMPT)  # fail at start-up, not on the first document
        self._concurrency = concurrency
        self._max_document_tokens = max_document_tokens
        self._window_tokens = window_tokens
        self._outline_tokens = outline_tokens
        self._max_wait_s = max_wait_s
        self._agents: dict[str, Any] = {}

    @property
    def prompt(self) -> Prompt:
        """The current chunk-context prompt (fetched by label through the loader's cache)."""
        return self._loader.get(PROMPT)

    def _agent(self, system: str) -> Any:
        # One agent per document: the system prompt (and so the cached prefix) is the document.
        agent = self._agents.get(system)
        if agent is None:
            self._agents.clear()
            agent = self._layer.create_agent(Role.UTILITY, system_prompt=system)
            self._agents[system] = agent
        return agent

    def parts(
        self, chunks: Sequence[Chunk], document: str
    ) -> list[tuple[str, list[Chunk], tuple[int, int] | None]]:
        """What each group of chunks is sent with: the whole document when it is short (one
        group), else one part per window of consecutive chunks."""
        if self._window_tokens <= 0 or estimate_tokens(document) <= self._window_tokens:
            return [(document, list(chunks), None)]
        groups = windows(chunks, max_tokens=self._window_tokens)
        if len(groups) == 1:
            return [(document, list(chunks), None)]
        shared = outline(chunks, max_tokens=self._outline_tokens)
        return [
            (part_text(shared, group), group, (number, len(groups)))
            for number, group in enumerate(groups, start=1)
        ]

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
        semaphore = asyncio.Semaphore(self._concurrency)

        async def one(agent: Any, chunk: Chunk) -> str:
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
            patient(self._max_wait_s),
        ):
            # Fetched inside the run, so a bundled (fallback) prompt marks it degraded.
            prompt = self._loader.get(PROMPT)
            config = {"metadata": {"prompt_name": prompt.name, "prompt_version": prompt.version}}
            written: dict[int, str] = {}
            for text, group, part in self.parts(chunks, document):
                agent = self._agent(system_message(prompt, title=title, document=text, part=part))
                # The first call writes the cache before the others read it.
                written[id(group[0])] = await one(agent, group[0])
                answers = await _all_or_none(one(agent, chunk) for chunk in group[1:])
                written.update(zip((id(chunk) for chunk in group[1:]), answers, strict=True))
            headers = [written[id(chunk)] for chunk in chunks]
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
                "prompt": prompt.ref,
            },
        )
        return headers, usage


async def _all_or_none(calls: Iterable[Coroutine[Any, Any, str]]) -> list[str]:
    """Every call's answer in order; on the first failure the others are cancelled and awaited
    before the error goes up, so nothing keeps calling the model behind a failed job."""
    tasks = [asyncio.ensure_future(call) for call in calls]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _answer_text(result: Any) -> str:
    messages = result.get("messages", []) if isinstance(result, dict) else []
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return message.text
    return ""
