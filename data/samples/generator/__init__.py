"""The synthetic sample generator (SPEC-11 commit 6, R11-8). SPEC-23 extends it for evaluation.

    python -m data.samples.generator act1 act2 act3          # rewrite data/samples/act*/
    python -m data.samples.generator act1 --out /tmp/x       # somewhere else
    python -m data.samples.generator --check                 # fail if the files would change

Every sample is fictional and carries the visible `common.WATERMARK` (rule 13).
"""

from __future__ import annotations

from collections.abc import Callable

from data.samples.generator import act1, act2, act3

ACTS: dict[str, Callable[[], dict[str, bytes]]] = {
    "act1": act1.build,
    "act2": act2.build,
    "act3": act3.build,
}


def build(act: str) -> dict[str, bytes]:
    """The files of one act, by name."""
    return ACTS[act]()


__all__ = ["ACTS", "build"]
