"""Fail when a workflow or local action uses another action by tag or branch (SPEC-24).

Every `uses:` must name a full 40-character commit SHA (`owner/repo@<sha>  # vX.Y.Z`); a local
action (`./...`) or a Docker image pinned by digest (`docker://...@sha256:...`) is also allowed.
Architecture section 20: a tag can be moved to point at other code; a commit cannot.

    python3 .github/scripts/check_action_pins.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
USES = re.compile(r"^\s*-?\s*uses:\s*['\"]?([^'\"\s#]+)")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
DIGEST = re.compile(r"^docker://[^@]+@sha256:[0-9a-f]{64}$")


def problems(root: Path = ROOT) -> list[str]:
    files = sorted(
        [*root.glob(".github/workflows/*.y*ml"), *root.glob(".github/actions/**/action.y*ml")]
    )
    found: list[str] = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            match = USES.match(line)
            if not match:
                continue
            ref = match.group(1)
            if ref.startswith("./") or PINNED.match(ref) or DIGEST.match(ref):
                continue
            found.append(f"{path.relative_to(root)}:{number}: {ref} is not pinned to a commit SHA")
    return found


def main() -> int:
    found = problems()
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    print("every action is pinned to a commit SHA")
    return 0


if __name__ == "__main__":
    sys.exit(main())
