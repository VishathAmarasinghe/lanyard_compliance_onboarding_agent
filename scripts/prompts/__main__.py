"""Prompt releases (architecture section 14; SPEC-22). Run from the repository root:

    python scripts/prompts publish [--message TEXT]        # changed sources -> new staging versions
    python scripts/prompts promote --eval-run-id RUN NAME@VERSION ...   # CI only, after the gate
    python scripts/prompts promote --eval-run-id RUN --staging          # every staging version
    python scripts/prompts bundle [--from langfuse|local]  # prompts/bundle.json for the images
    python scripts/prompts check [--fix]                   # one watchdog pass (exit 1: mismatch)
    python scripts/prompts list                            # sources, hashes and examples

Langfuse comes from LANGFUSE_BASE_URL, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY. `promote`
writes `prompt_releases` as the `lanyard_prompts` database role (POSTGRES_PROMPTS_PASSWORD), which
only CI holds; `check` reads it as `lanyard_prompt_watchdog`. `make prompts-publish` and the other
`prompts-*` targets run these with the settings from `.env`.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from py_common.prompts import PromptError, load_sources, write_bundle
from py_common.prompts.release import (
    LATEST_RELEASES,
    PRODUCTION,
    STAGING,
    Release,
    bundle_prompts,
    check_labels,
    check_release,
    move_label,
    publish,
    release_statements,
)

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = ROOT / "prompts"


def _client() -> Any:
    from py_common.telemetry.langfuse import langfuse_configured, standalone_client

    if not langfuse_configured():
        raise PromptError("set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY (and LANGFUSE_BASE_URL)")
    return standalone_client()


def _engine(role: str) -> Any:
    from py_common.settings import postgres_url
    from sqlalchemy import create_engine

    return create_engine(postgres_url(role))


def _tenants() -> list[str]:
    from py_common.settings import ServiceSettings

    return ServiceSettings().tenant_ids()


def cmd_list(args: argparse.Namespace) -> int:
    for name, source in sorted(load_sources(args.prompts).items()):
        variants = ",".join(["primary", *sorted(source.variants)])
        examples = f" examples={len(source.examples)}" if source.examples else ""
        print(f"{name:42} {source.sha256[:12]} {variants}{examples}  ({source.path})")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    results = publish(_client(), load_sources(args.prompts), label=STAGING, message=args.message)
    for r in results:
        print(f"{'created' if r.created else 'unchanged':9} {r.name}@{r.version}")
    print(f"{sum(r.created for r in results)} new {STAGING} version(s)")
    return 0


def _releases(client: Any, args: argparse.Namespace) -> list[Release]:
    by = args.released_by or os.environ.get("GITHUB_ACTOR") or "ci"
    releases = []
    if args.staging:
        for name in sorted(load_sources(args.prompts)):
            staged = client.get_prompt(name, label=STAGING, type="text", cache_ttl_seconds=0)
            releases.append(Release(name, int(staged.version), args.eval_run_id, by))
    for ref in args.refs:
        name, sep, version = ref.rpartition("@")
        if not sep or not version.isdigit():
            raise PromptError(f"{ref}: expected NAME@VERSION")
        releases.append(Release(name, int(version), args.eval_run_id, by))
    if not releases:
        raise PromptError("name at least one NAME@VERSION, or --staging")
    return releases


def cmd_promote(args: argparse.Namespace) -> int:
    from sqlalchemy import text

    client = _client()
    releases = _releases(client, args)
    for release in releases:
        check_release(client, release)
    tenants = _tenants()
    # The approval is recorded first: if moving the label then fails, the watchdog moves it.
    with _engine("PROMPTS").begin() as db:
        for release in releases:
            for statement, params in release_statements(release, tenants):
                # Audit rows are tenant data (row-level security): each under its own tenant.
                tenant = params.get("tenant", tenants[0])
                db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
                db.execute(text(statement), params)
    for release in releases:
        move_label(client, release.name, release.version, PRODUCTION)
        print(f"promoted {release.name}@{release.version} (eval run {release.eval_run_id})")
    return 0


def cmd_bundle(args: argparse.Namespace) -> int:
    sources = load_sources(args.prompts)
    client = _client() if args.source == "langfuse" else None
    prompts = bundle_prompts(sources, client=client, label=args.label)
    built_from = f"langfuse:{args.label}" if client is not None else "local"
    out = args.out or args.prompts / "bundle.json"
    write_bundle(out, prompts, built_from=built_from)
    versions = {name: p.version for name, p in sorted(prompts.items())}
    print(f"wrote {out} ({built_from}): {json.dumps(versions)}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from sqlalchemy import text

    tenants = _tenants()
    with _engine("PROMPT_WATCHDOG").begin() as db:
        db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenants[0]})
        rows = db.execute(text(LATEST_RELEASES), {"label": PRODUCTION}).all()
    approved = {row.name: int(row.version) for row in rows}
    checks = check_labels(_client(), approved, fix=args.fix)
    for c in checks:
        print(f"{c.result:10} {c.name}  approved={c.approved} live={c.live}")
    return 0 if all(c.result == "ok" for c in checks) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/prompts", description="Prompt releases")
    parser.add_argument("--prompts", type=Path, default=PROMPTS, help="the prompt sources")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list sources").set_defaults(run=cmd_list)
    p = sub.add_parser("publish", help="publish changed sources as staging versions")
    p.add_argument("--message", help="the commit message on each new version")
    p.set_defaults(run=cmd_publish)
    p = sub.add_parser("promote", help="approve versions and move production (CI only)")
    p.add_argument("refs", nargs="*", metavar="NAME@VERSION")
    p.add_argument("--staging", action="store_true", help="promote every current staging version")
    p.add_argument("--eval-run-id", required=True, help="the evaluation run that passed the gate")
    p.add_argument("--released-by", help="who promotes (default: GITHUB_ACTOR or ci)")
    p.set_defaults(run=cmd_promote)
    p = sub.add_parser("bundle", help="write the bundled copy built into the images")
    p.add_argument("--from", dest="source", choices=["langfuse", "local"], default="langfuse")
    p.add_argument("--label", default=PRODUCTION)
    p.add_argument("--out", type=Path)
    p.set_defaults(run=cmd_bundle)
    p = sub.add_parser("check", help="one watchdog pass: compare production with the releases")
    p.add_argument("--fix", action="store_true", help="move mismatched labels back")
    p.set_defaults(run=cmd_check)
    args = parser.parse_args(argv)
    # The SDK logs every 404 it meets while looking for a version; those are expected here.
    logging.getLogger("langfuse").setLevel(logging.ERROR)
    try:
        code: int = args.run(args)
    except PromptError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    sys.exit(main())
