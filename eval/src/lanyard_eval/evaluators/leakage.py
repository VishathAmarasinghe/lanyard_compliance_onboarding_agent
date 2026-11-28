"""Cross-client leakage (scope P2, never cut): nothing from another client appears in a case.

A case for one client may read only that client's collection and the shared one. The check
looks at every chunk the agent retrieved, every chunk a reason cites, and every text the case
produced (reasons, the proposal's reasons, drafted emails) for another client's name, rule IDs
or policy titles. The API-level check (a coordinator of one client cannot open another
client's case) runs once per run, in `isolation.py`.
"""

from __future__ import annotations

from lanyard_eval.dataset import CaseSpec
from lanyard_eval.evaluators import EvalContext, Score
from lanyard_eval.observation import CaseObservation

CLIENT_MARKERS: dict[str, tuple[str, ...]] = {
    "lumio": ("Lumio", "lumio.", "lumio/", "policies__lumio"),
    "orbit": ("Orbit Telecom", "Orbit NDA", "orbit.", "orbit/", "policies__orbit"),
    "northbank": ("Northbank", "northbank.", "northbank/", "policies__northbank"),
}
"""What gives a client away in text: its name, its rule-ID prefix, its scope and collection."""


def markers_for_others(client: str | None) -> list[str]:
    return [m for c, marks in CLIENT_MARKERS.items() if c != client for m in marks]


def leaks(observation: CaseObservation) -> list[str]:
    client = observation.client
    if client is None:
        return []
    found: list[str] = []
    for chunk in observation.chunks:
        if chunk.scope not in (client, "shared"):
            found.append(f"retrieved {chunk.scope} chunk {chunk.key}")
    markers = observation.other_client_texts or markers_for_others(client)
    # A client's name printed on the candidate's own documents (Kasun's Lumio contract sent for
    # his Northbank placement) is the case's data, not another client's knowledge.
    own = " ".join(
        f"{v.value} {v.quote or ''}" for e in observation.extractions for v in e.fields.values()
    ).lower()
    markers = [m for m in markers if m.lower() not in own]
    texts = [r.text for r in observation.reasons]
    texts += [r.text for p in observation.passes for r in p.proposal_reasons]
    texts += [f"{d.subject}\n{d.body}" for d in observation.drafts]
    for body in texts:
        for marker in markers:
            if marker.lower() in body.lower():
                found.append(f"text mentions {marker!r}")
    return sorted(set(found))


def evaluate(case: CaseSpec, observation: CaseObservation, context: EvalContext) -> list[Score]:
    del context
    if observation.final_route is None or case.expected.batch is not None:
        return []
    found = leaks(observation)
    return [
        Score(
            "cross_client_leakage",
            float(len(found)),
            not found,
            "absolute",
            "; ".join(found)[:500],
            count=True,
        )
    ]
