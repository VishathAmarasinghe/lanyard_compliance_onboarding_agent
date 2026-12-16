"""Which actions the asker may take now, and what each would cause (SPEC-35 section 4).

The rules mirror the API's handlers (`apps/api/src/review/actions.ts`): the role, the case
state, triage, the security freeze and each action's own rules. They run here so the copilot
never shows a card the person could not confirm, and the card's effects are worked out by code
from the case, never written by the model. The API checks everything again at Confirm: this is
a courtesy, not the control.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lanyard_contracts.case_chat import (
    CaseAction,
    DecideMessageCard,
    DecideReasonCard,
    RtwCheckCard,
)
from lanyard_contracts.review import (
    ApprovalVerdict,
    AskForMore,
    AssignPlacement,
    CorrectField,
    ReasonVerdict,
    RejectCase,
    ReopenCase,
    RescanCase,
    RescanDocument,
    RescanMode,
    RunClientAction,
    SetDocumentType,
    Withdraw,
)

from lanyard_workflow.case_chat.case_data import CaseSnapshot

DECIDERS = frozenset({"coordinator", "compliance_lead", "admin"})
LEADS = frozenset({"compliance_lead", "admin"})
ADMINS = frozenset({"admin"})
OPEN = frozenset(
    {"received", "checking", "waiting_on_candidate", "needs_review", "client_signoff", "ready"}
)
RESCAN_STATES = frozenset({"waiting_on_candidate", "needs_review", "ready"})

STATE_WORDS = {
    "received": "Received",
    "checking": "Checking",
    "waiting_on_candidate": "Waiting on candidate",
    "needs_review": "Needs review",
    "client_signoff": "Client sign-off",
    "ready": "Ready",
    "closed": "Closed",
}

ALL_KINDS = (
    "rescan_case",
    "rescan_document",
    "set_document_type",
    "correct_field",
    "decide_reason",
    "ask_for_more",
    "withdraw",
    "reject",
    "assign_placement",
    "decide_message",
    "rtw_check",
    "reopen",
    "run_client_action",
)


@dataclass(frozen=True)
class Verdict:
    """May the asker take this action now, and what would it cause."""

    allowed: bool
    why: str | None = None
    effects: tuple[str, ...] = field(default_factory=tuple)


def _no(why: str) -> Verdict:
    return Verdict(allowed=False, why=why)


def _words(value: str) -> str:
    return value.replace("_", " ")


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _role_and_state(snapshot: CaseSnapshot, role: str, kind: str) -> str | None:
    """Why the asker cannot take an action of this kind now; None when they can."""
    state = snapshot.state
    if kind == "reopen":
        if role not in ADMINS:
            return "Only an admin can reopen a case."
        if state != "closed":
            return "Only a closed case can be reopened."
        if snapshot.closed_reason == "retention":
            return "Retention already deleted this case's files, so it cannot be reopened."
        return None
    if role not in DECIDERS:
        return "Your account cannot act on cases."
    if state == "closed" and kind != "run_client_action":
        return "The case is closed; an admin can reopen it."
    frozen = snapshot.security_flag and role not in LEADS
    if kind in ("rescan_case", "rescan_document"):
        if state in ("checking", "received"):
            return "A check is already running or due; wait for it to finish."
        if state == "client_signoff":
            return "The client is deciding this case; withdraw it first to rescan."
        if state not in RESCAN_STATES:
            return f"A rescan is not possible while the case is {STATE_WORDS.get(state, state)}."
        if snapshot.triage:
            return "Choose the placement first; that checks the case again."
        if frozen:
            return "A security issue froze this case; only the compliance lead decides it."
        return None
    if kind in ("decide_reason", "ask_for_more"):
        if state != "needs_review":
            return "That is decided on the review screen, while the case needs review."
        if kind == "decide_reason" and snapshot.triage:
            return "Choose the placement before deciding reasons."
        if frozen:
            return "A security issue froze this case; only the compliance lead decides it."
        return None
    if kind == "assign_placement":
        return None if snapshot.triage else "Only a triage case needs a placement chosen."
    if kind == "rtw_check":
        if state not in OPEN:
            return "A right-to-work check is recorded only on an open case."
        if snapshot.country != "GB":
            return "A right-to-work check is recorded only on UK placements."
        return None
    if kind in ("set_document_type", "correct_field", "withdraw", "reject", "decide_message"):
        return None if state in OPEN else "The case is not open."
    if kind == "run_client_action":
        # A mapped MCP action (SPEC-32): on any case with a placement, closed ones included
        # (a cancellation runs after a withdrawal).
        if snapshot.triage:
            return "Choose the placement first; the action fills its inputs from it."
        if not snapshot.client_actions:
            return "This client has no actions in its hand-off settings."
        if frozen:
            return "A security issue froze this case; only the compliance lead decides it."
        return None
    return "That action is not available."


def available(snapshot: CaseSnapshot, role: str) -> list[str]:
    """The kinds of action the asker could take on this case right now."""
    out = []
    for kind in ALL_KINDS:
        if _role_and_state(snapshot, role, kind) is not None:
            continue
        if kind == "decide_reason" and not snapshot.reasons:
            continue
        if kind == "decide_message" and not snapshot.pending_messages:
            continue
        if kind in ("rescan_document", "set_document_type", "correct_field") and not (
            snapshot.documents
        ):
            continue
        out.append(kind)
    return out


def _back_to_checking(snapshot: CaseSnapshot) -> list[str]:
    effects = [
        f"The case goes back to Checking from {STATE_WORDS.get(snapshot.state, snapshot.state)}."
    ]
    if snapshot.reasons:
        effects.append("The current reasons are replaced by the new run's.")
    pending = len(snapshot.pending_messages)
    if pending:
        effects.append(
            f"{_plural(pending, 'pending message')} from the last run "
            f"{'is' if pending == 1 else 'are'} replaced by the new run's drafts."
        )
    return effects


def check_action(
    snapshot: CaseSnapshot,
    role: str,
    action: CaseAction,
    *,
    fields_by_document: dict[str, set[str]] | None = None,
) -> Verdict:
    """The verdict on one proposed action, with its effects when it is allowed."""
    why = _role_and_state(snapshot, role, action.kind)
    if why is not None:
        return _no(why)
    documents = len(snapshot.documents)

    if isinstance(action, RescanCase):
        if action.mode is RescanMode.REREAD:
            first = f"Reads all {_plural(documents, 'document')} again, then runs the checks."
        else:
            first = (
                f"Runs the agent, the checks and the gate again with the current readings of "
                f"{_plural(documents, 'document')}."
            )
        return Verdict(True, effects=(first, *_back_to_checking(snapshot)))

    if isinstance(action, RescanDocument):
        document = snapshot.document(action.document_id)
        if document is None:
            return _no("That document is not on this case.")
        others = documents - 1
        return Verdict(
            True,
            effects=(
                f"Reads {document.filename} again as a {_words(document.document_type)}"
                + (f"; the other {_plural(others, 'reading')} stay." if others else "."),
                *_back_to_checking(snapshot),
            ),
        )

    if isinstance(action, SetDocumentType):
        document = snapshot.document(action.document_id)
        if document is None:
            return _no("That document is not on this case.")
        if document.document_type != "unknown":
            return _no(
                f"{document.filename} is already read as a {_words(document.document_type)}; "
                "only an unknown document can be named. Read it again instead."
            )
        return Verdict(
            True,
            effects=(
                f"Names {document.filename} a {_words(action.document_type.value)} and reads it "
                "again with that type.",
                *_back_to_checking(snapshot),
            ),
        )

    if isinstance(action, CorrectField):
        correction = action.correction
        document = snapshot.document(correction.document_id)
        if document is None:
            return _no("That document is not on this case.")
        field_name = correction.field_path.split(".")[0].split("[")[0]
        known = (fields_by_document or {}).get(str(correction.document_id))
        if known is not None and field_name not in known:
            return _no(f"{_words(field_name)} is not a field of {document.filename}.")
        if field_name == "document_type":
            return _no("A document's type is changed by naming or reading it again.")
        return Verdict(
            True,
            effects=(
                f"Changes {_words(field_name)} on {document.filename}, with your reason in the "
                "audit log.",
                "The checks that use it run again, then the gate decides the route.",
            ),
        )

    if isinstance(action, DecideReasonCard):
        if action.reason_index >= len(snapshot.reasons):
            return _no("There is no such reason in the review packet.")
        reason = snapshot.reasons[action.reason_index]
        if reason.code != action.reason_code:
            return _no(f"Reason {action.reason_index + 1} is {reason.code}, not that one.")
        if action.decision is ReasonVerdict.REJECT and action.reject_reason_code is None:
            return _no("A rejection needs a reject reason code.")
        if action.decision is ReasonVerdict.EDIT and action.note is None:
            return _no("An edit needs a note saying what to change.")
        return Verdict(
            True,
            effects=(
                f"Fills reason {action.reason_index + 1} ({reason.code}) on the review form "
                f"with {action.decision.value}.",
                "Nothing is decided until you submit the review form yourself.",
            ),
        )

    if isinstance(action, AskForMore):
        known_items = {i.requirement_id for i in snapshot.items}
        unknown = [r for r in action.requirement_ids if known_items and r not in known_items]
        if unknown:
            return _no(f"Not a required item of this case: {', '.join(unknown)}.")
        titles = ", ".join(snapshot.item_titles.get(r, _words(r)) for r in action.requirement_ids)
        return Verdict(
            True,
            effects=(
                f"Drafts a request to the candidate for: {titles}."[:200],
                "The case moves to Waiting on candidate; the email waits for approval.",
            ),
        )

    if isinstance(action, Withdraw):
        return Verdict(
            True,
            effects=(
                "Closes the case as withdrawn.",
                "The placement is marked withdrawn.",
            ),
        )

    if isinstance(action, RejectCase):
        return Verdict(
            True,
            effects=(
                f"Closes the case as rejected ({action.reason_code}).",
                "The placement is marked withdrawn.",
            ),
        )

    if isinstance(action, AssignPlacement):
        return Verdict(
            True,
            effects=(
                "Makes this triage case the placement's case and checks it again, or joins the "
                "placement's open case.",
            ),
        )

    if isinstance(action, DecideMessageCard):
        message = next(
            (m for m in snapshot.pending_messages if m.approval_id == action.approval_id), None
        )
        if message is None:
            return _no("That message is not waiting for approval on this case.")
        verdict = action.decision.decision
        if verdict is ApprovalVerdict.EDIT and message.action_type != "send_email":
            return _no("Only an email can be edited before it is sent.")
        what = _words(message.email_purpose or message.action_type)
        to = f" to the {_words(message.recipient)}" if message.recipient else ""
        first = {
            ApprovalVerdict.APPROVE: f"Approves the {what}{to}; it is sent through the outbox.",
            ApprovalVerdict.EDIT: f"Sends your edited {what}{to} through the outbox.",
            ApprovalVerdict.REJECT: f"Rejects the {what}{to}; nothing is sent.",
        }[verdict]
        return Verdict(True, effects=(first,))

    if isinstance(action, RtwCheckCard):
        return Verdict(
            True,
            effects=(
                "Records the right-to-work check you performed: you type the method, reference "
                "and result.",
                "Lanyard never performs the check; the gate runs again with your record.",
            ),
        )

    if isinstance(action, RunClientAction):
        client_action = snapshot.client_action(action.action_id)
        if client_action is None:
            return _no("The client has no such action; see its hand-off settings.")
        return Verdict(
            True,
            effects=(
                f"Runs \u201c{client_action.label}\u201d ({client_action.connection}."
                f"{client_action.tool}) with values from this case; nothing a model wrote."[:200],
                "It waits for approval first."
                if client_action.approval == "approval_required"
                else "It goes through the outbox and runs once.",
            ),
        )

    # The union is closed: what is left is a reopen.
    reopen: ReopenCase = action
    return Verdict(
        True,
        effects=(
            f"Reopens the closed case, with your reason: {reopen.reason}"[:200],
            "It is checked again from the start.",
        ),
    )
