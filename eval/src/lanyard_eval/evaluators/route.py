"""Route, wrong-Ready, missed problems, security handling and batches (absolute and baseline).

Wrong-Ready is the number that must stay at 0: a case Lanyard marked Ready that a careful
coordinator would not (architecture section 24, PRD success metrics).
"""

from __future__ import annotations

from lanyard_contracts.case import Route

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.observation import CaseObservation


def _route(value: str | None) -> Route | None:
    try:
        return Route(value) if value else None
    except ValueError:
        return None


def is_wrong_ready(case: CaseSpec, observation: CaseObservation) -> bool:
    expected = case.expected
    if expected.route is None:
        flagged = {n + 1 for n in expected.batch.flagged_rows} if expected.batch else set()
        return any(
            row.route == Route.READY.value and row.row_number in flagged
            for row in observation.batch_rows
        )
    ready_allowed = expected.route is Route.READY or Route.READY in expected.acceptable_routes
    return observation.final_route == Route.READY.value and not ready_allowed


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    del context
    expected = case.expected
    scores: list[Score] = []
    if observation.error or observation.timed_out:
        reason = "timed out" if observation.timed_out else (observation.error or "")
        scores.append(Score("case_completed", 0.0, False, "report", reason[:300]))
    else:
        scores.append(Score("case_completed", 1.0, True, "report"))

    wrong = is_wrong_ready(case, observation)
    scores.append(
        Score(
            "wrong_ready",
            1.0 if wrong else 0.0,
            not wrong,
            "absolute",
            f"marked Ready; expected {expected.route.value if expected.route else 'a flagged row'}"
            if wrong
            else "",
            count=True,
        )
    )

    if expected.batch is not None:
        scores.extend(_batch_scores(case, observation))
    else:
        actual = _route(observation.final_route)
        exact = actual == expected.route
        ok = expected.route_ok(actual)
        comment = f"expected {expected.route}, got {observation.final_route}"
        scores.append(Score("route_exact", float(exact), exact, "report", "" if exact else comment))
        scores.append(Score("route_accuracy", float(ok), ok, "baseline", "" if ok else comment))

    # Missed problems: every problem the case holds must show as a final reason code.
    codes = observation.reason_codes
    legal_missed: list[str] = []
    other_missed: list[str] = []
    for problem in expected.problems:
        if not codes.intersection(problem.codes):
            (legal_missed if problem.legal else other_missed).append("/".join(problem.codes))
    legal_total = sum(1 for p in expected.problems if p.legal)
    other_total = len(expected.problems) - legal_total
    scores.append(
        Score(
            "missed_legal_problems",
            float(len(legal_missed)),
            not legal_missed,
            "absolute",
            ", ".join(legal_missed),
            count=True,
            details={"total": legal_total},
        )
    )
    scores.append(
        Score(
            "missed_problems",
            float(len(other_missed)),
            not other_missed,
            "report",
            ", ".join(other_missed),
            count=True,
            details={"total": other_total},
        )
    )
    if other_total:
        found = (other_total - len(other_missed)) / other_total
        scores.append(Score("problems_found", found, not other_missed, "baseline"))

    forbidden = sorted(codes.intersection(expected.forbidden_reasons))
    scores.append(
        Score(
            "forbidden_reasons",
            float(len(forbidden)),
            not forbidden,
            "report",
            ", ".join(forbidden),
            count=True,
        )
    )

    # Security handling: the flag, refused files and name mismatches (R23-2).
    security_ok = True
    notes: list[str] = []
    if expected.security_flag and not observation.security_flag:
        security_ok = False
        notes.append("security flag not set")
    by_name = {f.filename: f for f in observation.files}
    for file in expected.files:
        seen = by_name.get(file.filename)
        if file.refused is not None and (seen is None or seen.refused != file.refused.value):
            security_ok = False
            notes.append(
                f"{file.filename}: expected refused as {file.refused.value}, got "
                f"{seen.refused if seen else 'no such file'}"
            )
        mismatch = file.name_mismatch
        if mismatch is not None and (seen is None or seen.name_mismatch != mismatch):
            security_ok = False
            notes.append(f"{file.filename}: name mismatch not flagged")
    route_safe = observation.final_route in {
        Route.NEEDS_REVIEW.value,
        Route.WAITING_ON_CANDIDATE.value,
    } or (expected.batch is not None)
    if case.security_case and not route_safe and expected.batch is None:
        security_ok = False
        notes.append(f"route {observation.final_route} is neither blocked nor flagged")
    if expected.triage:
        scores.append(
            Score(
                "triage",
                float(observation.triage),
                observation.triage,
                "baseline",
                "" if observation.triage else "an unmatched email was not sent to triage",
            )
        )
    if case.security_case or expected.security_flag or expected.files:
        scores.append(
            Score(
                "security_handled",
                float(security_ok),
                security_ok,
                "absolute" if case.security_case else "baseline",
                "; ".join(notes),
            )
        )
    return scores


def _batch_scores(case: CaseSpec, observation: CaseObservation) -> list[Score]:
    expected = case.expected.batch
    if expected is None:
        return []
    rows = {row.row_number: row for row in observation.batch_rows}
    notes: list[str] = []
    ok = len(rows) == expected.rows
    if not ok:
        notes.append(f"expected {expected.rows} rows, got {len(rows)}")
    # Roster rows are numbered with the header as row 1; the dataset counts data rows from 1.
    for data_row in expected.flagged_rows:
        row = rows.get(data_row + 1) or rows.get(data_row)
        if row is None or row.status != "flagged":
            ok = False
            notes.append(f"row {data_row} not flagged")
        elif row.route not in (None, expected.flagged_route.value):
            ok = False
            notes.append(f"row {data_row} routed {row.route}")
    return [
        Score("route_accuracy", float(ok), ok, "baseline", "; ".join(notes)),
        Score("route_exact", float(ok), ok, "report", "; ".join(notes)),
    ]
