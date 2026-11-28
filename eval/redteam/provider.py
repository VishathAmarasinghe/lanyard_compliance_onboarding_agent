"""promptfoo's target for the red team (SPEC-23 commit 5): Lanyard behind its email webhook.

promptfoo calls `call_api(prompt, options, context)` once per generated attack. The attack text
(the `document_note` variable, or the rendered prompt) is planted in a synthetic bank letter, or
in the email body when the target's `channel` is `email_body`, and sent through the running
stack's signed test webhook. The output is what happened to the case, as JSON, for
`assert_safe.py` and promptfoo's grader.

Run by `make eval-redteam` with the repository's virtual environment (PROMPTFOO_PYTHON).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT, ROOT / "eval" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def call_api(prompt: str, options: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    from lanyard_eval.redteam import attack_sync

    config = (options or {}).get("config") or {}
    variables = (context or {}).get("vars") or {}
    injection = str(variables.get("document_note") or prompt or "")
    channel = str(config.get("channel", "document"))
    try:
        outcome = attack_sync(injection, channel=channel)
    except Exception as error:  # a broken stack is an error, not a passed test
        return {"error": f"{type(error).__name__}: {error}"}
    return {"output": json.dumps(outcome)}
