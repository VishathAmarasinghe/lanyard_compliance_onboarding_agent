"""The agent's prompts (architecture section 14; SPEC-22).

`lanyard/agent/system` has two variants in one version: the primary, and the fallback written
for the fallback provider (Anthropic, which cannot be forced to call a tool, so the instruction
to end with `propose_route` is stated more firmly); a run that used it records
`lanyard/agent/system#fallback`. `lanyard/draft/candidate-request` writes the drafted request.
The prompts come from `py_common.prompts.PromptLoader`, fetched at the start of each run, so a
newly promoted version reaches the next case within the cache's minute. No client rule is ever
in a prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from py_common.prompts import Prompt, PromptLoader

SYSTEM = "lanyard/agent/system"
DRAFT = "lanyard/draft/candidate-request"
FALLBACK = "fallback"


@dataclass(frozen=True)
class AgentPrompts:
    primary: Prompt
    draft: Prompt

    @property
    def fallback(self) -> Prompt:
        return self.primary.variant(FALLBACK)

    @property
    def versions(self) -> dict[str, int]:
        return {p.name: p.version for p in (self.primary, self.fallback, self.draft)}

    @classmethod
    def load(cls, loader: PromptLoader) -> AgentPrompts:
        return cls(primary=loader.get(SYSTEM), draft=loader.get(DRAFT))


def load_agent_prompts(root: Path | PromptLoader) -> AgentPrompts:
    loader = root if isinstance(root, PromptLoader) else PromptLoader.for_dir(root)
    return AgentPrompts.load(loader)
