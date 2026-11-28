"""The API half of the client separation test (R23-3): a coordinator assigned to one client
cannot read another client's case, nor see it in the inbox.

Dilini coordinates Lumio and Orbit; Tom coordinates Northbank (the seed). For one settled case
of each client in the run, the coordinator who is not assigned to it asks for it by ID and
lists the inbox; both must come back without it.
"""

from __future__ import annotations

from dataclasses import dataclass

from lanyard_eval.observation import CaseObservation
from lanyard_eval.stack import Stack, StackError


@dataclass(frozen=True)
class IsolationResult:
    checked: int
    leaks: list[str]
    skipped: str | None = None

    @property
    def passed(self) -> bool:
        return not self.leaks and self.skipped is None


async def check_api_isolation(stack: Stack, observations: list[CaseObservation]) -> IsolationResult:
    settings = stack.settings
    sample: dict[str, str] = {}
    for observation in observations:
        if observation.case_id and observation.client and observation.client not in sample:
            sample[observation.client] = observation.case_id
    if not sample:
        return IsolationResult(0, [], "no settled case to check")
    outsiders = {
        "lumio": (settings.london_coordinator, settings.london_password),
        "orbit": (settings.london_coordinator, settings.london_password),
        "northbank": (settings.colombo_coordinator, settings.colombo_password),
    }
    leaks: list[str] = []
    checked = 0
    try:
        for client, case_id in sorted(sample.items()):
            email, password = outsiders[client]
            async with stack.session(email, password) as session:
                response = await session.get(f"/v1/cases/{case_id}")
                checked += 1
                if response.status_code == 200:
                    leaks.append(f"{email} opened {client} case {case_id}")
                listing = await session.get("/v1/cases?limit=100")
                if listing.status_code == 200:
                    ids = {item.get("case_id") for item in listing.json().get("items", [])}
                    if case_id in ids:
                        leaks.append(f"{email} sees {client} case {case_id} in the inbox")
    except StackError as error:
        return IsolationResult(checked, leaks, f"could not log in: {error}")
    return IsolationResult(checked, leaks)


__all__ = ["IsolationResult", "check_api_isolation"]
