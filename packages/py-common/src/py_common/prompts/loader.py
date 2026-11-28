"""Load prompts by label, with a cache and a bundled fallback (architecture section 14; SPEC-22).

    loader = PromptLoader()
    prompt = loader.get("lanyard/read/passport")
    prompt.text, prompt.ref           # "lanyard/read/passport@7"
    prompt.variant("fallback").text   # the fallback provider's text (or the primary's)

`PROMPTS_SOURCE` picks where prompts come from:

- `local` (the default; development, tests, evaluation of a branch): the git sources in
  `prompts/`, at version 0, meaning "not published". Never degraded.
- `langfuse` (the stack and the VM): the version Langfuse's `PROMPTS_LABEL` label (default
  `production`) points at, through the SDK's cache (60 seconds, then refreshed in the background;
  a stale copy is used while Langfuse is down). Only when Langfuse cannot be reached and nothing
  is cached does a prompt come from the bundled copy built into the image
  (`prompts/bundle.json`, written by `scripts/prompts bundle`). That prompt marks the current run
  degraded and counts `lanyard_prompt_fallbacks`. After a failed fetch, uncached prompts go
  straight to the bundle for `PROMPTS_RETRY_AFTER_SECONDS`, so an outage does not add a fetch
  timeout to every call.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from py_common.prompts.sources import (
    VARIANTS_KEY,
    PromptError,
    PromptSource,
    load_sources,
)

log = logging.getLogger(__name__)

LOCAL_VERSION = 0
"""The version of a prompt read from git: not published to Langfuse."""

DEGRADED_REASON = "a bundled prompt was used because Langfuse was unreachable"
BUNDLE_FILE = "bundle.json"


def default_prompts_dir() -> Path:
    """`prompts/` at the repository root, found by walking up from this file."""
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "prompts"
        if (candidate / "agent").is_dir():
            return candidate
    return Path("prompts")


Origin = Literal["source", "langfuse", "bundle"]


@dataclass(frozen=True)
class Prompt:
    """One prompt version as a worker uses it."""

    name: str
    version: int
    text: str
    variants: Mapping[str, str] = field(default_factory=dict, compare=False)
    config: Mapping[str, Any] = field(default_factory=dict, compare=False)
    origin: Origin = "source"

    @property
    def ref(self) -> str:
        """`lanyard/read/passport@0`, as recorded on readings and runs."""
        return f"{self.name}@{self.version}"

    @property
    def is_fallback(self) -> bool:
        """Served from the bundled copy because Langfuse was unreachable."""
        return self.origin == "bundle"

    def variant(self, key: str) -> Prompt:
        """The `key` variant of this version (`lanyard/agent/system#fallback`), or this prompt
        when the source has no such variant."""
        text = self.variants.get(key)
        if text is None:
            return self
        return Prompt(
            name=f"{self.name}#{key}",
            version=self.version,
            text=text,
            config=self.config,
            origin=self.origin,
        )


def from_source(source: PromptSource, *, version: int = LOCAL_VERSION) -> Prompt:
    return Prompt(
        name=source.name,
        version=version,
        text=source.text,
        variants=dict(source.variants),
        config=source.published_config(),
        origin="source",
    )


def _variants_of(config: Mapping[str, Any]) -> dict[str, str]:
    raw = config.get(VARIANTS_KEY) if isinstance(config, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, str)}


class PromptSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    source: Literal["local", "langfuse"] = Field(
        default="local", validation_alias=AliasChoices("PROMPTS_SOURCE", "source")
    )
    prompts_dir: Path = Field(
        default_factory=default_prompts_dir,
        validation_alias=AliasChoices("PROMPTS_DIR", "prompts_dir"),
    )
    bundle_path: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("PROMPTS_BUNDLE", "bundle_path"),
        description="The bundled copy; default: bundle.json in the prompts folder.",
    )
    label: str = Field(
        default="production", validation_alias=AliasChoices("PROMPTS_LABEL", "label")
    )
    cache_ttl_seconds: int = Field(
        default=60, ge=0, validation_alias=AliasChoices("PROMPTS_CACHE_TTL_SECONDS")
    )
    fetch_timeout_seconds: int = Field(
        default=5, ge=1, le=60, validation_alias=AliasChoices("PROMPTS_FETCH_TIMEOUT_SECONDS")
    )
    max_retries: int = Field(
        default=1, ge=0, le=4, validation_alias=AliasChoices("PROMPTS_MAX_RETRIES")
    )
    retry_after_seconds: int = Field(
        default=30, ge=0, validation_alias=AliasChoices("PROMPTS_RETRY_AFTER_SECONDS")
    )

    @property
    def bundle(self) -> Path:
        return self.bundle_path or self.prompts_dir / BUNDLE_FILE


# ------------------------------------------------------------------------------------ bundle


def bundle_payload(prompts: Mapping[str, Prompt], *, built_from: str) -> dict[str, Any]:
    return {
        "built_from": built_from,
        "prompts": {
            name: {"version": p.version, "text": p.text, "config": dict(p.config)}
            for name, p in sorted(prompts.items())
        },
    }


def write_bundle(path: Path, prompts: Mapping[str, Prompt], *, built_from: str) -> None:
    payload = bundle_payload(prompts, built_from=built_from)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_bundle(path: Path) -> dict[str, Prompt]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, Prompt] = {}
    for name, entry in (data.get("prompts") or {}).items():
        config = entry.get("config") or {}
        out[name] = Prompt(
            name=name,
            version=int(entry["version"]),
            text=str(entry["text"]),
            variants=_variants_of(config),
            config=config,
            origin="bundle",
        )
    return out


# ------------------------------------------------------------------------------------ loader


class PromptLoader:
    """Prompts by name, from git sources or from Langfuse by label (see the module docstring)."""

    def __init__(
        self,
        settings: PromptSettings | None = None,
        *,
        client: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings or PromptSettings()
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        self._sources: dict[str, PromptSource] | None = None
        self._bundle: dict[str, Prompt] | None = None
        self._fetched: set[str] = set()
        self._down_until = 0.0
        if self.settings.source == "langfuse" and self._client is None:
            from py_common.telemetry.langfuse import langfuse_configured

            if not langfuse_configured():
                raise PromptError(
                    "PROMPTS_SOURCE=langfuse needs LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY"
                )

    @classmethod
    def for_dir(cls, prompts_dir: Path, **kwargs: Any) -> PromptLoader:
        """The loader the environment asks for (`PROMPTS_SOURCE`), with this prompts folder."""
        settings = PromptSettings().model_copy(update={"prompts_dir": prompts_dir})
        return cls(settings, **kwargs)

    @classmethod
    def local(cls, prompts_dir: Path | None = None) -> PromptLoader:
        """Git sources only (tests, scripts, evaluation of a branch)."""
        settings = PromptSettings(source="local")
        if prompts_dir is not None:
            settings = settings.model_copy(update={"prompts_dir": prompts_dir})
        return cls(settings)

    # ---------------------------------------------------------------- public

    def get(self, name: str) -> Prompt:
        if self.settings.source == "local":
            return self.from_sources(name)
        return self._from_langfuse(name)

    def sources(self) -> dict[str, PromptSource]:
        with self._lock:
            if self._sources is None:
                self._sources = load_sources(self.settings.prompts_dir)
            return self._sources

    def from_sources(self, name: str) -> Prompt:
        source = self.sources().get(name)
        if source is None:
            raise PromptError(f"no prompt source named {name} in {self.settings.prompts_dir}")
        return from_source(source)

    # ---------------------------------------------------------------- langfuse

    def _langfuse(self) -> Any:
        if self._client is None:
            from py_common.telemetry.langfuse import langfuse_client, standalone_client

            self._client = langfuse_client() or standalone_client()
        return self._client

    def _from_langfuse(self, name: str) -> Prompt:
        now = self._clock()
        # A prompt fetched before is in the SDK's cache (stale is fine): asking never blocks.
        if name in self._fetched or now >= self._down_until:
            try:
                fetched = self._langfuse().get_prompt(
                    name,
                    label=self.settings.label,
                    type="text",
                    cache_ttl_seconds=self.settings.cache_ttl_seconds,
                    max_retries=self.settings.max_retries,
                    fetch_timeout_seconds=self.settings.fetch_timeout_seconds,
                )
            except Exception as error:
                self._down_until = now + self.settings.retry_after_seconds
                log.warning(
                    "prompt fetch failed; using the bundled copy",
                    extra={"prompt_name": name, "error": type(error).__name__},
                )
            else:
                self._fetched.add(name)
                config = fetched.config if isinstance(fetched.config, Mapping) else {}
                return Prompt(
                    name=name,
                    version=int(fetched.version),
                    text=str(fetched.prompt),
                    variants=_variants_of(config),
                    config=dict(config),
                    origin="langfuse",
                )
        return self._fallback(name)

    def bundle(self) -> dict[str, Prompt]:
        """The bundled copy; built from the git sources (version 0) when the image has none."""
        with self._lock:
            if self._bundle is None:
                path = self.settings.bundle
                if path.is_file():
                    self._bundle = read_bundle(path)
                else:
                    log.warning("no prompt bundle; the fallback is the git sources")
                    self._bundle = {}
            bundle = self._bundle
        if not bundle:
            sources = self.sources()
            bundle = {
                n: Prompt(
                    name=n,
                    version=LOCAL_VERSION,
                    text=s.text,
                    variants=dict(s.variants),
                    config=s.published_config(),
                    origin="bundle",
                )
                for n, s in sources.items()
            }
            with self._lock:
                self._bundle = bundle
        return bundle

    def _fallback(self, name: str) -> Prompt:
        prompt = self.bundle().get(name)
        if prompt is None:
            raise PromptError(f"{name}: Langfuse is unreachable and the bundle has no copy")
        from py_common.llm.ledger import mark_degraded
        from py_common.telemetry.metrics import prompt_fallbacks

        prompt_fallbacks.add(1, {"prompt": name})
        mark_degraded(DEGRADED_REASON)
        return prompt
