"""What a person's decisions mean for a case's route (SPEC-16, architecture section 15).

    outcome = decide_reasons(packet, decisions, settings=..., uk=..., rtw_recorded=...)

Pure code. A review carries one decision per reason in the packet, never one for all (ASI09):

- Every reason approved or edited: the case is Ready, or Client sign-off when the client signs
  off itself. A person's approval is the evidence, so the gate's automatic-approval conditions do
  not apply, but two things a person cannot wave through still do: a UK case needs the
  coordinator's recorded right-to-work check, and a case needs usable client settings.
- Any reason rejected: the item is not acceptable, so the candidate is asked again for each
  rejected reason (Waiting on candidate, with a drafted request that waits for approval).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from lanyard_contracts.case import Reason, Route
from lanyard_contracts.review import ReasonDecision, ReasonVerdict
from lanyard_contracts.settings import ClientSettings

from lanyard_workflow.gate.rules import RequestItem

RTW_CODE = "RTW_CHECK_NOT_RECORDED"
RTW_TEXT = (
    "The UK right-to-work check has not been recorded. A coordinator must perform the official "
    "check and record it before the case can move on."
)

# Reason codes no approval can clear: only a recorded fact can.
NOT_APPROVABLE = frozenset({RTW_CODE, "TRIAGE_PLACEMENT"})

REJECT_WORDS = {
    "DOC_NOT_ACCEPTED": "the document is not accepted",
    "DOC_EXPIRED": "the document has expired",
    "DOC_UNREADABLE": "the document could not be read",
    "DOC_WRONG_PERSON": "the document does not belong to the candidate",
    "DOC_INCOMPLETE": "the document is incomplete",
}


class DecisionMismatchError(ValueError):
    """The decisions do not match the packet's reasons one for one."""


@dataclass(frozen=True)
class HumanOutcome:
    route: Route
    reasons: tuple[Reason, ...]
    """Why the route is what it is: for the decision row and the next reviewer."""
    requests: tuple[RequestItem, ...] = ()
    cleared: tuple[str, ...] = ()
    """Codes of the reasons the reviewer approved or edited."""
    rejected: tuple[str, ...] = ()


def match_decisions(
    packet: Sequence[Reason], decisions: Sequence[ReasonDecision]
) -> list[tuple[Reason, ReasonDecision]]:
    """Pair each reason with its decision: by code, in order for codes that repeat."""
    by_code: dict[str, list[ReasonDecision]] = defaultdict(list)
    for decision in decisions:
        by_code[decision.reason_code].append(decision)
    wanted: dict[str, int] = defaultdict(int)
    for reason in packet:
        wanted[reason.code] += 1
    if {c: len(d) for c, d in by_code.items()} != dict(wanted):
        missing = sorted(set(wanted) - set(by_code))
        extra = sorted(set(by_code) - set(wanted))
        raise DecisionMismatchError(
            "every reason needs exactly one decision"
            + (f"; missing: {', '.join(missing)}" if missing else "")
            + (f"; not in the packet: {', '.join(extra)}" if extra else "")
        )
    seen: dict[str, int] = defaultdict(int)
    pairs = []
    for reason in packet:
        index = seen[reason.code]
        seen[reason.code] += 1
        pairs.append((reason, by_code[reason.code][index]))
    return pairs


def _request_text(reason: Reason, decision: ReasonDecision) -> str:
    code = decision.reject_reason_code or ""
    why = REJECT_WORDS.get(code, code.replace("_", " ").lower() or "it was not accepted")
    text = f"{reason.text.rstrip('.')} ({why})."
    if decision.note:
        text += f" {decision.note}"
    return text[:1000]


def decide_reasons(
    packet: Sequence[Reason],
    decisions: Sequence[ReasonDecision],
    *,
    settings: ClientSettings | None,
    uk: bool,
    rtw_recorded: bool,
) -> HumanOutcome:
    pairs = match_decisions(packet, decisions)
    cleared = tuple(r.code for r, d in pairs if d.decision is not ReasonVerdict.REJECT)
    rejected = [(r, d) for r, d in pairs if d.decision is ReasonVerdict.REJECT]
    blocked = [
        r for r, d in pairs if r.code in NOT_APPROVABLE and d.decision is not ReasonVerdict.REJECT
    ]
    if rejected:
        requests = tuple(
            RequestItem(_request_text(r, d), requirement_id=d.requirement_id) for r, d in rejected
        )
        reasons = tuple(
            Reason(
                code=d.reject_reason_code or r.code,
                text=_request_text(r, d),
                citations=list(r.citations),
            )
            for r, d in rejected
        )
        return HumanOutcome(
            Route.WAITING_ON_CANDIDATE,
            reasons,
            requests,
            cleared=cleared,
            rejected=tuple(r.code for r, _ in rejected),
        )
    if uk and not rtw_recorded:
        return HumanOutcome(
            Route.NEEDS_REVIEW,
            (Reason(code=RTW_CODE, text=RTW_TEXT, citations=["gate.uk_right_to_work"]),),
            cleared=cleared,
        )
    if blocked:
        return HumanOutcome(
            Route.NEEDS_REVIEW,
            tuple(blocked),
            cleared=tuple(c for c in cleared if c not in NOT_APPROVABLE),
        )
    if settings is None:
        return HumanOutcome(
            Route.NEEDS_REVIEW,
            (
                Reason(
                    code="SETTINGS_UNAVAILABLE",
                    text="The client's settings could not be used, so the case cannot move on.",
                    citations=["gate.ready"],
                ),
            ),
            cleared=cleared,
        )
    approved = Reason(
        code="APPROVED_BY_REVIEWER",
        text="A reviewer decided every reason with the evidence in view.",
        citations=["review.decision"],
    )
    if settings.signoff.required:
        return HumanOutcome(Route.CLIENT_SIGNOFF, (approved,), cleared=cleared)
    return HumanOutcome(Route.READY, (approved,), cleared=cleared)
