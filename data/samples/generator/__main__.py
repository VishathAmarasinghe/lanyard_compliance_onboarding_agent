"""Write the act samples: `python -m data.samples.generator [act1 act2 act3] [--out DIR] [--check]`.

The acts default to all three.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from data.samples.generator import ACTS, build

DEFAULT_OUT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m data.samples.generator")
    parser.add_argument("acts", nargs="*", choices=[*ACTS, []], help="acts to build (default: all)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="folder holding act1/ ...")
    parser.add_argument(
        "--check", action="store_true", help="write nothing; exit 1 if any file would change"
    )
    args = parser.parse_args(argv)
    acts = args.acts or list(ACTS)
    changed: list[str] = []
    for act in acts:
        folder: Path = args.out / act
        for name, data in build(act).items():
            path = folder / name
            if path.exists() and path.read_bytes() == data:
                continue
            changed.append(str(path))
            if not args.check:
                folder.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
    verb = "would change" if args.check else "written"
    for changed_path in changed:
        print(f"{verb}: {changed_path}")
    if not changed:
        print("samples are up to date")
    return 1 if args.check and changed else 0


if __name__ == "__main__":
    sys.exit(main())
