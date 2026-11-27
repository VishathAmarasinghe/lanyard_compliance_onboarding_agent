"""Mask personal data at the source (review addition R04-1, RULES rule 12).

`mask()` hides identity numbers, passport numbers, bank account numbers, dates of birth, email
addresses and phone numbers in free text. `mask_value()` also replaces whole values whose key
names them as personal or secret (for example `nic_number` or `password`). The logging module
applies both to every line; use them too for Slack messages and span attributes.

The collector redaction in SPEC-21 is the second layer, not the first.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

# Birth years only (1900 to 2012), so start dates and timestamps stay readable in logs.
_BIRTH_YEAR = r"(?:19\d{2}|200\d|201[0-2])"
_MONTHS = r"(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)[A-Z]*"

# Order matters: the most specific patterns run first.
_PATTERNS: tuple[tuple[re.Pattern[str], str | None], ...] = (
    # Email: keep the domain, which helps debugging and is not personal.
    (re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"), None),
    # International phone numbers (+94 77 123 4567, +44 7700 900101).
    (re.compile(r"(?<![\w+])\+\d{1,3}(?:[\s-]?\d){7,14}(?!\w)"), "[PHONE]"),
    # Sri Lankan NIC, old format: 9 digits and V or X.
    (re.compile(r"(?<![\w])\d{9}[VvXx](?![\w])"), "[NIC]"),
    # Dates of birth: 1991-04-17, 17/04/1991, 17.04.1991, 17 APR 1991.
    (re.compile(rf"(?<!\d){_BIRTH_YEAR}[-/.]\d{{1,2}}[-/.]\d{{1,2}}(?!\d)"), "[DOB]"),
    (re.compile(rf"(?<!\d)\d{{1,2}}[-/.]\d{{1,2}}[-/.]{_BIRTH_YEAR}(?!\d)"), "[DOB]"),
    (re.compile(rf"(?<!\d)\d{{1,2}}\s+{_MONTHS}\s+{_BIRTH_YEAR}(?!\d)", re.IGNORECASE), "[DOB]"),
    # Passport numbers: one or two capitals and 6 to 8 digits (Z1234567, N12345678).
    (re.compile(r"(?<![\w-])[A-Z]{1,2}\d{6,8}(?![\w-])"), "[PASSPORT]"),
    # Long digit runs: new NIC numbers (12 digits) and bank account numbers (8 to 18 digits),
    # also when grouped with spaces or dashes (1234 5678 9012).
    (re.compile(r"(?<![\w-])\d{8,18}(?![\w-])"), "[NUMBER]"),
    (re.compile(r"(?<![\w-])\d{3,6}(?:[ -]\d{3,6}){1,4}(?![\w-])"), None),
    # Local phone numbers (077 123 4567, 0771234567).
    (re.compile(r"(?<!\w)0\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\w)"), "[PHONE]"),
)

# Keys whose whole value is hidden, matched in lower case after removing - and _.
_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwordhash",
        "secret",
        "secretkey",
        "token",
        "accesstoken",
        "refreshtoken",
        "authorization",
        "cookie",
        "apikey",
        "csrftoken",
        "nic",
        "nicnumber",
        "passport",
        "passportnumber",
        "identitynumber",
        "accountnumber",
        "dateofbirth",
        "dob",
        "phone",
        "email",
        "pay",
        "salary",
        "mrzline1",
        "mrzline2",
    }
)


def _replace(pattern: re.Pattern[str], replacement: str | None, text: str) -> str:
    if replacement is not None:
        return pattern.sub(replacement, text)
    if pattern.groups:  # email: keep the domain
        return pattern.sub(lambda m: f"***@{m.group(1)}", text)
    # Grouped digits: mask only when the digits add up to a long identifier.
    return pattern.sub(
        lambda m: "[NUMBER]" if sum(c.isdigit() for c in m.group(0)) >= 8 else m.group(0), text
    )


def mask(text: str) -> str:
    """Return `text` with personal data replaced by placeholders such as [NIC] or [DOB]."""
    for pattern, replacement in _PATTERNS:
        text = _replace(pattern, replacement, text)
    return text


def is_sensitive_key(key: str) -> bool:
    """True when a field name says its value is personal data or a secret."""
    return key.lower().replace("_", "").replace("-", "") in _SENSITIVE_KEYS


def mask_value(value: Any) -> Any:
    """Mask a structured value: sensitive keys are redacted, every string is masked."""
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, Mapping):
        return {
            key: REDACTED if is_sensitive_key(str(key)) else mask_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [mask_value(item) for item in value]
    return value
