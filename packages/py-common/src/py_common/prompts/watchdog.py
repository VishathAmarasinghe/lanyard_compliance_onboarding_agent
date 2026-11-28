"""The prompt watchdog process (architecture section 14; SPEC-22 commit 4, R22-3).

Every `PROMPT_WATCHDOG_INTERVAL_SECONDS` (60) it reads the latest approved `production` release
of each prompt from `prompt_releases`, compares it with the live label in Langfuse, and moves a
label that someone moved by hand back to the approved version. Each mismatch counts
`lanyard_prompt_watchdog_mismatches` (the SPEC-21 alert) and writes an audit row per tenant.

Its database role, `lanyard_prompt_watchdog`, can read `prompt_releases` and write audit rows,
nothing else: it can restore the approved version but never approve one.

    lanyard-prompt-watchdog            # the container's entry point
    python -m py_common.prompts.watchdog --once
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
from typing import Any

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text

from py_common.db import Database
from py_common.heartbeat import PROMPT_WATCHDOG, is_fresh
from py_common.log import configure_logging
from py_common.prompts.release import (
    LATEST_RELEASES,
    PRODUCTION,
    LabelCheck,
    check_labels,
)

log = logging.getLogger(__name__)

SERVICE = "prompt-watchdog"
HEARTBEAT_FILE = PROMPT_WATCHDOG  # `python -m py_common.heartbeat prompt-watchdog` reads it
_AUDIT = text(
    "INSERT INTO audit_log (tenant_id, actor, action, target, details) "
    "VALUES (:tenant, 'prompt-watchdog', 'prompt.label_reverted', :target, "
    "CAST(:details AS jsonb))"
)


class WatchdogSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    interval_seconds: int = Field(
        default=60, ge=5, validation_alias=AliasChoices("PROMPT_WATCHDOG_INTERVAL_SECONDS")
    )
    label: str = Field(default=PRODUCTION, validation_alias=AliasChoices("PROMPTS_LABEL"))
    fix: bool = Field(default=True, validation_alias=AliasChoices("PROMPT_WATCHDOG_FIX"))


class PromptWatchdog:
    def __init__(
        self,
        db: Database,
        client: Any,
        *,
        tenants: list[str],
        settings: WatchdogSettings | None = None,
    ) -> None:
        if not tenants:
            raise ValueError("the watchdog needs at least one tenant for its audit rows")
        self._db = db
        self._client = client
        self._tenants = tenants
        self.settings = settings or WatchdogSettings()

    async def approved(self) -> dict[str, int]:
        # prompt_releases is not tenant data; any tenant's transaction reads all of it.
        async with self._db.transaction(self._tenants[0]) as conn:
            rows = (await conn.execute(text(LATEST_RELEASES), {"label": self.settings.label})).all()
        return {row.name: int(row.version) for row in rows}

    async def check_once(self) -> list[LabelCheck]:
        from py_common.telemetry import metrics as m

        approved = await self.approved()
        checks = await asyncio.to_thread(
            check_labels, self._client, approved, label=self.settings.label, fix=self.settings.fix
        )
        moved = [c for c in checks if c.result in ("reverted", "missing", "unapproved")]
        for check in moved:
            m.prompt_watchdog_mismatches.add(1, {"prompt": check.name, "result": check.result})
            log.error(
                "production label does not match the approved release",
                extra={
                    "prompt_name": check.name,
                    "approved_version": check.approved,
                    "live_version": check.live,
                    "result": check.result,
                    "moved_back": self.settings.fix and check.result != "unapproved",
                },
            )
        await self._audit(moved)
        errors = any(c.result == "error" for c in checks)
        outcome = "error" if errors else ("mismatch" if moved else "ok")
        m.prompt_watchdog_checks.add(1, {"result": outcome})
        log.info(
            "prompt labels checked",
            extra={"prompts": len(checks), "mismatches": len(moved), "result": outcome},
        )
        return checks

    async def _audit(self, checks: list[LabelCheck]) -> None:
        if not checks:
            return
        for tenant in self._tenants:
            async with self._db.transaction(tenant) as conn:
                for check in checks:
                    await conn.execute(
                        _AUDIT,
                        {
                            "tenant": tenant,
                            "target": f"{check.name}@{check.approved}",
                            "details": json.dumps(
                                {
                                    "label": self.settings.label,
                                    "live_version": check.live,
                                    "result": check.result,
                                    "moved_back": self.settings.fix
                                    and check.result != "unapproved",
                                }
                            ),
                        },
                    )

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.check_once()
            except Exception:
                log.exception("prompt watchdog pass failed")
            # Health means the loop runs; failed passes show in lanyard_prompt_watchdog_checks.
            HEARTBEAT_FILE.touch()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.settings.interval_seconds)


def heartbeat_is_fresh(max_age_s: float = 180.0) -> bool:
    return is_fresh(HEARTBEAT_FILE, max_age_s)


async def _serve(once: bool) -> int:
    from py_common.settings import PostgresSettings, ServiceSettings, postgres_url
    from py_common.telemetry import init_telemetry
    from py_common.telemetry.langfuse import standalone_client

    configure_logging(SERVICE)
    init_telemetry(SERVICE, langfuse=False)
    db = Database(postgres_url("PROMPT_WATCHDOG"), pool_size=PostgresSettings().pool_size)
    watchdog = PromptWatchdog(db, standalone_client(), tenants=ServiceSettings().tenant_ids())
    try:
        if once:
            checks = await watchdog.check_once()
            return 1 if any(c.result != "ok" for c in checks) else 0
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        log.info(
            "prompt watchdog started", extra={"interval_s": watchdog.settings.interval_seconds}
        )
        await watchdog.run(stop)
        return 0
    finally:
        await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--once", action="store_true", help="one pass; exit 1 on a mismatch")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_serve(args.once)))


if __name__ == "__main__":
    main()
