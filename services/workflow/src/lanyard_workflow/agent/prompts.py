"""The agent's prompts from `prompts/agent/` (architecture section 14; Langfuse in SPEC-22).

Two variants of `lanyard/agent/system`: the primary, and the fallback written for the fallback
provider (Anthropic, which cannot be forced to call a tool, so the instruction to end with
`propose_route` is stated more firmly). The harness records the name and version of each one a
run used. No client rule is ever in a prompt.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path

from lanyard_read_document.prompts import Prompt, parse_prompt


@dataclass(frozen=True)
class AgentPrompts:
    primary: Prompt
    fallback: Prompt
    draft: Prompt

    @property
    def versions(self) -> dict[str, int]:
        return {p.name: p.version for p in (self.primary, self.fallback, self.draft)}


def _read(path: Path) -> Prompt:
    return parse_prompt(path.read_text(encoding="utf-8"), source=str(path))


@cache
def load_agent_prompts(root: Path) -> AgentPrompts:
    return AgentPrompts(
        primary=_read(root / "agent" / "system.md"),
        fallback=_read(root / "agent" / "system.fallback.md"),
        draft=_read(root / "draft" / "candidate_request.md"),
    )
