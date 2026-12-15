"""The code-check tools (architecture section 9): `validate_nic`, `check_passport_mrz`,
`compare_names`, `check_dates` and `compare_fields` (R14-1).

They take document IDs, never values: the numbers and dates they compare come from the
readings this run made, so the model cannot feed a check the answer it wants, and identity
numbers never pass through the model. Every result has a stable `check_id` a reason cites.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID

from lanyard_checks import (
    MrzFormatError,
    SourcedValue,
    check_birth_date,
    check_birth_dates,
    check_date_order,
    check_issue_age,
    check_issue_date,
    check_mrz,
    check_names_consistent,
    check_nic,
    check_not_expired,
    check_pay,
    check_sites,
    check_start_dates,
    compare_with_visual,
    parse_mrz,
)
from lanyard_checks.results import inconclusive
from lanyard_contracts.api import ToolRisk
from lanyard_contracts.common import DocumentType
from lanyard_contracts.documents import CheckResult, Extraction, Pay
from lanyard_contracts.settings import ApprovalMode
from lanyard_read_document.identities import birth_dates, names
from lanyard_tool_registry import ToolContext, ToolError
from pydantic import BaseModel, Field

from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.services import parse_uuid, recorder_of, services_of
from lanyard_agent_tools.summaries import CheckSummary, field_of, found_value, summarise_check

T = DocumentType


def extraction_for(ctx: ToolContext, raw_id: str) -> tuple[UUID, Extraction]:
    """The extraction a check runs on: a reader document ID, or a file's ID when the file
    held exactly one document. The document must have been read in this run."""
    recorder = recorder_of(ctx)
    key = parse_uuid(raw_id)
    if key in recorder.extractions:
        return key, recorder.extractions[key]
    document = services_of(ctx).facts.document(key)
    if document is None or document.file_id not in recorder.readings:
        raise ToolError("read the document with read_document before checking it")
    documents = recorder.documents_of_file(document.file_id)
    if len(documents) != 1:
        ids = ", ".join(str(d.document_id) for d in documents) or "none"
        raise ToolError(f"that file holds several documents; use one of: {ids}")
    extraction = documents[0]
    return extraction.document_id, extraction


def _record(ctx: ToolContext, checks: list[CheckResult]) -> list[CheckSummary]:
    recorder_of(ctx).add_checks(checks)
    return [summarise_check(c) for c in checks]


class DocumentInput(BaseModel):
    document_id: str = Field(
        description="A document_id from a read_document result.",
        examples=["4c7e0a1d-1f2b-5c3d-8e9f-0a1b2c3d4e5f"],
    )


class ChecksOutput(BaseModel):
    checks: list[CheckSummary]
    note: str | None = None


def _expect(extraction: Extraction, *types: DocumentType) -> None:
    if extraction.data.document_type not in types:
        wanted = " or ".join(t.value for t in types)
        raise ToolError(f"this check needs a {wanted}, not a {extraction.data.document_type}")


@REGISTRY.register(
    name="validate_nic",
    risk=ToolRisk.CODE_CHECK,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.0.0",
    always_on=False,
)
async def validate_nic(args: DocumentInput, ctx: ToolContext) -> ChecksOutput:
    """Check a Sri Lankan NIC: the number's format (old 9 digits and V or X, or new 12
    digits) and that the birth date and sex it encodes match the card. Use it on every NIC.
    A fail means the card cannot satisfy an identity requirement without a person.
    """
    document_id, extraction = extraction_for(ctx, args.document_id)
    _expect(extraction, T.NIC)
    number = found_value(extraction, "nic_number")
    subject = f"{document_id}/nic_number"
    if not isinstance(number, str):
        result = inconclusive("nic_birth_date", subject, "No NIC number was read.")
    else:
        dob = found_value(extraction, "date_of_birth")
        sex = found_value(extraction, "sex")
        result = check_nic(
            number,
            subject=subject,
            date_of_birth=dob if isinstance(dob, date) else None,
            sex=str(getattr(sex, "value", sex)) if sex is not None else None,
        ).result
    return ChecksOutput(checks=_record(ctx, [result]))


@REGISTRY.register(
    name="check_passport_mrz",
    risk=ToolRisk.CODE_CHECK,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.0.0",
    always_on=False,
)
async def check_passport_mrz(args: DocumentInput, ctx: ToolContext) -> ChecksOutput:
    """Check a passport's machine-readable zone: every check digit, and that the printed
    page agrees with the zone (number, names, date of birth, expiry, sex). Use it on every
    passport. A failed digit or a disagreement means a person must look at the document.
    """
    document_id, extraction = extraction_for(ctx, args.document_id)
    _expect(extraction, T.PASSPORT)
    subject = f"{document_id}/mrz"
    lines = [found_value(extraction, "mrz_line_1"), found_value(extraction, "mrz_line_2")]
    if not all(isinstance(line, str) for line in lines):
        checks = [inconclusive("mrz_check_digits", subject, "The MRZ was not read in full.")]
        return ChecksOutput(checks=_record(ctx, checks))
    text_lines = [str(line) for line in lines]
    checks = [check_mrz(text_lines, subject=subject, today=ctx.today)]
    try:
        data = parse_mrz(text_lines, today=ctx.today)
    except MrzFormatError:
        return ChecksOutput(checks=_record(ctx, checks))
    dob, expiry = found_value(extraction, "date_of_birth"), found_value(extraction, "expiry_date")
    sex = found_value(extraction, "sex")
    checks.append(
        compare_with_visual(
            data,
            subject=f"{document_id}/mrz_visual",
            document_number=_str(found_value(extraction, "passport_number")),
            surname=_str(found_value(extraction, "surname")),
            given_names=_str(found_value(extraction, "given_names")),
            date_of_birth=dob if isinstance(dob, date) else None,
            expiry_date=expiry if isinstance(expiry, date) else None,
            sex=str(getattr(sex, "value", sex)) if sex is not None else None,
        )
    )
    return ChecksOutput(checks=_record(ctx, checks))


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


class NamesInput(BaseModel):
    document_ids: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Documents to compare; leave empty to compare every document read so far.",
    )


@REGISTRY.register(
    name="compare_names",
    risk=ToolRisk.CODE_CHECK,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.0.0",
    always_on=False,
)
async def compare_names(args: NamesInput, ctx: ToolContext) -> ChecksOutput:
    """Compare the candidate's name across documents and against the placement record,
    allowing for name order, initials (common in Sri Lankan names), middle names and small
    spelling differences. Use it once every document is read. A fail means the documents may
    belong to different people; an inconclusive result needs a person.
    """
    recorder = recorder_of(ctx)
    facts = services_of(ctx).facts
    if args.document_ids:
        extractions = [extraction_for(ctx, d)[1] for d in args.document_ids]
    else:
        extractions = list(recorder.extractions.values())
    values = names(extractions)
    if facts.candidate is not None:
        values.append(SourcedValue("placement", "candidate_name", facts.candidate.full_name))
    result = check_names_consistent(values, subject=f"{facts.case_id}/names").result
    return ChecksOutput(checks=_record(ctx, [result]))


class DatesInput(BaseModel):
    document_id: str = Field(description="A document_id from a read_document result.")
    requirement_id: str | None = Field(
        default=None,
        description="The requirement whose age limit applies, for example orbit.police_clearance.",
    )


_EXPIRY = {
    T.PASSPORT: "expiry_date",
    T.BRP: "expiry_date",
    T.SHARE_CODE_RESULT: "permission_expiry_date",
}
_ISSUE = {T.PASSPORT: "issue_date", T.NIC: "issue_date", T.POLICE_CLEARANCE: "issue_date"}


@REGISTRY.register(
    name="check_dates",
    risk=ToolRisk.CODE_CHECK,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.1.0",
    always_on=False,
)
async def check_dates(args: DatesInput, ctx: ToolContext) -> ChecksOutput:
    """Check a document's dates against the placement: not expired today and still valid on
    the start date, issued recently enough for the requirement's age limit (for example a
    police clearance issued within 6 months before the start), issued before it expires, and
    a plausible date of birth. Use it on identity documents, right-to-work evidence and police
    clearances. A failed age or expiry is a clear rule failure: ask the candidate for a new one.
    """
    facts = services_of(ctx).facts
    document_id, extraction = extraction_for(ctx, args.document_id)
    kind = extraction.data.document_type
    start = ctx.start_date
    checks: list[CheckResult] = []

    expiry_name = _EXPIRY.get(kind)
    expiry = found_value(extraction, expiry_name) if expiry_name else None
    if isinstance(expiry, date):
        checks.append(
            check_not_expired(
                expiry, on=ctx.today, subject=f"{document_id}/{expiry_name}", valid_until=start
            )
        )
    elif expiry_name and field_of(extraction, expiry_name) is not None:
        checks.append(
            inconclusive("document_not_expired", f"{document_id}/{expiry_name}", "No expiry read.")
        )

    issue_name = _ISSUE.get(kind)
    issued = found_value(extraction, issue_name) if issue_name else None
    requirement = facts.requirement(args.requirement_id) if args.requirement_id else None
    if args.requirement_id and requirement is None:
        raise ToolError("requirement_id is not in this case's rule set")
    if requirement is None:
        requirement = next(
            (
                r
                for r in facts.requirements
                if kind in r.accepted_types and r.requirement.conditions.max_age_days
            ),
            None,
        )
    max_age = requirement.requirement.conditions.max_age_days if requirement else None
    if isinstance(issued, date):
        subject = f"{document_id}/{issue_name}"
        if max_age:
            checks.append(
                check_issue_age(
                    issued, on=start or ctx.today, max_age_days=max_age, subject=subject
                )
            )
        else:
            checks.append(check_issue_date(issued, today=ctx.today, start=start, subject=subject))
        if isinstance(expiry, date):
            checks.append(
                check_date_order(issued, expiry, subject=f"{document_id}/{issue_name}_order")
            )
    elif max_age and issue_name:
        checks.append(
            inconclusive("issue_age", f"{document_id}/{issue_name}", "No issue date was read.")
        )

    dob = found_value(extraction, "date_of_birth")
    if isinstance(dob, date):
        checks.append(check_birth_date(dob, on=ctx.today, subject=f"{document_id}/date_of_birth"))

    signed = found_value(extraction, "signed_date")
    if isinstance(signed, date) and start is not None and kind is T.OFFER_CONTRACT:
        checks.append(
            check_date_order(
                signed,
                start,
                subject=f"{document_id}/signed_before_start",
                labels=("signed", "start"),
            )
        )
    if checks:
        return ChecksOutput(checks=_record(ctx, checks))
    date_fields = [
        name
        for name in (expiry_name, issue_name, "date_of_birth", "signed_date")
        if name and field_of(extraction, name) is not None
    ]
    if date_fields:
        # The document has date fields, but none was read: say so, as a result a reason can cite.
        unread = inconclusive(
            "dates_read",
            f"{document_id}/dates",
            f"No date could be read from this {kind.value} ({', '.join(date_fields)}).",
        )
        return ChecksOutput(checks=_record(ctx, [unread]))
    return ChecksOutput(
        checks=[],
        note=f"A {kind.value} carries no dates this check covers; nothing to check here.",
    )


class FieldsInput(BaseModel):
    field: Literal["date_of_birth", "start_date", "location", "pay"] = Field(
        description="date_of_birth across every document (and each NIC's encoded date); or "
        "start_date, location (the site) or pay on the offer or contract against the placement "
        "record."
    )


def pay_text(pay: Pay) -> str:
    """A pay figure as one comparable string: `690000 LKR per month` (amount normalised)."""
    amount = Decimal(str(pay.amount)).normalize()
    return f"{amount:f} {pay.currency} per {pay.period.value}"


def _contract_values(extractions: list[Extraction], name: str) -> list[SourcedValue]:
    out = []
    for e in extractions:
        value = found_value(e, name)
        if value is None:
            continue
        out.append(
            SourcedValue(
                document_type=e.data.document_type.value,
                field=name,
                value=pay_text(value) if isinstance(value, Pay) else str(value),
                evidence=getattr(field_of(e, name), "evidence", None),
                document_id=str(e.document_id),
            )
        )
    return out


@REGISTRY.register(
    name="compare_fields",
    risk=ToolRisk.CODE_CHECK,
    approval=ApprovalMode.AUTOMATIC,
    timeout_s=5,
    version="1.1.0",
)
async def compare_fields(args: FieldsInput, ctx: ToolContext) -> ChecksOutput:
    """Check that one fact agrees everywhere it appears: the date of birth across every
    document read (including the date a NIC number encodes), or the start date, site
    (location) or pay on the offer or contract against the placement record. A conflict lists
    every value and its source, and means a person must decide. When the placement record has
    no site or pay, the result says so: that is RECORD_INCOMPLETE, not a doubt about the
    documents. Use it once every document is read.
    """
    recorder = recorder_of(ctx)
    facts = services_of(ctx).facts
    extractions = list(recorder.extractions.values())
    if args.field == "date_of_birth":
        result = check_birth_dates(
            birth_dates(extractions), subject=f"{facts.case_id}/date_of_birth"
        ).result
    elif args.field == "start_date":
        values = [
            SourcedValue(
                document_type=e.data.document_type.value,
                field="start_date",
                value=str(found_value(e, "start_date")),
                evidence=getattr(field_of(e, "start_date"), "evidence", None),
                document_id=str(e.document_id),
            )
            for e in extractions
            if isinstance(found_value(e, "start_date"), date)
        ]
        if facts.placement is not None:
            values.append(
                SourcedValue("placement", "start_date", facts.placement.start_date.isoformat())
            )
        result = check_start_dates(values, subject=f"{facts.case_id}/start_date").result
    elif args.field == "location":
        record = facts.placement.location if facts.placement is not None else None
        result = check_sites(
            _contract_values(extractions, "location"), record, subject=f"{facts.case_id}/location"
        ).result
    else:
        pay = facts.placement.pay if facts.placement is not None else None
        result = check_pay(
            _contract_values(extractions, "pay"),
            pay_text(pay) if pay is not None else None,
            subject=f"{facts.case_id}/pay",
        ).result
    return ChecksOutput(checks=_record(ctx, [result]))
