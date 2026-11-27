"""Proposal, settings, rule set and API models (commit 3, review addition R01-3)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from lanyard_contracts.api import CaseListQuery, FieldProblem, LoginRequest, Problem
from lanyard_contracts.common import SENSITIVE_KEY, ActionType, EmailPurpose
from lanyard_contracts.events import Recipient
from lanyard_contracts.proposal import ProposedAction, ProposedRoute
from lanyard_contracts.settings import (
    ApprovalMode,
    ClientSettings,
    RuleSet,
    SettingsError,
    load_client_settings,
    load_rule_sets,
)
from pydantic import ValidationError


def _lumio(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "client_id": "lumio",
        "name": "Lumio",
        "country": "LK",
        "auto_approval_allowed": True,
        "automation_enabled": True,
        "default_confidence_threshold": 0.9,
        "signoff": {"required": False},
        "urgent_window_working_days": 3,
        "reminder_interval_working_days": 2,
        "chase_limit": 3,
        "review_time_limit_hours": 8,
        "escalation_working_days_before_start": 5,
        "retention": {"basis": "days_after_close", "days": 365},
        "tone": "friendly",
        "template_set": "lumio",
        "handoff_destinations": ["sheet", "slack"],
        "sheet": {"backend": "google_sheets", "spreadsheet": "sheet-id"},
        "slack_channel": "#lumio-onboarding",
        "approval_rules": [
            {"action": "send_email", "mode": "approval_required"},
            {"action": "notify_slack", "mode": "automatic"},
        ],
    }
    data.update(overrides)
    return data


def test_valid_settings_load() -> None:
    settings = load_client_settings(_lumio(), source="config/clients/lumio/settings.yaml")
    assert settings.client_id == "lumio"


def test_invalid_settings_name_the_file_the_field_and_the_rule() -> None:
    with pytest.raises(SettingsError) as caught:
        load_client_settings(
            _lumio(handoff_destinations=["sheet", "fax"], chase_limit=-1),
            source="config/clients/lumio/settings.yaml",
        )
    message = str(caught.value)
    assert message.startswith("config/clients/lumio/settings.yaml is invalid:")
    assert "handoff_destinations[1]: Input should be 'sheet', 'mcp_ticket'" in message
    assert "chase_limit: Input should be greater than or equal to 0" in message


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"slack_channel": None}, "the 'slack' hand-off needs slack_channel"),
        ({"sheet": None}, "the 'sheet' hand-off needs the sheet settings"),
        (
            {"signoff": {"required": True, "hr_contact": "hr@northbank.example.test"}},
            "cannot allow automatic approval",
        ),
        ({"signoff": {"required": True}}, "hr_contact must be set"),
        ({"handoff_destinations": ["slack", "slack"]}, "must not repeat"),
        (
            {"handoff_destinations": ["mcp_ticket"]},
            "needs at least one allowed MCP tool",
        ),
        ({"unknown_key": 1}, "unknown_key: Extra inputs are not permitted"),
    ],
)
def test_cross_field_rules_fail_with_a_readable_message(
    overrides: dict[str, Any], expected: str
) -> None:
    with pytest.raises(SettingsError, match=expected):
        load_client_settings(_lumio(**overrides), source="settings.yaml")


def test_approval_mode_prefers_the_purpose_specific_rule() -> None:
    settings = ClientSettings.model_validate(
        _lumio(
            approval_rules=[
                {"action": "send_email", "mode": "approval_required"},
                {"action": "send_email", "email_purpose": "reminder", "mode": "automatic"},
            ]
        )
    )
    assert settings.approval_mode(ActionType.SEND_EMAIL, EmailPurpose.REMINDER) is (
        ApprovalMode.AUTOMATIC
    )
    assert settings.approval_mode(ActionType.SEND_EMAIL, EmailPurpose.WELCOME) is (
        ApprovalMode.APPROVAL_REQUIRED
    )
    assert settings.approval_mode(ActionType.SAVE_RECORD) is ApprovalMode.AUTOMATIC
    no_rules = ClientSettings.model_validate(_lumio(approval_rules=[]))
    assert no_rules.approval_mode(ActionType.SEND_EMAIL) is ApprovalMode.APPROVAL_REQUIRED


def _rule_set(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "scope": "orbit",
        "layer": "client",
        "version": 1,
        "effective_date": "2026-01-01",
        "requirements": [
            {
                "requirement_id": "orbit.police_clearance",
                "title": "Police clearance under 6 months old",
                "document_type": "police_clearance",
                "conditions": {"max_age_days": 183},
                "required_checks": ["check_dates"],
            },
            {
                "requirement_id": "orbit.nda",
                "title": "Signed client NDA",
                "document_type": "signed_nda",
                "conditions": {"pending_allowed_until_day": 14},
            },
        ],
    }
    data.update(overrides)
    return data


def test_rule_sets_express_age_alternatives_and_pending_items() -> None:
    (rule_set,) = load_rule_sets([_rule_set()], source="rules.yaml")
    clearance, nda = rule_set.requirements
    assert clearance.conditions.max_age_days == 183
    assert nda.conditions.pending_allowed_until_day == 14


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"scope": "shared"}, "needs the client's ID as scope"),
        ({"layer": "agency"}, "must have scope 'shared'"),
        ({"scope": "shared", "layer": "country"}, "country is required"),
    ],
)
def test_rule_set_layers_are_consistent(overrides: dict[str, Any], expected: str) -> None:
    with pytest.raises(SettingsError, match=expected):
        load_rule_sets([_rule_set(**overrides)], source="rules.yaml")


def test_unknown_cannot_satisfy_a_requirement() -> None:
    data = _rule_set()
    data["requirements"][0]["conditions"]["accepted_types"] = ["passport", "unknown"]
    with pytest.raises(ValidationError, match="cannot include unknown"):
        RuleSet.model_validate(data)


def test_a_proposal_needs_reasons_and_unique_items() -> None:
    reason = {"code": "ALL_ITEMS_SATISFIED", "text": "Every item verified.", "citations": ["c1"]}
    item = {"requirement_id": "agency.photo_id", "status": "satisfied"}
    with pytest.raises(ValidationError):
        ProposedRoute.model_validate({"route": "ready", "items": [item], "reasons": []})
    with pytest.raises(ValidationError, match="appears once"):
        ProposedRoute.model_validate({"route": "ready", "items": [item, item], "reasons": [reason]})
    proposal = ProposedRoute.model_validate(
        {
            "route": "waiting_on_candidate",
            "items": [item],
            "reasons": [reason],
            "actions": [
                {
                    "type": "send_email",
                    "recipient": "candidate",
                    "email_purpose": "candidate_request",
                }
            ],
        }
    )
    assert proposal.actions[0].type is ActionType.SEND_EMAIL


def test_email_fields_are_only_for_email_actions() -> None:
    with pytest.raises(ValidationError, match="needs recipient"):
        ProposedAction(type=ActionType.SEND_EMAIL)
    with pytest.raises(ValidationError, match="only for send_email"):
        ProposedAction(type=ActionType.NOTIFY_SLACK, recipient=Recipient.CANDIDATE)
    assert ProposedAction(type=ActionType.SAVE_RECORD).recipient is None


def test_api_bodies() -> None:
    assert CaseListQuery().limit == 50
    with pytest.raises(ValidationError):
        CaseListQuery(limit=500)
    assert LoginRequest.model_json_schema()["properties"]["password"][SENSITIVE_KEY] is True
    error = FieldProblem(path="email", message="x")
    problem = Problem(title="Invalid body", status=400, errors=[error])
    assert problem.type == "about:blank"
    with pytest.raises(ValidationError):
        Problem(title="OK", status=200)
    assert uuid4()
