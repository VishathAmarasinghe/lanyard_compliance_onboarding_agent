"""Masking and JSON logging (review addition R04-1): no database or broker needed."""

from __future__ import annotations

import io
import json
import logging

import pytest
from py_common.log import configure_logging, log_context
from py_common.masking import REDACTED, mask, mask_value


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("NIC 912345678V on file", "912345678V"),
        ("old nic 912345678x", "912345678x"),
        ("new NIC 199701234567", "199701234567"),
        ("passport Z1234567 scanned", "Z1234567"),
        ("account 004512345678 at BOC", "004512345678"),
        ("account 1234 5678 9012", "1234 5678 9012"),
        ("born 1991-04-17", "1991-04-17"),
        ("dob 17/04/1991", "17/04/1991"),
        ("DOB 17 APR 1991", "17 APR 1991"),
        ("mail kasun.perera@example.test now", "kasun.perera"),
        ("call +94 77 123 4567", "77 123 4567"),
        ("call 077 123 4567", "077 123 4567"),
    ],
)
def test_personal_data_is_masked(text: str, hidden: str) -> None:
    masked = mask(text)
    assert hidden not in masked
    assert masked != text


def test_ordinary_values_stay_readable() -> None:
    text = (
        "case TB-2026-0142 starts 2026-11-30 at 2026-11-27T09:14:03Z; "
        "message 0b6f0c1e-7d2a-4c8e-9a51-3f2d8e6b1c40 took 812 ms, attempt 3 of 10"
    )
    assert mask(text) == text


def test_emails_keep_their_domain() -> None:
    assert mask("from priya.nair@example.test") == "from ***@example.test"


def test_sensitive_keys_are_redacted_in_structures() -> None:
    value = {
        "case_id": "TB-2026-0142",
        "nic_number": "199701234567",
        "Password": "hunter2-hunter2",
        "nested": {"date_of_birth": "1991-04-17", "note": "passport Z1234567"},
        "items": ["kasun@example.test", 3],
    }
    assert mask_value(value) == {
        "case_id": "TB-2026-0142",
        "nic_number": REDACTED,
        "Password": REDACTED,
        "nested": {"date_of_birth": REDACTED, "note": "passport [PASSPORT]"},
        "items": ["***@example.test", 3],
    }


def _capture(service: str = "test-service") -> io.StringIO:
    stream = io.StringIO()
    configure_logging(service, level="DEBUG", stream=stream)
    return stream


def test_a_log_line_with_a_nic_and_an_email_writes_neither() -> None:
    stream = _capture()
    log = logging.getLogger("lanyard.test")
    log.info(
        "candidate %s sent NIC %s",
        "kasun.perera@example.test",
        "199701234567",
        extra={"from_address": "kasun.perera@example.test", "nic": "912345678V"},
    )
    output = stream.getvalue()
    for secret in ("kasun.perera", "199701234567", "912345678V"):
        assert secret not in output
    line = json.loads(output)
    assert line["level"] == "info"
    assert line["service"] == "test-service"
    assert line["logger"] == "lanyard.test"
    assert line["nic"] == REDACTED
    assert line["from_address"] == "***@example.test"


def test_log_context_fields_appear_on_every_line_and_nest() -> None:
    stream = _capture()
    log = logging.getLogger("lanyard.test")
    with log_context(message_id="m-1", tenant_id="talentbridge"):
        with log_context(case_id="TB-2026-0142"):
            log.info("inner")
        log.info("outer")
    log.info("outside")
    inner, outer, outside = (json.loads(line) for line in stream.getvalue().splitlines())
    assert inner["case_id"] == "TB-2026-0142" and inner["message_id"] == "m-1"
    assert "case_id" not in outer and outer["tenant_id"] == "talentbridge"
    assert "message_id" not in outside


def test_exceptions_are_logged_masked() -> None:
    stream = _capture()
    try:
        raise ValueError("bad NIC 199701234567")
    except ValueError:
        logging.getLogger("lanyard.test").exception("failed")
    line = json.loads(stream.getvalue())
    assert "199701234567" not in line["error"]
    assert "ValueError" in line["error"]
