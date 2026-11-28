"""Versioned prompts (architecture section 14; SPEC-22).

- `sources`: the git sources in `prompts/**/*.yaml`, their variants and the example pool.
- `loader`: `PromptLoader().get(name)`, from the sources (`PROMPTS_SOURCE=local`) or from
  Langfuse by label with a 60-second cache and the bundled copy as the last resort.
"""

from py_common.prompts.loader import (
    DEGRADED_REASON,
    LOCAL_VERSION,
    Prompt,
    PromptLoader,
    PromptSettings,
    default_prompts_dir,
    from_source,
    read_bundle,
    write_bundle,
)
from py_common.prompts.sources import (
    Example,
    PromptError,
    PromptSource,
    load_examples,
    load_sources,
    parse_source,
)

__all__ = [
    "DEGRADED_REASON",
    "LOCAL_VERSION",
    "Example",
    "Prompt",
    "PromptError",
    "PromptLoader",
    "PromptSettings",
    "PromptSource",
    "default_prompts_dir",
    "from_source",
    "load_examples",
    "load_sources",
    "parse_source",
    "read_bundle",
    "write_bundle",
]
