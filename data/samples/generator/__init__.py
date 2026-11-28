"""The synthetic sample generator (SPEC-11 commit 6, R11-8), extended for evaluation (SPEC-23).

    python -m data.samples.generator act1 act2 act3          # rewrite data/samples/act*/
    python -m data.samples.generator eval                    # rewrite eval/datasets/samples/
    python -m data.samples.generator act1 --out /tmp/x       # somewhere else
    python -m data.samples.generator --check                 # fail if the files would change

Every sample is fictional and carries the visible `common.WATERMARK` (rule 13). The evaluation
set's broken and adversarial attachments (EICAR, an archive bomb, a password-protected PDF and
so on) are never written by the CLI: `adversarial` builds them at run time.
"""

from __future__ import annotations

from collections.abc import Callable

from data.samples.generator import act1, act2, act3, evalset

ACTS: dict[str, Callable[[], dict[str, bytes]]] = {
    "act1": act1.build,
    "act2": act2.build,
    "act3": act3.build,
}

EVAL_SET = "eval"
"""The evaluation set's target name: written to `eval/datasets/samples/` (SPEC-23)."""

TARGETS: dict[str, Callable[[], dict[str, bytes]]] = {**ACTS, EVAL_SET: evalset.build}


def build(act: str) -> dict[str, bytes]:
    """The files of one act (or of the evaluation set), by relative path."""
    return TARGETS[act]()


__all__ = ["ACTS", "EVAL_SET", "TARGETS", "build"]
