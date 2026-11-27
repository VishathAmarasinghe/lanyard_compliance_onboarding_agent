"""Command line: `python -m lanyard_db.seed [--scenario twist] [--today YYYY-MM-DD] [--root PATH]`.

Validates every config file and demo setting first; if anything is invalid it names the file
and field and writes nothing. Otherwise it upserts everything in one transaction (`make seed`).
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
from lanyard_db.seed.demo import DemoSettingsError, build_demo, user_passwords
from lanyard_db.seed.writer import SeedConflictError, seed_database
from lanyard_db.settings import DatabaseSettings, SettingsMissingError

SCENARIOS = ("base", "twist")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_db.seed")
    parser.add_argument(
        "--scenario",
        choices=SCENARIOS,
        default="base",
        help="'twist' adds Kasun's Northbank placement (SPEC-27)",
    )
    parser.add_argument(
        "--today",
        type=date.fromisoformat,
        default=None,
        help="date the demo start dates are relative to (default: today)",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repository root")
    args = parser.parse_args(argv)

    try:
        config = load_seed_config(args.root.resolve())
        passwords = user_passwords(os.environ)
        cipher = IdentityCipher.from_env()
        demo = build_demo(args.today or date.today(), twist=args.scenario == "twist")
        settings = DatabaseSettings.from_env()
    except (SeedConfigError, DemoSettingsError, IdentityKeyError, SettingsMissingError) as error:
        print(f"seed: nothing written.\n{error}", file=sys.stderr)
        return 1

    engine = create_engine(settings.url())
    try:
        with engine.begin() as connection:
            report = seed_database(connection, config, demo, cipher=cipher, passwords=passwords)
    except SeedConflictError as error:
        print(f"seed: nothing written.\n{error}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    print(f"seeded database {settings.database} (scenario {args.scenario}):")
    for line in report.lines():
        print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
