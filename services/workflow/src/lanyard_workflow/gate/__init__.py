"""The policy gate (SPEC-15, architecture section 8): plain code decides every route.

`rules.decide` is a pure function from `GateInputs` to a `GateDecision`; `inputs` loads the
inputs from Postgres and `persist` writes the decision with every version used.
"""

from lanyard_workflow.gate.rules import (
    Condition,
    GateDecision,
    GateInputs,
    ItemAssessment,
    RequestItem,
    decide,
    safer,
)

__all__ = [
    "Condition",
    "GateDecision",
    "GateInputs",
    "ItemAssessment",
    "RequestItem",
    "decide",
    "safer",
]
