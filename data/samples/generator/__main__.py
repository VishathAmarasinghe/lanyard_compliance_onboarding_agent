"""Write the samples: `python -m data.samples.generator [TARGET ...] [--out DIR] [--check]`.

Targets: act1, act2, act3 and eval.

The targets default to all of them. The acts go to `data/samples/<act>/`; the evaluation set
goes to `eval/datasets/samples/` (SPEC-23). With `--out DIR`, each target goes to `DIR/<target>/`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from data.samples.generator import EVAL_SET, TARGETS, build

DEFAULT_OUT = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[3]
EVAL_OUT = REPO / "eval" / "datasets" / "samples"


def _folder(target: str, out: Path | None) -> Path:
    if out is not None:
        return out / target
    return EVAL_OUT if target == EVAL_SET else DEFAULT_OUT / target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m data.samples.generator")
    parser.add_argument(
        "acts", nargs="*", choices=[*TARGETS, []], help="targets to build (default: all)"
    )
    parser.add_argument("--out", type=Path, default=None, help="folder holding act1/ ... eval/")
    parser.add_argument(
        "--check", action="store_true", help="write nothing; exit 1 if any file would change"
    )
    args = parser.parse_args(argv)
    targets = args.acts or list(TARGETS)
    changed: list[str] = []
    for target in targets:
        folder = _folder(target, args.out)
        for name, data in build(target).items():
            path = folder / name
            if path.exists() and path.read_bytes() == data:
                continue
            changed.append(str(path))
            if not args.check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
    verb = "would change" if args.check else "written"
    for changed_path in changed:
        print(f"{verb}: {changed_path}")
    if not changed:
        print("samples are up to date")
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
