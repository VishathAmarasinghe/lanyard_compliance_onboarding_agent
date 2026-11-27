"""Several identities in one file (R11-6, REVIEW C01), and cross-document checks for a case.

Two documents belong to different people when their names do not match (allowing order,
initials and middle names) or when they carry different numbers of the same kind (two NIC
numbers). Documents with no person's name, and the names of other people on a document (an
emergency contact, a client's signatory), do not count. SPEC-15 sends a file with more than one
identity to Needs review, listing them.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from dataclasses import dataclass, field

from lanyard_checks import (
    ConsistencyResult,
    SourcedValue,
    check_birth_dates,
    check_names_consistent,
    compare_names,
)
from lanyard_checks.nic import NicError, decode_nic
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import (
    CheckOutcome,
    ExtractedField,
    Extraction,
    FieldStatus,
)

# The fields that hold the candidate's own name, per document type.
NAME_FIELDS: dict[DocumentType, tuple[str, ...]] = {
    DocumentType.PASSPORT: ("given_names", "surname"),
    DocumentType.NIC: ("full_name",),
    DocumentType.BRP: ("full_name",),
    DocumentType.SHARE_CODE_RESULT: ("full_name",),
    DocumentType.RIGHT_TO_WORK_EVIDENCE: ("full_name",),
    DocumentType.DEGREE_CERTIFICATE: ("holder_name",),
    DocumentType.POLICE_CLEARANCE: ("full_name",),
    DocumentType.SIGNED_NDA: ("signatory_name",),
    DocumentType.BACKGROUND_CHECK_CONSENT: ("full_name",),
    DocumentType.BANK_DETAILS: ("account_holder",),
    DocumentType.OFFER_CONTRACT: ("candidate_name",),
}

# Identity numbers by kind; two different numbers of one kind are two people.
NUMBER_FIELDS: dict[str, str] = {
    "nic_number": "nic",
    "passport_number": "passport",
    "brp_number": "brp",
}


def _field(extraction: Extraction, name: str) -> ExtractedField[object] | None:
    value = getattr(extraction.data, name, None)
    return value if isinstance(value, ExtractedField) else None


def _found_text(extraction: Extraction, name: str) -> str | None:
    item = _field(extraction, name)
    if item is None or item.status is not FieldStatus.FOUND or item.value is None:
        return None
    return str(item.value)


def person_name(extraction: Extraction) -> str | None:
    """The candidate's name on a document, in the order printed (given names first)."""
    names = NAME_FIELDS.get(extraction.data.document_type, ())
    parts = [p for p in (_found_text(extraction, n) for n in names) if p]
    return " ".join(parts) if parts else None


def _numbers(extraction: Extraction) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, kind in NUMBER_FIELDS.items():
        if value := _found_text(extraction, name):
            found[kind] = value
    if value := _found_text(extraction, "identity_number"):
        try:
            found["nic"] = decode_nic(value).new_number
        except NicError:
            found["passport"] = value
    if "nic" in found:
        with contextlib.suppress(NicError):
            found["nic"] = decode_nic(found["nic"]).new_number
    return found


@dataclass
class Identity:
    """One person seen in a file, and the documents that carry their name or number."""

    name: str | None
    numbers: dict[str, str] = field(default_factory=dict)
    document_ids: list[str] = field(default_factory=list)
    document_types: list[str] = field(default_factory=list)

    def describe(self) -> str:
        kinds = ", ".join(self.document_types)
        return f"{self.name or 'unnamed'} ({kinds})"


def _same_person(identity: Identity, name: str | None, numbers: dict[str, str]) -> bool:
    for kind, number in numbers.items():
        if kind in identity.numbers and identity.numbers[kind] != number:
            return False
    if name and identity.name:
        return compare_names(identity.name, name).outcome is not CheckOutcome.FAIL
    # Nothing to tell them apart by name: the same number joins them, otherwise assume one.
    return True


def detect_identities(extractions: Sequence[Extraction]) -> list[Identity]:
    """The people whose documents are in one file; documents with no name or number join any."""
    identities: list[Identity] = []
    for extraction in extractions:
        name, numbers = person_name(extraction), _numbers(extraction)
        if name is None and not numbers:
            continue
        match = next((i for i in identities if _same_person(i, name, numbers)), None)
        if match is None:
            match = Identity(name=name)
            identities.append(match)
        if match.name is None or (name and len(name) > len(match.name)):
            match.name = name or match.name
        for kind, number in numbers.items():
            match.numbers.setdefault(kind, number)
        match.document_ids.append(str(extraction.document_id))
        match.document_types.append(extraction.data.document_type.value)
    return identities


# ---------------------------------------------------------------------------- cross-document


def _sourced(extraction: Extraction, name: str, value: str) -> SourcedValue:
    item = _field(extraction, name)
    return SourcedValue(
        document_type=extraction.data.document_type.value,
        field=name,
        value=value,
        evidence=item.evidence if item is not None else None,
        document_id=str(extraction.document_id),
    )


def birth_dates(extractions: Sequence[Extraction]) -> list[SourcedValue]:
    """Every date of birth on the documents, plus the one encoded in each NIC number."""
    values: list[SourcedValue] = []
    for extraction in extractions:
        if dob := _found_text(extraction, "date_of_birth"):
            values.append(_sourced(extraction, "date_of_birth", dob))
        for name in ("nic_number", "identity_number"):
            if (number := _found_text(extraction, name)) is None:
                continue
            try:
                encoded = decode_nic(number).birth_date.isoformat()
            except NicError:
                continue
            item = _field(extraction, name)
            values.append(
                SourcedValue(
                    document_type=f"{extraction.data.document_type.value} number",
                    field=name,
                    value=encoded,
                    evidence=item.evidence if item is not None else None,
                    document_id=str(extraction.document_id),
                )
            )
    return values


def names(extractions: Sequence[Extraction]) -> list[SourcedValue]:
    values: list[SourcedValue] = []
    for extraction in extractions:
        if (name := person_name(extraction)) is None:
            continue
        field_name = NAME_FIELDS[extraction.data.document_type][0]
        values.append(_sourced(extraction, field_name, name))
    return values


def cross_check(extractions: Sequence[Extraction], *, subject: str) -> list[ConsistencyResult]:
    """Birth dates and names across documents (PRD D15); SPEC-14 runs it across a whole case."""
    return [
        check_birth_dates(birth_dates(extractions), subject=f"{subject}/date_of_birth"),
        check_names_consistent(names(extractions), subject=f"{subject}/names"),
    ]
