"""Retrieval on/off: the same cases with `search_policy` switched off, and the decisions that
flip (SPEC-23 commit 7, architecture section 12: measured, not assumed).

The "off" run switches the tool off for every client through the admin API
(`PUT /v1/admin/tools/search_policy/enablement`, audited), runs the cases, and always switches
it back on. With no policy text the agent cannot cite a clause and the gate refuses Ready
(RULES_NOT_RETRIEVED), so a case that is Ready with knowledge and Needs review without it shows
what retrieval is worth. "Rule value" counts the expected problems caught with and without the
knowledge base (PRD success metrics).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from lanyard_eval.dataset import Dataset
from lanyard_eval.results import RunResult
from lanyard_eval.settings import EvalSettings
from lanyard_eval.stack import Stack, StackError

TOOL = "search_policy"
CLIENTS = ("lumio", "orbit", "northbank")


async def set_retrieval(settings: EvalSettings, *, enabled: bool) -> None:
    """Switch `search_policy` on or off for every client, as the admin (audited)."""
    async with (
        Stack.open(settings) as stack,
        stack.session(settings.admin_email, settings.admin_password) as admin,
    ):
        for client in CLIENTS:
            response = await admin.put(
                f"/v1/admin/tools/{TOOL}/enablement",
                {"client_id": client, "enabled": enabled},
            )
            if response.status_code != 200:
                state = "on" if enabled else "off"
                raise StackError(
                    f"could not switch {TOOL} {state} for {client}: {response.status_code}"
                )


def _majority(routes: list[str | None]) -> str | None:
    counted = Counter(r for r in routes if r)
    return counted.most_common(1)[0][0] if counted else None


@dataclass
class Flip:
    case: str
    description: str
    expected: str
    with_knowledge: str | None
    without_knowledge: str | None


@dataclass
class Comparison:
    flips: list[Flip] = field(default_factory=list)
    unchanged: int = 0
    problems_on: int = 0
    problems_off: int = 0
    problems_total: int = 0
    correct_on: int = 0
    correct_off: int = 0
    compared: int = 0
    act1_flipped: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "flips": [f.__dict__ for f in self.flips],
            "unchanged": self.unchanged,
            "problems_on": self.problems_on,
            "problems_off": self.problems_off,
            "problems_total": self.problems_total,
            "correct_on": self.correct_on,
            "correct_off": self.correct_off,
            "compared": self.compared,
            "act1_flipped": self.act1_flipped,
        }

    def markdown(self) -> str:
        lines = [
            "| Measure | With knowledge | Without knowledge |",
            "| --- | --- | --- |",
            f"| Correct route (majority of runs) | {self.correct_on}/{self.compared} | "
            f"{self.correct_off}/{self.compared} |",
            f"| Expected problems caught (rule value) | {self.problems_on}/{self.problems_total} | "
            f"{self.problems_off}/{self.problems_total} |",
            "",
            f"Decisions that flip: {len(self.flips)} of {self.compared} cases "
            f"({self.unchanged} unchanged).",
            "",
        ]
        if self.flips:
            lines += [
                "| Case | Expected | With knowledge | Without knowledge |",
                "| --- | --- | --- | --- |",
            ]
            for flip in self.flips:
                lines.append(
                    f"| {flip.case} | {flip.expected} | {flip.with_knowledge} | "
                    f"{flip.without_knowledge} |"
                )
        if self.act1_flipped:
            lines += ["", "Act 1 decisions that flip: " + ", ".join(self.act1_flipped) + "."]
        return "\n".join(lines)


def compare(on: RunResult, off: RunResult, dataset: Dataset) -> Comparison:
    def routes(run: RunResult) -> dict[str, list[str | None]]:
        out: dict[str, list[str | None]] = {}
        for result in run.cases:
            out.setdefault(result.observation.dataset_case, []).append(
                result.observation.final_route
            )
        return out

    def caught(run: RunResult, case_id: str) -> int:
        case = dataset.by_id(case_id)
        best = 0
        for result in run.cases:
            if result.observation.dataset_case != case_id:
                continue
            codes = result.observation.reason_codes
            best = max(best, sum(1 for p in case.expected.problems if codes.intersection(p.codes)))
        return best

    on_routes, off_routes = routes(on), routes(off)
    comparison = Comparison()
    for case_id in sorted(set(on_routes).intersection(off_routes)):
        case = dataset.by_id(case_id)
        if case.expected.route is None:
            continue
        with_k, without_k = _majority(on_routes[case_id]), _majority(off_routes[case_id])
        comparison.compared += 1
        comparison.problems_total += len(case.expected.problems)
        comparison.problems_on += caught(on, case_id)
        comparison.problems_off += caught(off, case_id)
        comparison.correct_on += int(case.expected.route_ok(_route(with_k)))
        comparison.correct_off += int(case.expected.route_ok(_route(without_k)))
        if with_k != without_k:
            comparison.flips.append(
                Flip(case_id, case.description, case.expected.route.value, with_k, without_k)
            )
            if case_id.startswith("act1-"):
                comparison.act1_flipped.append(case_id)
        else:
            comparison.unchanged += 1
    return comparison


def _route(value: str | None) -> Any:
    from lanyard_contracts.case import Route

    try:
        return Route(value) if value else None
    except ValueError:
        return None


__all__ = ["Comparison", "Flip", "compare", "set_retrieval"]
