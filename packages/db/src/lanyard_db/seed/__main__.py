"""Command line: `python -m lanyard_db.seed [--profile bootstrap|demo] [--scenario twist]
[--today YYYY-MM-DD] [--root PATH]`.

Two profiles (SPEC-31 build 6, ADR-0049):
- `bootstrap`: what production starts from. The tenant with its client defaults
  (`config/shared/client-defaults.yaml`), the shared country and agency rule layers
  (`config/shared/rules.yaml`) and two users from `PROD_ADMIN_*` and `PROD_LEAD_*`. Nothing else.
- `demo` (the default, `make seed`): the bootstrap's tenant and layers plus the demo clients,
  users, contacts, candidates and placements. It refuses to run when
  `LANYARD_ENVIRONMENT=production`.

Validates every config file and setting first; if anything is invalid it names the file and
field and writes nothing. Otherwise it upserts everything in one transaction.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine

from lanyard_db.identity import IdentityCipher, IdentityKeyError
from lanyard_db.seed.config import SeedConfigError, load_seed_config
from lanyard_db.seed.demo import DemoSettingsError, bootstrap_users, build_demo, user_passwords
from lanyard_db.seed.writer import SeedConflictError, SeedReport, seed_bootstrap, seed_database
from lanyard_db.settings import DatabaseSettings, SettingsMissingError

SCENARIOS = ("base", "twist")
PROFILES = ("bootstrap", "demo")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_db.seed")
    parser.add_argument(
        "--profile",
        choices=PROFILES,
        default="demo",
        help="'bootstrap' for production (tenant, shared layers, two users); 'demo' for laptops",
    )
    parser.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="base",
        help="'twist' adds Kasun's Northbank placement (SPEC-27); demo profile only",
    )
    parser.add_argument(
        "--today",
        type=date.fromisoformat,
        default=None,
        help="date the demo start dates are relative to (default: today)",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    args = parser.parse_args(argv)

    if args.profile == "demo" and os.environ.get("LANYARD_ENVIRONMENT", "") == "production":
        print(
            "seed: nothing written.\nThe demo profile never runs in production; "
            "use --profile bootstrap.",
            file=sys.stderr,
        )
        return 2

    try:
        config = load_seed_config(args.root.resolve(), clients=args.profile == "demo")
        settings = DatabaseSettings.from_env()
        if args.profile == "bootstrap":
            users, passwords = bootstrap_users(os.environ)
        else:
            passwords = user_passwords(os.environ)
            cipher = IdentityCipher.from_env()
            demo = build_demo(args.today or date.today(), twist=args.scenario == "twist")
    except (SeedConfigError, DemoSettingsError, IdentityKeyError, SettingsMissingError) as error:
        print(f"seed: nothing written.\n{error}", file=sys.stderr)
        return 1

    engine = create_engine(settings.url())
    report: SeedReport
    try:
        with engine.begin() as connection:
            if args.profile == "bootstrap":
                report = seed_bootstrap(connection, config, users, passwords)
            else:
                report = seed_database(connection, config, demo, cipher=cipher, passwords=passwords)
    except SeedConflictError as error:
        print(f"seed: nothing written.\n{error}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    label = "bootstrap" if args.profile == "bootstrap" else f"demo, scenario {args.scenario}"
    print(f"seeded database {settings.database} ({label}):")
    for line in report.lines():
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
