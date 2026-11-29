"""Load and validate the client folders and shared rules (review addition R03-4).

    config/shared/rules.yaml           country and agency rule sets
    config/shared/client-defaults.yaml agency defaults a new client starts from (SPEC-31)
    config/clients/<client_id>/
        settings.yaml                  ClientSettings
        rules.yaml                     the client's own rule sets (may be an empty list)
        templates/<purpose>.txt        email templates: candidate_request, reminder, welcome, ...

Everything is validated against the contracts before anything is written. Values may use
`${NAME}` or `${NAME:-default}` to take demo addresses from the environment.
"""

from __future__ import annotations

import os
import re
import string
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.settings import (
    ClientDefaults,
    ClientSettings,
    RuleLayer,
    RuleSet,
    SettingsError,
    load_client_defaults,
    load_client_settings,
    load_rule_sets,
)

REQUIRED_TEMPLATES = (EmailPurpose.CANDIDATE_REQUEST, EmailPurpose.REMINDER, EmailPurpose.WELCOME)
TEMPLATE_FIELDS = frozenset(
    {
        "candidate_first_name",
        "candidate_name",
        "client_name",
        "role",
        "start_date",
        "missing_items",
        "accepted_formats",
        "coordinator_name",
        "case_id",
        "signoff_link",
        "signoff_expires",
    }
)
_ENV_REFERENCE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::-([^}]*))?\}")


class SeedConfigError(ValueError):
    """A config file is invalid. The message names the file and what is wrong."""


@dataclass(frozen=True)
class EmailTemplate:
    purpose: EmailPurpose
    subject: str
    body: str
    source: str


@dataclass(frozen=True)
class ClientConfig:
    settings: ClientSettings
    rule_sets: list[RuleSet]
    templates: list[EmailTemplate]
    settings_source: str


@dataclass(frozen=True)
class SeedConfig:
    shared_rule_sets: list[RuleSet]
    client_defaults: ClientDefaults
    clients: list[ClientConfig] = field(default_factory=list)

    def all_rule_sets(self) -> list[tuple[RuleSet, str]]:
        found = [(rs, "config/shared/rules.yaml") for rs in self.shared_rule_sets]
        for client in self.clients:
            source = client.settings_source.replace("settings.yaml", "rules.yaml")
            found.extend((rs, source) for rs in client.rule_sets)
        return found


def _substitute(value: Any, env: Mapping[str, str], source: str) -> Any:
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in env and env[name] != "":
                return env[name]
            if default is not None:
                return default
            raise SeedConfigError(f"{source}: ${{{name}}} is not set and has no default")

        return _ENV_REFERENCE.sub(replace, value)
    if isinstance(value, list):
        return [_substitute(item, env, source) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, env, source) for key, item in value.items()}
    return value


def _read_yaml(path: Path, root: Path, env: Mapping[str, str]) -> Any:
    source = str(path.relative_to(root))
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SeedConfigError(f"{source} is missing") from None
    except yaml.YAMLError as error:
        raise SeedConfigError(f"{source} is not valid YAML: {error}") from None
    return _substitute(data, env, source)


def _load_template(path: Path, root: Path) -> EmailTemplate:
    source = str(path.relative_to(root))
    text = path.read_text(encoding="utf-8")
    first, _, rest = text.partition("\n")
    if not first.startswith("Subject: ") or not rest.startswith("\n"):
        raise SeedConfigError(f"{source}: the first line must be 'Subject: ...', then a blank line")
    subject, body = first.removeprefix("Subject: ").strip(), rest[1:].rstrip() + "\n"
    for part in (subject, body):
        for _, name, _, _ in string.Formatter().parse(part):
            if name is not None and name not in TEMPLATE_FIELDS:
                allowed = ", ".join(sorted(TEMPLATE_FIELDS))
                raise SeedConfigError(f"{source}: unknown placeholder {{{name}}}; use {allowed}")
    try:
        purpose = EmailPurpose(path.stem)
    except ValueError:
        names = ", ".join(p.value for p in EmailPurpose)
        raise SeedConfigError(f"{source}: the file name must be one of {names}") from None
    return EmailTemplate(purpose=purpose, subject=subject, body=body, source=source)


def _load_client(folder: Path, root: Path, env: Mapping[str, str]) -> ClientConfig:
    settings_path = folder / "settings.yaml"
    settings_source = str(settings_path.relative_to(root))
    data = _read_yaml(settings_path, root, env)
    if not isinstance(data, dict):
        raise SeedConfigError(f"{settings_source}: expected a mapping of settings")
    try:
        settings = load_client_settings(data, source=settings_source)
    except SettingsError as error:
        raise SeedConfigError(str(error)) from None
    if settings.client_id != folder.name:
        raise SeedConfigError(
            f"{settings_source}: client_id {settings.client_id!r} must match the folder name"
        )

    rules_path = folder / "rules.yaml"
    rules_source = str(rules_path.relative_to(root))
    try:
        rule_sets = load_rule_sets(_read_yaml(rules_path, root, env) or [], source=rules_source)
    except SettingsError as error:
        raise SeedConfigError(str(error)) from None
    for rule_set in rule_sets:
        if rule_set.layer is not RuleLayer.CLIENT or rule_set.scope != settings.client_id:
            raise SeedConfigError(
                f"{rules_source}: only client rule sets with scope {settings.client_id!r} "
                "belong here; country and agency rules go in config/shared/rules.yaml"
            )

    templates = [_load_template(p, root) for p in sorted((folder / "templates").glob("*.txt"))]
    present = {t.purpose for t in templates}
    missing = [p.value for p in REQUIRED_TEMPLATES if p not in present]
    if missing:
        raise SeedConfigError(
            f"{folder.relative_to(root)}/templates is missing {', '.join(missing)}.txt"
        )
    return ClientConfig(settings, rule_sets, templates, settings_source)


def load_seed_config(
    root: Path, env: Mapping[str, str] | None = None, *, clients: bool = True
) -> SeedConfig:
    """Read and validate `config/` under the repository root; raise `SeedConfigError`.

    `clients=False` (the bootstrap profile) reads only `config/shared/`.
    """
    env = os.environ if env is None else env
    shared_path = root / "config" / "shared" / "rules.yaml"
    try:
        shared = load_rule_sets(
            _read_yaml(shared_path, root, env) or [], source="config/shared/rules.yaml"
        )
    except SettingsError as error:
        raise SeedConfigError(str(error)) from None
    for rule_set in shared:
        if rule_set.layer is RuleLayer.CLIENT:
            raise SeedConfigError(
                "config/shared/rules.yaml: client rule sets belong in config/clients/<id>/"
            )

    defaults_path = root / "config" / "shared" / "client-defaults.yaml"
    defaults_data = _read_yaml(defaults_path, root, env)
    if not isinstance(defaults_data, dict):
        raise SeedConfigError("config/shared/client-defaults.yaml: expected a mapping")
    try:
        defaults = load_client_defaults(defaults_data, source="config/shared/client-defaults.yaml")
    except SettingsError as error:
        raise SeedConfigError(str(error)) from None

    if not clients:
        return SeedConfig(shared_rule_sets=shared, client_defaults=defaults)
    folders = sorted(p for p in (root / "config" / "clients").iterdir() if p.is_dir())
    found = [_load_client(folder, root, env) for folder in folders]
    if not found:
        raise SeedConfigError("config/clients has no client folders")
    return SeedConfig(shared_rule_sets=shared, client_defaults=defaults, clients=found)
