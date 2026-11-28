"""Locust's side of the load test (R23-7): send every prepared email through the signed webhook.

`python -m lanyard_eval.load` (`make eval-load`) prepares the placements and the raw emails in
`eval/reports/load/plan.json`, runs this file headless, then measures the drain. Each simulated
user takes the next email from the plan; the run stops when the plan is empty. The roster goes
first so the bulk lane is full when the urgent placements arrive.

Runs in the layered environment from eval/requirements-load.txt (Locust is not a dependency of
the shared environment).
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from locust import HttpUser, between, events, task

_LOCK = threading.Lock()
_QUEUE: list[dict[str, Any]] = []


@events.test_start.add_listener  # type: ignore[untyped-decorator]
def _load_plan(environment: Any, **_: Any) -> None:
    plan = json.loads(Path(os.environ["LANYARD_LOAD_PLAN"]).read_text(encoding="utf-8"))
    emails = list(plan["emails"])
    # Roster first (it fills the bulk lane), then urgent and normal placements interleaved.
    emails.sort(key=lambda e: 0 if e["kind"] == "roster" else 1)
    with _LOCK:
        _QUEUE.clear()
        _QUEUE.extend(emails)
    del environment


def _next() -> dict[str, Any] | None:
    with _LOCK:
        return _QUEUE.pop(0) if _QUEUE else None


class WebhookSender(HttpUser):  # type: ignore[misc]
    wait_time = between(0.05, 0.2)

    @task  # type: ignore[untyped-decorator]
    def send(self) -> None:
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from lanyard_eval.stack import sign

        email = _next()
        if email is None:
            self.environment.runner.quit()
            return
        body = json.dumps({"raw": email["raw"]}).encode("utf-8")
        secret = os.environ.get("WEBHOOK_HMAC_SECRET", "")
        with self.client.post(
            "/v1/webhooks/email",
            data=body,
            headers=sign(secret, body),
            name=f"webhook:{email['kind']}",
            catch_response=True,
        ) as response:
            if response.status_code != 202:
                response.failure(f"{response.status_code}")
            elif json.loads(response.text or "{}").get("status") == "rate_limited":
                response.failure("rate limited")
                with _LOCK:
                    _QUEUE.append(email)
