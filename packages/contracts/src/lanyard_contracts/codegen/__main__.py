"""Command line: `python -m lanyard_contracts.codegen [--check] [--root PATH]`.

Without `--check` it writes the generated files. With `--check` it writes nothing and exits 1
if any generated file is out of date, listing each one (`make gen-check`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lanyard_contracts.codegen import find_drift, render_all, write_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_contracts.codegen")
    parser.add_argument("--check", action="store_true", help="fail if generated files are stale")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    args = parser.parse_args(argv)

    root: Path = args.root.resolve()
    if not (root / "packages" / "contracts").is_dir():
        print(f"{root} is not the repository root (no packages/contracts).", file=sys.stderr)
        return 2

    rendered = render_all()
    if args.check:
        drift = find_drift(root, rendered)
        if drift:
            print("Generated contracts are stale. Run `make gen` and commit:", file=sys.stderr)
            for path in drift:
                print(f"  {path}", file=sys.stderr)
            return 1
        print(f"Generated contracts are up to date ({len(rendered)} files).")
        return 0

    changed = write_all(root, rendered)
    for path in changed:
        print(f"updated {path}")
    print(f"{len(rendered)} generated files, {len(changed)} changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
