"""The knowledge agent's citation check: the shared grounded-answer check (`chat.citations`),
with the knowledge agent's tags (`[P#]` passages, `[R#]` checklist lines) and its "could not
find" answer. Moved to `lanyard_workflow.chat` when the case copilot (SPEC-35) began to share it.
"""

from __future__ import annotations

from lanyard_workflow.chat.citations import NO_ANSWER, Checked, check_answer, sentences

NOT_FOUND = "I could not find a rule for that in the selected documents."

__all__ = ["NOT_FOUND", "NO_ANSWER", "Checked", "check_answer", "sentences"]
