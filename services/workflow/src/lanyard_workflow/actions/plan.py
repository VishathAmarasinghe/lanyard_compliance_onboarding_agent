"""Which outbound actions a gate decision leads to (architecture section 8, R15-1 to R15-3).

Code, not the model, picks the actions; the agent's proposed actions only lend their drafts.

- Every decision saves the case record (`save_record`, automatic, never frozen).
- A security issue freezes everything else (R15-1).
- Each Waiting row's request is drafted for the candidate (the agent's draft when it wrote one,
  otherwise one from the client's template), and an infected file gets a neutral resend
  request; both wait for approval (section 15). An infected file also alerts the coordinators'
  Slack channel.
- Ready runs the client's configured hand-off destinations (R15-2: Lumio's sheet row and Slack,
  Orbit's ticket, Northbank's email to HR) and drafts the welcome email (R15-3).
- Each action's approval rule comes from the client's settings.

Idempotency keys are `<case>:<action>:<what>:v<case version>`: a node that runs twice plans the
same keys, and the outbox and approvals tables keep one row per key.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from lanyard_agent_tools.drafting import DEFAULT_TEMPLATES, NEUTRAL_RESEND, render
from lanyard_agent_tools.facts import EmailTemplate
from lanyard_contracts.case import Route
from lanyard_contracts.common import ActionType, EmailPurpose
from lanyard_contracts.events import (
    ActionParams,
    AppendSheetRowAction,
    NotifySlackAction,
    Recipient,
    SaveRecordAction,
    SendEmailAction,
    UpdateClientSystemAction,
)
from lanyard_contracts.settings import ApprovalMode, ClientSettings, HandoffDestination, Tone

from lanyard_workflow.gate.rules import ACCEPTED_FORMATS, GateDecision, RequestItem

ACTION_NAMESPACE = uuid.UUID("e4f5a6b7-c8d9-4e0f-a1b2-c3d4e5f60718")


@dataclass(frozen=True)
class StoredDraft:
    """A draft the agent wrote in this pass (`email_drafted` event)."""

    draft_id: str
    purpose: EmailPurpose
    recipient: str
    to: tuple[str, ...]
    subject: str
    body: str


@dataclass(frozen=True)
class PlanFacts:
    tenant_id: str
    case_id: str
    client_id: str | None
    client_name: str | None
    settings: ClientSettings | None
    placement_id: uuid.UUID | None
    role: str | None
    start_date: date | None
    candidate_name: str | None
    candidate_email: str | None
    hr_contact: str | None
    templates: dict[EmailPurpose, EmailTemplate] = field(default_factory=dict)
    coordinator_name: str = "The TalentBridge compliance team"
    last_message_id: str | None = None
    references: tuple[str, ...] = ()
    provider_thread_id: str | None = None
    mcp_connection_id: uuid.UUID | None = None
    coordinator_channel: str = "#lanyard-coordinators"


@dataclass(frozen=True)
class PlannedAction:
    key: str
    action_id: uuid.UUID
    params: ActionParams
    mode: ApprovalMode
    summary: str
    email_purpose: EmailPurpose | None = None
    recipient: Recipient | None = None
    templated: bool = False
    draft_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    @property
    def action_type(self) -> ActionType:
        return self.params.type


def action_key(case_id: str, action: ActionType, what: str, version: int) -> str:
    return f"{case_id}:{action.value}:{what}:v{version}"[:255]


def action_id_for(key: str) -> uuid.UUID:
    return uuid.uuid5(ACTION_NAMESPACE, key)


def _mode(
    settings: ClientSettings | None, action: ActionType, purpose: EmailPurpose | None
) -> ApprovalMode:
    if settings is not None:
        return settings.approval_mode(action, purpose)
    return (
        ApprovalMode.APPROVAL_REQUIRED
        if action is ActionType.SEND_EMAIL
        else ApprovalMode.AUTOMATIC
    )


def _values(facts: PlanFacts, missing_items: str) -> dict[str, str]:
    name = facts.candidate_name or "Candidate"
    return {
        "candidate_first_name": name.split()[0] if name.split() else name,
        "candidate_name": name,
        "role": facts.role or "your role",
        "start_date": facts.start_date.strftime("%d %B %Y").lstrip("0") if facts.start_date else "",
        "case_id": facts.case_id,
        "missing_items": missing_items,
        "accepted_formats": ACCEPTED_FORMATS,
        "coordinator_name": facts.coordinator_name,
        "client_name": facts.client_name or "",
    }


def _t(subject: str, body: str) -> EmailTemplate:
    return EmailTemplate(subject=subject, body=body)


# The built-in wording for the purposes that are not a document request (SPEC-31: a client created
# from scratch has no templates). A document request and a resend use `DEFAULT_TEMPLATES`. The
# API's template editor shows the same text (`apps/api/src/admin/client-setup.ts`).
PURPOSE_DEFAULTS: dict[tuple[EmailPurpose, Tone], EmailTemplate] = {
    (EmailPurpose.REMINDER, Tone.FRIENDLY): _t(
        "Friendly reminder: documents for your start, {candidate_first_name}",
        "Hi {candidate_first_name},\n\nJust a quick nudge: we are still waiting for the items "
        "below before your start on {start_date}.\n\n{missing_items}\n\nReply with the files "
        "attached whenever you are ready.\n\nThanks,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.REMINDER, Tone.FORMAL): _t(
        "Reminder: documents outstanding ({case_id})",
        "Dear {candidate_name},\n\nThe following items remain outstanding ahead of your start "
        "on {start_date}:\n\n{missing_items}\n\nYours sincerely,\n{coordinator_name}\n"
        "TalentBridge",
    ),
    (EmailPurpose.WELCOME, Tone.FRIENDLY): _t(
        "You're all set, {candidate_first_name}!",
        "Hi {candidate_first_name},\n\nGreat news: everything is in order for your start as "
        "{role} on {start_date}. The team at {client_name} will be in touch with your first-day "
        "details.\n\nWelcome aboard,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.WELCOME, Tone.FORMAL): _t(
        "Onboarding complete ({case_id})",
        "Dear {candidate_name},\n\nYour onboarding for the {role} role is complete. "
        "{client_name} will contact you with your first-day arrangements for {start_date}.\n\n"
        "Yours sincerely,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.SIGNOFF_REQUEST, Tone.FRIENDLY): _t(
        "Sign-off requested: {candidate_name}, {role} ({case_id})",
        "Hello,\n\nTalentBridge has completed its checks for {candidate_name}, starting as {role} "
        "on {start_date}. Please review the summary and approve or reject using this link: "
        "{signoff_link}\n\nThe link can be used once and expires on {signoff_expires}.\n\n"
        "Thanks,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.SIGNOFF_REQUEST, Tone.FORMAL): _t(
        "Sign-off requested: {candidate_name}, {role} ({case_id})",
        "Dear {client_name} HR,\n\nTalentBridge has completed its checks for {candidate_name}, "
        "starting as {role} on {start_date}. Please review the summary and approve or reject "
        "using this link: {signoff_link}\n\nThe link can be used once and expires on "
        "{signoff_expires}.\n\nYours sincerely,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.CLIENT_HANDOFF, Tone.FRIENDLY): _t(
        "Ready to start: {candidate_name}, {role} ({case_id})",
        "Hello,\n\n{candidate_name} is ready to start as {role} on {start_date}. Every requirement "
        "has been verified.\n\nThanks,\n{coordinator_name}\nTalentBridge",
    ),
    (EmailPurpose.CLIENT_HANDOFF, Tone.FORMAL): _t(
        "Ready to start: {candidate_name}, {role} ({case_id})",
        "Dear {client_name} HR,\n\n{candidate_name} is ready to start as {role} on {start_date}. "
        "Every requirement has been verified.\n\nYours sincerely,\n{coordinator_name}\n"
        "TalentBridge",
    ),
}


def default_template(purpose: EmailPurpose, tone: Tone) -> EmailTemplate:
    """The built-in wording for a purpose in a tone (a document request for the rest)."""
    return PURPOSE_DEFAULTS.get((purpose, tone), DEFAULT_TEMPLATES[tone])


def _template(facts: PlanFacts, purpose: EmailPurpose) -> EmailTemplate:
    found = facts.templates.get(purpose)
    if found is not None:
        return found
    if purpose is EmailPurpose.RESEND_REQUEST and EmailPurpose.CANDIDATE_REQUEST in facts.templates:
        return facts.templates[EmailPurpose.CANDIDATE_REQUEST]
    tone = facts.settings.tone if facts.settings is not None else Tone.FRIENDLY
    return default_template(purpose, tone)


def render_email(facts: PlanFacts, purpose: EmailPurpose, missing_items: str) -> tuple[str, str]:
    template = _template(facts, purpose)
    values = _values(facts, missing_items)
    subject = " ".join(render(template.subject, values).split())[:300]
    return subject, render(template.body, values).strip()


def _email(
    facts: PlanFacts,
    *,
    key: str,
    purpose: EmailPurpose,
    recipient: Recipient,
    to: str,
    subject: str,
    body: str,
    summary: str,
    templated: bool,
    draft_id: str | None = None,
    extra: dict[str, Any] | None = None,
) -> PlannedAction:
    params = SendEmailAction(
        purpose=purpose,
        recipient=recipient,
        to=[to],
        subject=subject,
        body_text=body,
        in_reply_to=facts.last_message_id,
        references=list(facts.references),
        provider_thread_id=facts.provider_thread_id,
    )
    return PlannedAction(
        key=key,
        action_id=action_id_for(key),
        params=params,
        mode=_mode(facts.settings, ActionType.SEND_EMAIL, purpose),
        summary=summary,
        email_purpose=purpose,
        recipient=recipient,
        templated=templated,
        draft_id=draft_id,
        payload={"draft_id": draft_id, **(extra or {})},
    )


def _bullets(requests: tuple[RequestItem, ...]) -> str:
    return "\n".join(f"- {r.problem}" for r in requests)


def plan_actions(
    decision: GateDecision,
    facts: PlanFacts,
    drafts: list[StoredDraft],
    *,
    version: int,
    now: datetime,
) -> tuple[list[PlannedAction], list[str]]:
    """The actions for a decision, and notes on anything that could not be planned."""
    case = facts.case_id
    planned: list[PlannedAction] = []
    notes: list[str] = []

    def key(action: ActionType, what: str) -> str:
        return action_key(case, action, what, version)

    if facts.placement_id is not None:
        k = key(ActionType.SAVE_RECORD, "record")
        planned.append(
            PlannedAction(
                key=k,
                action_id=action_id_for(k),
                params=SaveRecordAction(placement_id=facts.placement_id),
                mode=ApprovalMode.AUTOMATIC,  # always runs, never waits (R15-2)
                summary="Save the case record to the placement",
            )
        )
    if decision.frozen:
        notes.append("security issue: every outbound action except save_record is frozen")
        return planned, notes

    settings = facts.settings
    candidate = facts.candidate_email
    agent_requests = [d for d in drafts if d.purpose is EmailPurpose.CANDIDATE_REQUEST]
    agent_resends = [d for d in drafts if d.purpose is EmailPurpose.RESEND_REQUEST]
    wants_request = bool(decision.requests) or (
        decision.route is Route.WAITING_ON_CANDIDATE and bool(agent_requests)
    )
    if (wants_request or decision.resend_files) and not candidate:
        notes.append("no candidate email on the case: the request was not drafted")
    if wants_request and candidate:
        if agent_requests:
            draft = agent_requests[-1]
            subject, body, templated, draft_id = draft.subject, draft.body, False, draft.draft_id
        else:
            subject, body = render_email(
                facts, EmailPurpose.CANDIDATE_REQUEST, _bullets(decision.requests)
            )
            templated, draft_id = True, None
        planned.append(
            _email(
                facts,
                key=key(ActionType.SEND_EMAIL, "candidate_request"),
                purpose=EmailPurpose.CANDIDATE_REQUEST,
                recipient=Recipient.CANDIDATE,
                to=candidate,
                subject=subject,
                body=body,
                summary="Ask the candidate for what is missing",
                templated=templated,
                draft_id=draft_id,
                extra={"items": [r.problem for r in decision.requests]},
            )
        )
    if decision.resend_files and candidate:
        if agent_resends:
            draft = agent_resends[-1]
            subject, body, templated, draft_id = draft.subject, draft.body, False, draft.draft_id
        else:
            items = "\n".join(
                "- " + NEUTRAL_RESEND.format(filename=f.filename) for f in decision.resend_files
            )
            subject, body = render_email(facts, EmailPurpose.RESEND_REQUEST, items)
            templated, draft_id = True, None
        planned.append(
            _email(
                facts,
                key=key(ActionType.SEND_EMAIL, "resend_request"),
                purpose=EmailPurpose.RESEND_REQUEST,
                recipient=Recipient.CANDIDATE,
                to=candidate,
                subject=subject,
                body=body,
                summary="Ask the candidate to send a file again",
                templated=templated,
                draft_id=draft_id,
            )
        )
    for refused in decision.infected_files:
        k = key(ActionType.NOTIFY_SLACK, f"security:{refused.file_id}")
        planned.append(
            PlannedAction(
                key=k,
                action_id=action_id_for(k),
                params=NotifySlackAction(
                    channel=facts.coordinator_channel,
                    text=(
                        f"Security: a file on case {case} did not pass the scan and was set "
                        "aside. The candidate is asked for a new copy."
                    ),
                ),
                mode=_mode(settings, ActionType.NOTIFY_SLACK, None),
                summary="Alert the coordinators about an infected file",
            )
        )

    if (
        decision.route is Route.NEEDS_REVIEW
        and decision.urgent
        and settings
        and settings.slack_channel
    ):
        k = key(ActionType.NOTIFY_SLACK, "urgent_review")
        planned.append(
            PlannedAction(
                key=k,
                action_id=action_id_for(k),
                params=NotifySlackAction(
                    channel=settings.slack_channel,
                    text=(
                        f"Urgent review: case {case} ({facts.role or 'placement'}) starts on "
                        f"{facts.start_date.isoformat() if facts.start_date else 'soon'}."
                    ),
                ),
                mode=_mode(settings, ActionType.NOTIFY_SLACK, None),
                summary="Tell the client channel a starting case needs review",
            )
        )

    if decision.route is Route.READY and settings is not None:
        planned.extend(_handoff(decision, facts, settings, key, now, notes))
    return planned, notes


def _handoff(
    decision: GateDecision,
    facts: PlanFacts,
    settings: ClientSettings,
    key: Any,
    now: datetime,
    notes: list[str],
) -> list[PlannedAction]:
    case = facts.case_id
    out: list[PlannedAction] = []
    start = facts.start_date.isoformat() if facts.start_date else ""
    for destination in settings.handoff_destinations:
        if destination is HandoffDestination.SHEET:
            k = key(ActionType.APPEND_SHEET_ROW, "handoff")
            out.append(
                PlannedAction(
                    key=k,
                    action_id=action_id_for(k),
                    params=AppendSheetRowAction(
                        cells=[
                            case,
                            facts.candidate_name or "",
                            facts.role or "",
                            start,
                            "Ready",
                            now.isoformat(timespec="seconds"),
                            k,
                        ]
                    ),
                    mode=_mode(settings, ActionType.APPEND_SHEET_ROW, None),
                    summary="Add the placement to the client's onboarding sheet",
                )
            )
        elif destination is HandoffDestination.SLACK and settings.slack_channel:
            k = key(ActionType.NOTIFY_SLACK, "ready")
            out.append(
                PlannedAction(
                    key=k,
                    action_id=action_id_for(k),
                    params=NotifySlackAction(
                        channel=settings.slack_channel,
                        text=(
                            f"Ready: {case}: {facts.candidate_name or 'the candidate'}, "
                            f"{facts.role or 'placement'} at {facts.client_name or 'the client'}, "
                            f"starting {start}."
                        ),
                    ),
                    mode=_mode(settings, ActionType.NOTIFY_SLACK, None),
                    summary="Tell the client's channel the placement is ready",
                )
            )
        elif destination is HandoffDestination.MCP_TICKET:
            grant = settings.allowed_mcp_tools[0] if settings.allowed_mcp_tools else None
            if grant is None or facts.mcp_connection_id is None:
                notes.append("the client's MCP connection is not registered yet (SPEC-19)")
                continue
            k = key(ActionType.UPDATE_CLIENT_SYSTEM, "ticket")
            out.append(
                PlannedAction(
                    key=k,
                    action_id=action_id_for(k),
                    params=UpdateClientSystemAction(
                        connection_id=facts.mcp_connection_id,
                        tool_name=grant.tool,
                        arguments={
                            "case_id": case,
                            "candidate_name": facts.candidate_name,
                            "role": facts.role,
                            "start_date": start,
                        },
                    ),
                    # The stricter of the client's approval rule and the tool's grant: a write
                    # tool defaults to approval required (SPEC-19 R19-3).
                    mode=(
                        ApprovalMode.APPROVAL_REQUIRED
                        if grant.approval is ApprovalMode.APPROVAL_REQUIRED
                        else _mode(settings, ActionType.UPDATE_CLIENT_SYSTEM, None)
                    ),
                    summary="Open a ticket in the client's system",
                )
            )
        elif destination is HandoffDestination.EMAIL:
            to = settings.handoff_email or facts.hr_contact
            if to is None:
                notes.append("no HR address for the email hand-off")
                continue
            subject, body = render_email(facts, EmailPurpose.CLIENT_HANDOFF, "")
            out.append(
                _email(
                    facts,
                    key=key(ActionType.SEND_EMAIL, "client_handoff"),
                    purpose=EmailPurpose.CLIENT_HANDOFF,
                    recipient=Recipient.CLIENT_HR,
                    to=to,
                    subject=subject,
                    body=body,
                    summary="Send the summary to the client's HR",
                    templated=True,
                )
            )
    if facts.candidate_email:
        subject, body = render_email(facts, EmailPurpose.WELCOME, "")
        out.append(
            _email(
                facts,
                key=key(ActionType.SEND_EMAIL, "welcome"),
                purpose=EmailPurpose.WELCOME,
                recipient=Recipient.CANDIDATE,
                to=facts.candidate_email,
                subject=subject,
                body=body,
                summary="Welcome the candidate",
                templated=True,
            )
        )
    return out
