"""`python -m lanyard_workflow.retention [--client ID] [--dry-run] [--now ISO]`, used by
`make retention-run` (SPEC-18 R18-1). Prints what was (or would be) deleted as JSON."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime

from py_common.db import Database
from py_common.settings import ServiceSettings, postgres_url

from lanyard_workflow.retention.job import RetentionJob


async def _run(args: argparse.Namespace) -> int:
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    db = Database(postgres_url("WORKFLOW"), pool_size=2)
    try:
        job = RetentionJob(db)
        out = []
        for tenant in ServiceSettings(service_name="retention").tenant_ids():
            report = await job.run(tenant, now=now, client=args.client, dry_run=args.dry_run)
            out.append(
                {
                    "tenant": tenant,
                    "dry_run": report.dry_run,
                    "cases": report.cases,
                    "policy_files": report.policy_files,
                }
            )
        print(json.dumps(out, indent=2, default=str))
    finally:
        await db.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_workflow.retention")
    parser.add_argument("--client", help="only this client")
    parser.add_argument("--dry-run", action="store_true", help="list, change nothing")
    parser.add_argument("--now", help="the time to judge retention by (ISO 8601)")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
