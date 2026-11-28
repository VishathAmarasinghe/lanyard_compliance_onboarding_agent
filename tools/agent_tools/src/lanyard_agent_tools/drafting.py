"""`draft_email`: a drafted candidate email, never a sent one (architecture section 9, R14-3).

The frame comes from the client's template (`config/clients/<id>/templates/`, seeded into
`email_templates`) in the client's tone; the "what we still need" part is written by the
drafter from the items the agent lists. The recipient is the case's candidate email, chosen
here from the case record: never an address from the model or from a document. A file that
failed as infected is asked for again in neutral words, with no technical detail. Sending is
an action that waits for a person's approval (section 15).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from typing import Literal

from lanyard_contracts.api import ToolRisk
from lanyard_contracts.common import EmailPurpose
from lanyard_contracts.events import FailureReason
from lanyard_contracts.settings import ApprovalMode, Tone
from lanyard_tool_registry import ToolContext, ToolError
from pydantic import BaseModel, Field

from lanyard_agent_tools.attachments import ACCEPTED_FORMATS
from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.facts import CaseFacts, EmailTemplate
from lanyard_agent_tools.recorder import Draft, DraftItem
from lanyard_agent_tools.services import recorder_of, services_of

DRAFT_NAMESPACE = uuid.UUID("3f1e8d2c-6b4a-4e9f-8a7b-5c3d2e1f0a9b")
_UNSAFE = re.compile(r"(@|https?://|www\.|<[a-z/])", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

NEUTRAL_RESEND = "{filename}: we could not use this file. Please send a new copy of it."

DEFAULT_TEMPLATES: dict[Tone, EmailTemplate] = {
    Tone.FRIENDLY: EmailTemplate(
        subject="A few more documents for your start, {candidate_first_name}",
        body=(
            "Hi {candidate_first_name},\n\nThanks for your documents! To get you ready for "
            "your start as {role} on {start_date}, we still need:\n\n{missing_items}\n\nYou can "
            "reply to this email with the files attached. We accept {accepted_formats}.\n\n"
            "Thanks,\n{coordinator_name}\nTalentBridge"
        ),
    ),
    Tone.FORMAL: EmailTemplate(
        subject="Documents required before your start ({case_id})",
        body=(
            "Dear {candidate_name},\n\nTo complete your onboarding for the {role} role, "
            "starting on {start_date}, please provide the following:\n\n{missing_items}\n\n"
            "Please reply to this email with the documents attached. Accepted formats: "
            "{accepted_formats}.\n\nKind regards,\n{coordinator_name}\nTalentBridge"
        ),
    ),
}


class DraftItemInput(BaseModel):
    problem: str = Field(
        min_length=3,
        max_length=300,
        description="What is missing or not accepted, and why, in plain words.",
        examples=["A BRP is no longer accepted; please send a share code instead."],
    )
    requirement_id: str | None = Field(default=None, examples=["gb.right_to_work"])
    file_id: str | None = Field(
        default=None, description="For a refused file: its file_id from list_attachments."
    )


class DraftInput(BaseModel):
    purpose: Literal["candidate_request", "resend_request"] = Field(
        description="candidate_request for missing or not accepted items; resend_request "
        "only when every item is a refused file that must be sent again."
    )
    items: list[DraftItemInput] = Field(min_length=1, max_length=20)


class DraftOutput(BaseModel):
    draft_id: str = Field(description="Name it in propose_route's send_email action.")
    purpose: str
    recipient: str
    subject: str
    body: str
    needs_approval: bool = True


class _SafeFormat(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(template: str, values: Mapping[str, str]) -> str:
    """Fill `{placeholders}`; unknown ones stay as written (and fail the safety check)."""
    return _PLACEHOLDER.sub(lambda m: _SafeFormat(values)[m.group(1)], template)


def template_for(facts: CaseFacts, purpose: EmailPurpose) -> tuple[EmailTemplate, str]:
    chosen = facts.templates.get(purpose)
    if chosen is not None:
        return chosen, f"{facts.settings.template_set}/{purpose.value}"
    if purpose is EmailPurpose.RESEND_REQUEST and EmailPurpose.CANDIDATE_REQUEST in facts.templates:
        return (
            facts.templates[EmailPurpose.CANDIDATE_REQUEST],
            f"{facts.settings.template_set}/{EmailPurpose.CANDIDATE_REQUEST.value}",
        )
    return DEFAULT_TEMPLATES[facts.settings.tone], f"default/{facts.settings.tone.value}"


def template_values(facts: CaseFacts, missing_items: str) -> dict[str, str]:
    name = facts.candidate.full_name if facts.candidate else "Candidate"
    placement = facts.placement
    return {
        "candidate_first_name": name.split()[0] if name.split() else name,
        "candidate_name": name,
        "role": placement.role if placement else "your role",
        "start_date": placement.start_date.strftime("%d %B %Y").lstrip("0") if placement else "",
        "case_id": facts.case_id,
        "missing_items": missing_items,
        "accepted_formats": ACCEPTED_FORMATS,
        "coordinator_name": facts.coordinator_name,
        "client_name": facts.client_name,
    }


def neutral_items(facts: CaseFacts, items: Sequence[DraftItemInput]) -> list[DraftItem]:
    """Validate the items and rewrite any about an infected file in neutral words."""
    refused = {str(f.file_id): f for f in facts.refused_files}
    documents = {str(d.file_id) for d in facts.documents} | {
        str(d.document_id) for d in facts.documents
    }
    out: list[DraftItem] = []
    for item in items:
        if item.requirement_id and facts.requirement(item.requirement_id) is None:
            raise ToolError(f"{item.requirement_id} is not in this case's rule set")
        if item.file_id and item.file_id not in refused and item.file_id not in documents:
            raise ToolError("file_id must be one of the files list_attachments returned")
        problem = " ".join(item.problem.split())
        if _UNSAFE.search(problem):
            raise ToolError("write the problem in plain words, with no addresses or links")
        failed = refused.get(item.file_id or "")
        if failed is not None and failed.reason is FailureReason.INFECTED:
            problem = NEUTRAL_RESEND.format(filename=failed.filename)
        out.append(
            DraftItem(problem=problem, requirement_id=item.requirement_id, file_id=item.file_id)
        )
    return out


@REGISTRY.register(
    name="draft_email",
    risk=ToolRisk.DRAFT,
    approval=ApprovalMode.APPROVAL_REQUIRED,
    timeout_s=60,
    version="1.0.0",
)
async def draft_email(args: DraftInput, ctx: ToolContext) -> DraftOutput:
    """Draft an email to the candidate asking for exactly what is missing or not accepted,
    in the client's own template and tone. It writes a draft only: a person approves it before
    it is sent, and the address is the candidate's on the case. Use it whenever the route is
    waiting_on_candidate: one item per missing document, refused file (by its file_id) or
    rejected document, each saying what is needed and why (quote the rule when one applies).
    Never include addresses, links or another person's details.
    """
    services, recorder = services_of(ctx), recorder_of(ctx)
    facts = services.facts
    if facts.candidate is None or not facts.candidate.email:
        raise ToolError("the case has no candidate email; request_human_review instead")
    purpose = EmailPurpose(args.purpose)
    items = neutral_items(facts, args.items)
    missing, degraded = await services.drafter.missing_items(facts, purpose, items)
    if _UNSAFE.search(missing):
        raise ToolError("the drafted text contained an address or a link and was discarded")
    template, template_name = template_for(facts, purpose)
    values = template_values(facts, missing)
    subject = " ".join(render(template.subject, values).split())[:300]
    body = render(template.body, values).strip()
    if _PLACEHOLDER.search(subject) or _PLACEHOLDER.search(body):
        raise ToolError("the template has an unknown placeholder; a person must draft this one")
    number = len(recorder.drafts) + 1
    draft_id = (
        "draft-"
        + uuid.uuid5(DRAFT_NAMESPACE, f"{facts.case_id}:{facts.case_version}:{number}").hex[:12]
    )
    draft = Draft(
        draft_id=draft_id,
        purpose=purpose,
        recipient="candidate",
        to=(facts.candidate.email,),
        subject=subject,
        body=body,
        items=tuple(items),
        template=template_name,
        degraded=degraded,
    )
    recorder.drafts[draft_id] = draft
    if degraded:
        recorder.mark_degraded("draft_email: the fallback drafter was used")
    return DraftOutput(
        draft_id=draft_id, purpose=purpose.value, recipient="candidate", subject=subject, body=body
    )


class TemplateDrafter:
    """The deterministic drafter: one bullet per item, in the order given. It is also what the
    model-backed drafter falls back to when the utility model is unavailable."""

    async def missing_items(
        self, facts: CaseFacts, purpose: EmailPurpose, items: Sequence[DraftItem]
    ) -> tuple[str, bool]:
        lines = []
        for item in items:
            requirement = facts.requirement(item.requirement_id) if item.requirement_id else None
            if (
                requirement is not None
                and requirement.requirement.title.lower() not in item.problem.lower()
            ):
                lines.append(f"- {requirement.requirement.title}: {item.problem}")
            else:
                lines.append(f"- {item.problem}")
        return "\n".join(lines), False
