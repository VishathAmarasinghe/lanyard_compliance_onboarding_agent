"""Which code checks run on which fields of each document type (SPEC-11 commits 4 and 5).

Reading checks (MRZ, NIC, formats, date order, ambiguity) move confidence; rule checks (expiry)
are recorded on the field for the gate. Client limits such as a police clearance's maximum age
are not known here: SPEC-14's `check_dates` tool runs them with the client's rules.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from typing import Any

from lanyard_checks import (
    check_ambiguous,
    check_birth_date,
    check_date_order,
    check_mrz,
    check_nic,
    check_nic_format,
    check_not_expired,
    check_passport_number,
    check_phone,
    check_share_code,
    compare_with_visual,
    parse_mrz,
)
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import CheckOutcome, CheckResult, FieldStatus

from lanyard_read_document.convert import ConvertedField

T = DocumentType
FieldChecks = dict[str, list[CheckResult]]


def _found(fields: dict[str, ConvertedField], name: str) -> Any:
    item = fields.get(name)
    return item.value if item is not None and item.status is FieldStatus.FOUND else None


def _attach(checks: FieldChecks, result: CheckResult, *names: str) -> None:
    for name in names:
        checks[name].append(result)


def _passport(
    fields: dict[str, ConvertedField], doc: str, today: date, checks: FieldChecks
) -> None:
    line1, line2 = _found(fields, "mrz_line_1"), _found(fields, "mrz_line_2")
    issuing = _found(fields, "issuing_country")
    if line1 and line2:
        digits = check_mrz([line1, line2], subject=f"{doc}/mrz", today=today)
        _attach(
            checks,
            digits,
            "mrz_line_1",
            "mrz_line_2",
            "passport_number",
            "date_of_birth",
            "expiry_date",
            "surname",
            "given_names",
        )
        if digits.outcome is CheckOutcome.PASS:
            data = parse_mrz([line1, line2], today=today)
            issuing = issuing if issuing and len(issuing) <= 3 else data.issuing_country
            sex = _found(fields, "sex")
            visual = compare_with_visual(
                data,
                subject=f"{doc}/mrz",
                document_number=_found(fields, "passport_number"),
                surname=_found(fields, "surname"),
                given_names=_found(fields, "given_names"),
                date_of_birth=_found(fields, "date_of_birth"),
                expiry_date=_found(fields, "expiry_date"),
                sex=sex.value if sex is not None else None,
            )
            _attach(
                checks,
                visual,
                "passport_number",
                "surname",
                "given_names",
                "date_of_birth",
                "expiry_date",
                "sex",
            )
    if number := _found(fields, "passport_number"):
        country = issuing if isinstance(issuing, str) and len(issuing) in {2, 3} else None
        _attach(
            checks,
            check_passport_number(number, subject=f"{doc}/passport_number", country=country),
            "passport_number",
        )
    if expiry := _found(fields, "expiry_date"):
        _attach(
            checks, check_not_expired(expiry, on=today, subject=f"{doc}/expiry_date"), "expiry_date"
        )
        if issued := _found(fields, "issue_date"):
            _attach(
                checks,
                check_date_order(issued, expiry, subject=f"{doc}/issue_expiry"),
                "issue_date",
                "expiry_date",
            )


def _nic(fields: dict[str, ConvertedField], doc: str, checks: FieldChecks) -> None:
    number = _found(fields, "nic_number")
    if not number:
        return
    sex = _found(fields, "sex")
    result = check_nic(
        number,
        subject=f"{doc}/nic_number",
        date_of_birth=_found(fields, "date_of_birth"),
        sex=sex.value if sex is not None else None,
    ).result
    _attach(checks, result, "nic_number", "date_of_birth", "sex")


def _identity_number(number: str, subject: str) -> CheckResult:
    if re.fullmatch(r"\d{9}[VvXx]|\d{12}", re.sub(r"\s", "", number)):
        return check_nic_format(number, subject=subject)
    return check_passport_number(number, subject=subject)


def run_field_checks(
    document_type: DocumentType,
    fields: dict[str, ConvertedField],
    *,
    document_id: str,
    today: date,
) -> FieldChecks:
    """The code checks for one document, keyed by the field each one applies to."""
    checks: FieldChecks = defaultdict(list)
    doc = document_id
    if document_type is T.PASSPORT:
        _passport(fields, doc, today, checks)
    elif document_type is T.NIC:
        _nic(fields, doc, checks)
    elif document_type is T.BRP:
        if expiry := _found(fields, "expiry_date"):
            _attach(
                checks,
                check_not_expired(expiry, on=today, subject=f"{doc}/expiry_date"),
                "expiry_date",
            )
    elif document_type in {T.SHARE_CODE_RESULT, T.RIGHT_TO_WORK_EVIDENCE}:
        if code := _found(fields, "share_code"):
            _attach(checks, check_share_code(code, subject=f"{doc}/share_code"), "share_code")
    elif document_type is T.OFFER_CONTRACT:
        start, end = _found(fields, "start_date"), _found(fields, "end_date")
        if (signed := _found(fields, "signed_date")) and start:
            _attach(
                checks,
                check_date_order(
                    signed, start, subject=f"{doc}/signed_start", labels=("signed", "start")
                ),
                "signed_date",
                "start_date",
            )
        if start and end:
            _attach(
                checks,
                check_date_order(start, end, subject=f"{doc}/start_end", labels=("start", "end")),
                "start_date",
                "end_date",
            )
    elif document_type is T.POLICE_CLEARANCE:
        if number := _found(fields, "identity_number"):
            _attach(checks, _identity_number(number, f"{doc}/identity_number"), "identity_number")
    elif document_type is T.EMERGENCY_CONTACT and (phone := _found(fields, "phone")):
        _attach(checks, check_phone(phone, subject=f"{doc}/phone"), "phone")

    if (birth := _found(fields, "date_of_birth")) is not None:
        _attach(
            checks,
            check_birth_date(birth, on=today, subject=f"{doc}/date_of_birth"),
            "date_of_birth",
        )
    for name, item in fields.items():
        if item.parsed_date is not None and (
            ambiguous := check_ambiguous(item.parsed_date, subject=f"{doc}/{name}")
        ):
            _attach(checks, ambiguous, name)
    return checks
