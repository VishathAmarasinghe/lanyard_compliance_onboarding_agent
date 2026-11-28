"""Publish, promote, the watchdog and the bundle (SPEC-22 commits 2 and 4).

A fake Langfuse keeps versions and labels the way the server does (each create is a new
version, `latest` follows the newest, a label is on one version at a time), so the acceptance
rules are checked here: a changed source creates a new `staging` version only, and a
`production` label moved by hand goes back to the approved release. The same flow runs against
a real Langfuse in the live check recorded in the SPEC-22 decisions log.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from py_common.prompts import PromptError, load_sources
from py_common.prompts.release import (
    PRODUCTION,
    STAGING,
    Release,
    bundle_prompts,
    check_labels,
    check_release,
    publish,
    release_statements,
)
from py_common.prompts.watchdog import PromptWatchdog, WatchdogSettings

ROOT = Path(__file__).resolve().parents[3]
SOURCES = load_sources(ROOT / "prompts")


class NotFoundError(Exception):
    status_code = 404


@dataclass
class _Version:
    version: int
    prompt: str
    config: dict[str, Any]
    labels: set[str] = field(default_factory=set)


@dataclass
class _Meta:
    name: str


@dataclass
class _Page:
    data: list[_Meta]
    meta: Any = None


class _PromptsApi:
    def __init__(self, store: FakeLangfuse) -> None:
        self._store = store

    def list(self, *, label: str, page: int, limit: int) -> _Page:
        names = sorted(
            n for n, vs in self._store.prompts.items() if any(label in v.labels for v in vs)
        )
        return _Page([_Meta(n) for n in names[(page - 1) * limit : page * limit]])


@dataclass
class FakeLangfuse:
    prompts: dict[str, list[_Version]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.api = type("Api", (), {"prompts": _PromptsApi(self)})()

    def create_prompt(
        self, *, name: str, prompt: str, labels: list[str], config: dict[str, Any], **_: Any
    ) -> _Version:
        versions = self.prompts.setdefault(name, [])
        for v in versions:
            v.labels -= {*labels, "latest"}
        created = _Version(len(versions) + 1, prompt, config, {*labels, "latest"})
        versions.append(created)
        return created

    def update_prompt(self, *, name: str, version: int, new_labels: list[str]) -> None:
        for v in self.prompts[name]:
            v.labels -= set(new_labels)
        self.prompts[name][version - 1].labels |= set(new_labels)

    def get_prompt(
        self, name: str, *, label: str | None = None, version: int | None = None, **_: Any
    ) -> _Version:
        for v in self.prompts.get(name, []):
            if (version is not None and v.version == version) or (label and label in v.labels):
                return v
        raise NotFoundError(name)

    def label_of(self, name: str, label: str) -> int | None:
        found = [v.version for v in self.prompts.get(name, []) if label in v.labels]
        return found[0] if found else None


def _one(name: str = "lanyard/read/passport") -> dict[str, Any]:
    return {name: SOURCES[name]}


# ------------------------------------------------------------------------------ publish


def test_a_changed_source_creates_a_new_staging_version_only() -> None:
    client = FakeLangfuse()
    first = publish(client, _one())
    assert [(r.version, r.created) for r in first] == [(1, True)]
    client.update_prompt(name="lanyard/read/passport", version=1, new_labels=[PRODUCTION])

    # Unchanged: nothing new.
    assert [(r.version, r.created) for r in publish(client, _one())] == [(1, False)]

    changed = replace(SOURCES["lanyard/read/passport"], text="Document type: passport\nNew.\n")
    second = publish(client, {"lanyard/read/passport": changed})
    assert [(r.version, r.created) for r in second] == [(2, True)]
    assert client.label_of("lanyard/read/passport", STAGING) == 2
    assert client.label_of("lanyard/read/passport", PRODUCTION) == 1  # never moved by publish


def test_a_published_version_carries_its_variants_and_hash() -> None:
    client = FakeLangfuse()
    publish(client, _one("lanyard/agent/system"))
    version = client.prompts["lanyard/agent/system"][0]
    source = SOURCES["lanyard/agent/system"]
    assert version.prompt == source.text
    assert version.config["variants"]["fallback"] == source.variants["fallback"]
    assert version.config["source_sha256"] == source.sha256
    assert version.config["role"] == "agent"


def test_publish_refuses_the_production_label() -> None:
    with pytest.raises(PromptError, match="promote"):
        publish(FakeLangfuse(), _one(), label=PRODUCTION)


# ------------------------------------------------------------------------------ promote


def test_a_release_needs_a_published_version_and_an_eval_run() -> None:
    client = FakeLangfuse()
    publish(client, _one())
    check_release(client, Release("lanyard/read/passport", 1, "eval-7", "ci"))
    with pytest.raises(PromptError, match="no version 2"):
        check_release(client, Release("lanyard/read/passport", 2, "eval-7", "ci"))
    with pytest.raises(PromptError, match="published version"):
        check_release(client, Release("lanyard/read/passport", 0, "eval-7", "ci"))
    with pytest.raises(PromptError, match="evaluation run"):
        check_release(client, Release("lanyard/read/passport", 1, " ", "ci"))


def test_a_release_is_one_row_and_one_audit_row_per_tenant() -> None:
    statements = release_statements(
        Release("lanyard/read/nic", 3, "eval-9", "ci"), ["talentbridge", "acme"]
    )
    assert len(statements) == 3
    sql, params = statements[0]
    assert "INSERT INTO prompt_releases" in sql and "ON CONFLICT" in sql
    assert params == {
        "name": "lanyard/read/nic",
        "version": 3,
        "label": PRODUCTION,
        "eval_run_id": "eval-9",
        "released_by": "ci",
    }
    assert [p["tenant"] for _, p in statements[1:]] == ["talentbridge", "acme"]
    assert all(p["target"] == "lanyard/read/nic@3" for _, p in statements[1:])


# ------------------------------------------------------------------------------ watchdog


def _released(client: FakeLangfuse) -> None:
    publish(client, _one())
    changed = replace(SOURCES["lanyard/read/passport"], text="Document type: passport\nv2.\n")
    publish(client, {"lanyard/read/passport": changed})
    client.update_prompt(name="lanyard/read/passport", version=1, new_labels=[PRODUCTION])


def test_a_production_label_moved_by_hand_is_moved_back() -> None:
    client = FakeLangfuse()
    _released(client)
    approved = {"lanyard/read/passport": 1}
    assert [c.result for c in check_labels(client, approved)] == ["ok"]

    client.update_prompt(name="lanyard/read/passport", version=2, new_labels=[PRODUCTION])
    checks = check_labels(client, approved)
    assert [(c.result, c.approved, c.live) for c in checks] == [("reverted", 1, 2)]
    assert client.label_of("lanyard/read/passport", PRODUCTION) == 1


def test_without_fix_the_watchdog_only_reports() -> None:
    client = FakeLangfuse()
    _released(client)
    client.update_prompt(name="lanyard/read/passport", version=2, new_labels=[PRODUCTION])
    checks = check_labels(client, {"lanyard/read/passport": 1}, fix=False)
    assert checks[0].result == "reverted"
    assert client.label_of("lanyard/read/passport", PRODUCTION) == 2


def test_a_missing_label_is_restored_and_an_unapproved_one_reported() -> None:
    client = FakeLangfuse()
    publish(client, {**_one(), **_one("lanyard/read/nic")})
    client.update_prompt(name="lanyard/read/nic", version=1, new_labels=[PRODUCTION])
    checks = {c.name: c for c in check_labels(client, {"lanyard/read/passport": 1})}
    assert checks["lanyard/read/passport"].result == "missing"
    assert client.label_of("lanyard/read/passport", PRODUCTION) == 1
    assert checks["lanyard/read/nic"].result == "unapproved"  # no release to go back to
    assert client.label_of("lanyard/read/nic", PRODUCTION) == 1


def test_an_unreachable_langfuse_is_an_error_check_not_a_crash() -> None:
    class Down(FakeLangfuse):
        down = False

        def get_prompt(self, name: str, **kwargs: Any) -> _Version:
            if self.down:
                raise ConnectionError("down")
            return super().get_prompt(name, **kwargs)

    client = Down()
    _released(client)
    client.down = True
    checks = check_labels(client, {"lanyard/read/passport": 1})
    assert [c.result for c in checks] == ["error"]


class _Watchdog(PromptWatchdog):
    def __init__(self, client: FakeLangfuse, approved: dict[str, int]) -> None:
        super().__init__(
            db=None,  # type: ignore[arg-type]
            client=client,
            tenants=["talentbridge"],
            settings=WatchdogSettings(),
        )
        self._approved = approved
        self.audited: list[Any] = []

    async def approved(self) -> dict[str, int]:
        return self._approved

    async def _audit(self, checks: list[Any]) -> None:
        self.audited.extend(checks)


async def test_a_watchdog_pass_reverts_and_audits_a_mismatch() -> None:
    client = FakeLangfuse()
    _released(client)
    client.update_prompt(name="lanyard/read/passport", version=2, new_labels=[PRODUCTION])
    watchdog = _Watchdog(client, {"lanyard/read/passport": 1})
    checks = await watchdog.check_once()
    assert [c.result for c in checks] == ["reverted"]
    assert [c.name for c in watchdog.audited] == ["lanyard/read/passport"]
    assert client.label_of("lanyard/read/passport", PRODUCTION) == 1
    assert [c.result for c in await watchdog.check_once()] == ["ok"]


# ------------------------------------------------------------------------------ bundle


def test_the_bundle_is_the_production_versions() -> None:
    client = FakeLangfuse()
    _released(client)
    prompts = bundle_prompts(_one(), client=client)
    assert prompts["lanyard/read/passport"].version == 1
    with pytest.raises(PromptError, match="no production version"):
        bundle_prompts(_one("lanyard/read/nic"), client=client)
    local = bundle_prompts(_one(), client=None)
    assert local["lanyard/read/passport"].version == 0
