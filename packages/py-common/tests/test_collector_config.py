"""The collector's redaction patterns (SPEC-21 R21-3): the second masking layer.

`deploy/otel/collector.yaml` masks personal data in RE2. These tests load the real file and run
its patterns with Python's `re` (the patterns use no syntax where the two differ) over synthetic
samples, so a change to the collector that stops masking a NIC, passport, phone, email, account
number or date of birth fails here. IDs the system made (UUIDs, idempotency keys) must survive.

All samples are synthetic (the SPECIMEN watermark of rule 13); none belongs to a real person.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from py_common.masking import mask

ROOT = Path(__file__).resolve().parents[3]
COLLECTOR = ROOT / "deploy" / "otel" / "collector.yaml"
MASK = "[MASKED]"

# Synthetic personal data, one per kind the masking helper covers.
PERSONAL = {
    "nic_old": "Applicant NIC 911234567V on file",
    "nic_new": "NIC 199112345678 confirmed",
    "passport": "passport N1234567 expires soon",
    "passport_two_letters": "travel document AB12345678.",
    "phone_international": "call +94 77 123 4567 after five",
    "phone_local": "mobile 077 123 4567",
    "email": "reply to kasun.perera@example.test please",
    "account": "salary to account 0012 3456 7890 at the bank",
    "account_plain": "account 123456789012 opened",
    "dob_iso": "born 1991-04-17 in Kandy",
    "dob_dmy": "DOB 17/04/1991",
    "dob_words": "date of birth 17 APR 1991",
}

# Values that must come through unchanged.
SURVIVES = {
    "uuid": "case 550e8400-e29b-41d4-a716-446655440000 checked",
    "idempotency": "case.run:550e8400-e29b-41d4-a716-446655440000",
    "start_date": "starts 2026-12-01",
    "count": "read 12 documents in 4 steps",
    "snapshot": "gpt-5.4-mini-2026-03-17",
    "route": "/cases/:case_id/review",
}


def _load() -> dict[str, Any]:
    data = yaml.safe_load(COLLECTOR.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _redaction() -> dict[str, Any]:
    redaction = _load()["processors"]["redaction"]
    assert isinstance(redaction, dict)
    return redaction


def _apply(patterns: list[re.Pattern[str]], value: str) -> str:
    for pattern in patterns:
        value = pattern.sub(MASK, value)
    return value


def _blocked_values() -> list[re.Pattern[str]]:
    return [re.compile(p) for p in _redaction()["blocked_values"]]


def _ottl_patterns(statements: list[str]) -> list[re.Pattern[str]]:
    """The regex argument of each replace_pattern / replace_all_patterns statement."""
    out = []
    for statement in statements:
        match = re.search(r',\s*"((?:[^"\\]|\\.)*)"\s*,\s*"\[MASKED\]"\)$', statement)
        assert match, statement
        # OTTL string literals escape backslashes and quotes like JSON strings.
        out.append(re.compile(match.group(1).encode().decode("unicode_escape")))
    return out


@pytest.mark.parametrize("name", sorted(PERSONAL))
def test_blocked_values_mask_each_kind(name: str) -> None:
    sample = PERSONAL[name]
    masked = _apply(_blocked_values(), sample)
    assert MASK in masked, (name, masked)
    # The first layer masks the same sample (R21-3: the collector covers what mask() covers).
    assert mask(sample) != sample, name


@pytest.mark.parametrize("name", sorted(PERSONAL))
def test_no_digits_of_the_personal_value_remain(name: str) -> None:
    masked = _apply(_blocked_values(), PERSONAL[name])
    assert "@" not in masked
    assert not re.search(r"\d{4,}", masked), masked
    assert not re.search(r"\d{3}[ -]\d{3}", masked), masked


@pytest.mark.parametrize("name", sorted(SURVIVES))
def test_system_values_survive(name: str) -> None:
    sample = SURVIVES[name]
    assert _apply(_blocked_values(), sample) == sample


def test_passport_and_phone_in_one_attribute() -> None:
    sample = "SPECIMEN \u2013 SYNTHETIC passport Z7654321, phone +94 71 765 4321"
    masked = _apply(_blocked_values(), sample)
    assert "Z7654321" not in masked
    assert "765 4321" not in masked
    assert masked.startswith("SPECIMEN \u2013 SYNTHETIC passport")


def test_id_keys_are_ignored_and_personal_keys_blocked() -> None:
    redaction = _redaction()
    ignored = [re.compile(p) for p in redaction["ignored_key_patterns"]]
    blocked = [re.compile(p) for p in redaction["blocked_key_patterns"]]

    for key in ("trace_id", "span_id", "lanyard.case.id", "case_id", "idempotency_key"):
        assert any(p.search(key) for p in ignored), key
    for key in ("lanyard.nic", "nic_number", "passport_number", "email", "user.password", "dob"):
        assert not any(p.search(key) for p in ignored), key
        assert any(p.search(key) for p in blocked), key
    for key in ("gen_ai.request.model", "lanyard.route", "messaging.destination.name"):
        assert not any(p.search(key) for p in blocked), key


def test_transform_patterns_mask_log_bodies_and_events() -> None:
    transform = _load()["processors"]["transform/mask"]
    for group in ("log_statements", "trace_statements"):
        patterns = _ottl_patterns(transform[group])
        for name in ("nic_old", "nic_new", "passport", "email"):
            assert MASK in _apply(patterns, PERSONAL[name]), (group, name)
        for name in ("uuid", "idempotency"):
            assert _apply(patterns, SURVIVES[name]) == SURVIVES[name], (group, name)


def test_every_pipeline_redacts_before_export() -> None:
    pipelines = _load()["service"]["pipelines"]
    assert set(pipelines) >= {"traces/tempo", "traces/langfuse", "metrics", "logs"}
    for name, pipeline in pipelines.items():
        processors = pipeline["processors"]
        assert "redaction" in processors, name
        batch = next(p for p in processors if p == "batch" or p.startswith("batch/"))
        assert processors.index("redaction") < processors.index(batch), name
        if name != "metrics":
            assert "transform/mask" in processors, name


def test_langfuse_gets_http_only() -> None:
    exporters = _load()["exporters"]
    langfuse = exporters["otlphttp/langfuse"]
    assert "grpc" not in str(langfuse).lower()
    assert langfuse["auth"]["authenticator"] == "basicauth/langfuse"


def test_langfuse_gets_our_genai_spans_and_not_the_callback_handlers() -> None:
    """Decisions log 2026-11-28: the handler's observations repeat our model and tool spans
    (without the prompt link or the ledger's cost), so they go to Tempo only."""
    config = _load()
    drop = config["processors"]["filter/langfuse"]["trace_conditions"]
    assert 'scope.name == "langfuse-sdk"' in drop
    untyped = [c for c in drop if "gen_ai.operation.name" in c]
    assert untyped and all("langfuse-sdk" not in c for c in untyped)
    pipelines = config["service"]["pipelines"]
    assert "filter/langfuse" in pipelines["traces/langfuse"]["processors"]
    assert "filter/langfuse" not in pipelines["traces/tempo"]["processors"]
