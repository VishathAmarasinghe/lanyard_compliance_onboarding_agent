"""Prompt sources and the loader (SPEC-22 commits 1 and 3; R22-1, R22-2).

The sources are the real `prompts/` folder. The Langfuse side uses a fake client with the SDK's
`get_prompt` shape, so the label fetch, the cache bypass during an outage and the bundled
fallback (degraded) are checked without a server; the publish, promote and watchdog scripts are
checked against a real Langfuse in `scripts/prompts/tests/`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from lanyard_contracts.common import DocumentType
from py_common.llm.ledger import model_run
from py_common.prompts import (
    DEGRADED_REASON,
    LOCAL_VERSION,
    PromptError,
    PromptLoader,
    PromptSettings,
    load_examples,
    load_sources,
    parse_source,
    read_bundle,
    write_bundle,
)
from py_common.prompts.loader import from_source

ROOT = Path(__file__).resolve().parents[3]
PROMPTS = ROOT / "prompts"
NOT_READ_BY_A_MODEL = {DocumentType.JOINER_ROSTER, DocumentType.UNKNOWN}


# ------------------------------------------------------------------------------ sources


def test_every_prompt_in_architecture_section_14_has_a_source() -> None:
    names = set(load_sources(PROMPTS))
    expected = {
        "lanyard/agent/system",
        "lanyard/read/classify",
        "lanyard/read/reader",
        "lanyard/draft/candidate-request",
        "lanyard/rag/chunk-context",
        "lanyard/judge/reason-clarity",
        "lanyard/knowledge/test",  # the knowledge test agent (SPEC-31, ADR-0048)
        "lanyard/verifier/system",  # the second check before Ready (SPEC-34, ADR-0053)
        "lanyard/copilot/system",  # the case copilot (SPEC-35, ADR-0054)
        "lanyard/rules/draft",  # the rule drafting agent (SPEC-36, ADR-0055)
        "lanyard/mcp/review",  # the AI review of MCP tools (SPEC-32, ADR-0051)
    } | {f"lanyard/read/{t.value}" for t in DocumentType if t not in NOT_READ_BY_A_MODEL}
    assert names == expected
    assert {"lanyard/read/offer_contract", "lanyard/read/emergency_contact"} <= names


def test_the_agent_prompt_has_a_fallback_variant_in_the_same_version() -> None:
    agent = PromptLoader.local(PROMPTS).get("lanyard/agent/system")
    fallback = agent.variant("fallback")
    assert fallback.name == "lanyard/agent/system#fallback"
    assert fallback.version == agent.version == LOCAL_VERSION
    assert fallback.text != agent.text
    assert "propose_route" in fallback.text
    # A prompt without the variant serves its primary text to the fallback provider.
    reader = PromptLoader.local(PROMPTS).get("lanyard/read/passport")
    assert reader.variant("fallback") is reader


def test_examples_are_rendered_into_each_variant() -> None:
    agent = PromptLoader.local(PROMPTS).get("lanyard/agent/system")
    for text in (agent.text, agent.variant("fallback").text):
        assert "{{examples}}" not in text
        assert [int(n) for n in re.findall(r"^Example (\d)\. ", text, re.MULTILINE)] == [1, 2, 3, 4]
    assert "chunk:7f3e" in agent.text


def test_no_client_name_or_client_rule_appears_in_any_prompt() -> None:
    """R22-1 and RULES rule 8: rules come from retrieval, never from a prompt."""
    clients = re.compile(r"lumio|northbank|orbit|talentbridge", re.IGNORECASE)
    requirement_ids = set()
    for rules in (ROOT / "config").rglob("rules.yaml"):
        requirement_ids |= set(re.findall(r"requirement_id:\s*(\S+)", rules.read_text()))
    assert requirement_ids
    files = [p for p in PROMPTS.rglob("*") if p.is_file() and p.name != "bundle.json"]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not clients.search(text), path
        for requirement_id in requirement_ids:
            assert requirement_id not in text, (path, requirement_id)


def test_no_example_appears_in_the_evaluation_datasets() -> None:
    """R22-2: few-shot examples come from their own pool, never from the evaluation set."""
    examples = load_examples(PROMPTS)
    assert examples
    needles = {e.id for e in examples.values()} | {r for e in examples.values() for r in e.refs}
    datasets = ROOT / "eval" / "datasets"
    for path in (p for p in datasets.rglob("*") if p.is_file()):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for needle in needles:
            assert needle not in text, (path, needle)


def test_every_listed_example_exists_and_every_example_is_used() -> None:
    pool = load_examples(PROMPTS)
    used = {i for s in load_sources(PROMPTS).values() for i in s.examples}
    assert used == set(pool)


def test_the_source_hash_changes_with_the_text_only() -> None:
    data = yaml.safe_load((PROMPTS / "read" / "passport.yaml").read_text())
    first = parse_source(data)
    again = parse_source(yaml.safe_load((PROMPTS / "read" / "passport.yaml").read_text()))
    assert first.sha256 == again.sha256
    data["variants"]["primary"] += "One more line.\n"
    assert parse_source(data).sha256 != first.sha256
    config = first.published_config()
    assert config["source_sha256"] == first.sha256
    assert config["role"] == "reader" and config["variants"] == {}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"name": "x", "variants": {"primary": "a"}}, "lanyard/"),
        ({"name": "lanyard/x", "variants": {"fallback": "a"}}, "primary"),
        ({"name": "lanyard/x", "variants": {"primary": " "}}, "non-empty"),
        ({"name": "lanyard/x", "examples": ["e"], "variants": {"primary": "a"}}, "{{examples}}"),
        ({"name": "lanyard/x", "config": {"variants": {}}, "variants": {"primary": "a"}}, "config"),
    ],
)
def test_malformed_sources_are_rejected(data: dict[str, Any], message: str) -> None:
    with pytest.raises(PromptError, match=re.escape(message)):
        parse_source(data, path="x.yaml")


# ------------------------------------------------------------------------------ bundle


def test_the_bundle_round_trips(tmp_path: Path) -> None:
    sources = load_sources(PROMPTS)
    prompts = {n: from_source(s, version=4) for n, s in sources.items()}
    path = tmp_path / "bundle.json"
    write_bundle(path, prompts, built_from="test")
    back = read_bundle(path)
    assert set(back) == set(prompts)
    agent = back["lanyard/agent/system"]
    assert agent.version == 4 and agent.is_fallback
    assert agent.text == prompts["lanyard/agent/system"].text
    assert (
        agent.variant("fallback").text == prompts["lanyard/agent/system"].variant("fallback").text
    )


# ------------------------------------------------------------------------------ loader


@dataclass
class _Fetched:
    version: int
    prompt: str
    config: dict[str, Any]
    is_fallback: bool = False


@dataclass
class FakeLangfuse:
    """`get_prompt` as the SDK has it; `down` makes every fetch fail."""

    versions: dict[str, _Fetched] = field(default_factory=dict)
    down: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def get_prompt(self, name: str, **kwargs: Any) -> _Fetched:
        self.calls.append((name, kwargs))
        if self.down or name not in self.versions:
            raise ConnectionError("langfuse unreachable")
        return self.versions[name]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _loader(
    client: FakeLangfuse, clock: Clock, tmp_path: Path, *, bundle: bool = True
) -> PromptLoader:
    settings = PromptSettings(source="langfuse", prompts_dir=PROMPTS)
    if bundle:
        prompts = {n: from_source(s, version=3) for n, s in load_sources(PROMPTS).items()}
        write_bundle(tmp_path / "bundle.json", prompts, built_from="langfuse:production")
    settings = settings.model_copy(update={"bundle_path": tmp_path / "bundle.json"})
    return PromptLoader(settings, client=client, clock=clock)


def _published(name: str, version: int) -> _Fetched:
    source = load_sources(PROMPTS)[name]
    return _Fetched(version, source.text, source.published_config())


def test_langfuse_prompts_come_by_label_with_the_cache_settings(tmp_path: Path) -> None:
    client = FakeLangfuse({"lanyard/agent/system": _published("lanyard/agent/system", 12)})
    loader = _loader(client, Clock(), tmp_path)
    with model_run() as run:
        prompt = loader.get("lanyard/agent/system")
    assert (prompt.version, prompt.origin, prompt.ref) == (
        12,
        "langfuse",
        "lanyard/agent/system@12",
    )
    assert prompt.variant("fallback").version == 12
    assert "propose_route" in prompt.variant("fallback").text
    assert not run.degraded
    name, kwargs = client.calls[-1]
    assert name == "lanyard/agent/system"
    assert kwargs["label"] == "production" and kwargs["cache_ttl_seconds"] == 60
    assert kwargs["type"] == "text"


def test_unreachable_langfuse_uses_the_bundle_and_marks_the_run_degraded(tmp_path: Path) -> None:
    client, clock = FakeLangfuse(down=True), Clock()
    loader = _loader(client, clock, tmp_path)
    with model_run() as run:
        prompt = loader.get("lanyard/read/passport")
    assert prompt.is_fallback and prompt.version == 3
    assert run.degraded and run.degraded_reasons == [DEGRADED_REASON]


def test_an_outage_does_not_add_a_fetch_to_every_call(tmp_path: Path) -> None:
    client, clock = FakeLangfuse(down=True), Clock()
    loader = _loader(client, clock, tmp_path)
    loader.get("lanyard/read/passport")
    loader.get("lanyard/read/nic")
    assert len(client.calls) == 1  # the second went straight to the bundle
    clock.now += 31
    client.down = False
    client.versions["lanyard/read/nic"] = _published("lanyard/read/nic", 5)
    assert loader.get("lanyard/read/nic").version == 5


def test_a_prompt_fetched_before_still_asks_the_sdk_during_an_outage(tmp_path: Path) -> None:
    """The SDK keeps a stale copy and serves it without blocking, so it beats the bundle."""
    client, clock = FakeLangfuse({"lanyard/read/nic": _published("lanyard/read/nic", 5)}), Clock()
    loader = _loader(client, clock, tmp_path)
    assert loader.get("lanyard/read/nic").version == 5
    client.down = True
    loader.get("lanyard/read/passport")  # fails: the outage window starts
    before = len(client.calls)
    loader.get("lanyard/read/nic")
    assert len(client.calls) == before + 1


def test_without_a_bundle_the_fallback_is_the_git_sources(tmp_path: Path) -> None:
    loader = _loader(FakeLangfuse(down=True), Clock(), tmp_path, bundle=False)
    with model_run() as run:
        prompt = loader.get("lanyard/read/passport")
    assert prompt.is_fallback and prompt.version == LOCAL_VERSION
    assert run.degraded


def test_local_prompts_are_version_zero_and_never_degraded() -> None:
    loader = PromptLoader.local(PROMPTS)
    with model_run() as run:
        prompt = loader.get("lanyard/rag/chunk-context")
    assert prompt.version == LOCAL_VERSION and prompt.origin == "source"
    assert not run.degraded
    with pytest.raises(PromptError, match="no prompt source"):
        loader.get("lanyard/read/nothing")


def test_langfuse_source_needs_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    with pytest.raises(PromptError, match="LANGFUSE_PUBLIC_KEY"):
        PromptLoader(PromptSettings(source="langfuse", prompts_dir=PROMPTS))


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROMPTS_SOURCE", "langfuse")
    monkeypatch.setenv("PROMPTS_LABEL", "staging")
    monkeypatch.setenv("PROMPTS_CACHE_TTL_SECONDS", "30")
    settings = PromptSettings()
    assert (settings.source, settings.label, settings.cache_ttl_seconds) == (
        "langfuse",
        "staging",
        30,
    )
    assert settings.bundle == settings.prompts_dir / "bundle.json"
