"""Builders for the gate's rule tests: the Act 1 cases as `GateInputs`, one change at a time."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import date
from typing import Any

from agent_harness_kit import kit
from lanyard_agent_tools import LinkFacts, RefusedFile
from lanyard_contracts.case import CaseState, ItemState, ItemStatus, Reason, Route
from lanyard_contracts.documents import Evidence, Extraction
from lanyard_contracts.events import FailureReason
from lanyard_contracts.intake import LinkKind
from lanyard_contracts.proposal import ProposedRoute
from lanyard_workflow.gate import GateInputs

TODAY = date(2026, 11, 27)
LUMIO_START = date(2026, 12, 11)


def edited(name: str, **fields: Any) -> Extraction:
    """A fixture extraction with some fields replaced (each value is the field's JSON)."""
    data = json.loads((kit.FIXTURES / "Extraction" / f"{name}.json").read_text(encoding="utf-8"))
    for key, value in fields.items():
        if key in ("identities_detected", "security_flags", "document_id"):
            data[key] = value
        else:
            data["data"][key] = value
    return Extraction.model_validate(data)


def found(value: Any, quote: str, *, file_id: str, confidence: float = 0.95) -> dict[str, Any]:
    return {
        "value": value,
        "status": "found",
        "evidence": {"source": "file", "file_id": file_id, "page": 1, "quote": quote},
        "model_confidence": confidence,
        "confidence": confidence,
    }


def emergency_with_phone() -> Extraction:
    return edited(
        "emergency-contact-from-email",
        phone={
            "value": "+94 77 123 4567",
            "status": "found",
            "evidence": {
                "source": "email_body",
                "file_id": str(kit.KASUN_EMAIL),
                "quote": "+94 77 123 4567",
            },
            "model_confidence": 0.9,
            "confidence": 0.9,
        },
    )


def kasun_extractions() -> dict[str, Extraction]:
    found_ = [
        kit.extraction("kasun-nic"),
        kit.extraction("kasun-contract"),
        kit.extraction("kasun-bank-letter"),
        emergency_with_phone(),
    ]
    return {str(e.document_id): e for e in found_}


def evidence_for(extraction: Extraction) -> list[Evidence]:
    out = []
    for name in type(extraction.data).model_fields:
        value = getattr(extraction.data, name, None)
        ev = getattr(value, "evidence", None)
        if ev is not None:
            out.append(ev)
            break
    return out


def ready_proposal(extractions: dict[str, Extraction], requirements: Any) -> ProposedRoute:
    items = []
    for req in requirements:
        doc = next(
            (e for e in extractions.values() if e.data.document_type in req.accepted_types), None
        )
        items.append(
            ItemStatus(
                requirement_id=req.requirement_id,
                status=ItemState.SATISFIED if doc else ItemState.MISSING,
                evidence=evidence_for(doc) if doc else [],
            )
        )
    return ProposedRoute(
        route=Route.READY,
        items=items,
        reasons=[
            Reason(
                code="ALL_ITEMS_SATISFIED",
                text="Every required item is satisfied.",
                citations=["chunk:lk-1-1", kit.NIC_CHECK],
            )
        ],
    )


KNOWN = frozenset({"chunk:lk-1-1", kit.NIC_CHECK, kit.NAMES_CHECK, "chunk:uk-2-2"})
TOOLS = frozenset(
    {
        "list_attachments",
        "get_client_rules",
        "read_document",
        "validate_nic",
        "compare_names",
        "search_policy",
        "check_dates",
        "check_university",
        "check_passport_mrz",
    }
)


def lumio(**changes: Any) -> GateInputs:
    extractions = changes.pop("extractions", None) or kasun_extractions()
    requirements = kit.requirements("country-lk", "agency-standard")
    proposal = changes.pop("proposal", None) or ready_proposal(extractions, requirements)
    base = GateInputs(
        current_state=CaseState.CHECKING,
        proposal=proposal,
        today=TODAY,
        settings=kit.settings("lumio"),
        requirements=requirements,
        extractions=extractions,
        documents_on_case=1,
        known_citations=KNOWN,
        tools_called=TOOLS,
        country="LK",
        start_date=LUMIO_START,
        run_citation="agent_run:test",
    )
    return replace(base, **changes)


def with_route(inputs: GateInputs, route: Route) -> GateInputs:
    return replace(inputs, proposal=inputs.proposal.model_copy(update={"route": route}))


def refused(reason: FailureReason, name: str = "nic-scan.pdf") -> RefusedFile:
    return RefusedFile(uuid.uuid4(), name, reason, "attachment")


def drive_link() -> LinkFacts:
    return LinkFacts("drive.google.com", LinkKind.GOOGLE_DRIVE)


NORTHBANK_START = date(2026, 12, 2)


def priya_extractions(*, share_code: bool = False, brp: bool = True) -> dict[str, Extraction]:
    docs = [_passport_ok()]
    if brp:
        docs.append(kit.extraction("priya-brp"))
    if share_code:
        docs.append(kit.extraction("priya-share-code-result"))
    docs.append(kit.extraction("kasun-contract"))
    docs.append(kit.extraction("kasun-bank-letter"))
    docs.append(emergency_with_phone())
    docs.append(_consent())
    return {str(e.document_id): e for e in docs}


def _passport_ok() -> Extraction:
    file_id = "94adc0f1-4394-55a8-bd3d-f762f5e6a931"
    return edited(
        "priya-passport",
        mrz_line_2=found(
            "Z1234567<5IND9104172F2906027<<<<<<<<<<<<<<04", "Z1234567<5IND", file_id=file_id
        ),
    )


def _consent() -> Extraction:
    file_id = "fb7c91d3-1da9-59c8-a48a-38acd0ee134c"
    return edited(
        "northbank-consent-blurred",
        full_name=found("Priya Nair", "Priya Nair", file_id=file_id),
        signed=found(True, "Signed", file_id=file_id),
        signed_date=found("2026-11-20", "20/11/2026", file_id=file_id),
    )


def northbank(**changes: Any) -> GateInputs:
    extractions = changes.pop("extractions", None) or priya_extractions(share_code=True, brp=False)
    requirements = kit.requirements("country-gb", "agency-standard", "northbank")
    proposal = changes.pop("proposal", None) or ready_proposal(extractions, requirements)
    base = GateInputs(
        current_state=CaseState.CHECKING,
        proposal=proposal,
        today=TODAY,
        settings=kit.settings("northbank"),
        requirements=requirements,
        extractions=extractions,
        documents_on_case=4,
        known_citations=KNOWN,
        tools_called=TOOLS,
        country="GB",
        start_date=NORTHBANK_START,
        rtw_recorded=True,
        coordinator_verified=frozenset({"gb.right_to_work", "northbank.degree_verification"}),
        run_citation="agent_run:test",
    )
    return replace(base, **changes)


ORBIT_START = date(2026, 9, 1)


def orbit(**changes: Any) -> GateInputs:
    nic = kit.extraction("kasun-nic")
    docs = [
        nic,
        kit.extraction("orbit-police-clearance"),
        kit.extraction("kasun-contract"),
        kit.extraction("kasun-bank-letter"),
        emergency_with_phone(),
    ]
    extractions = changes.pop("extractions", None) or {str(e.document_id): e for e in docs}
    requirements = kit.requirements("country-lk", "agency-standard", "orbit")
    proposal = changes.pop("proposal", None) or ready_proposal(extractions, requirements)
    base = GateInputs(
        current_state=CaseState.CHECKING,
        proposal=proposal,
        today=date(2026, 8, 20),
        settings=kit.settings("orbit"),
        requirements=requirements,
        extractions=extractions,
        documents_on_case=1,
        known_citations=KNOWN,
        tools_called=TOOLS,
        country="LK",
        start_date=ORBIT_START,
        run_citation="agent_run:test",
    )
    return replace(base, **changes)
