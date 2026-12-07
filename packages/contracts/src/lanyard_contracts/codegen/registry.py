"""Which models are exported to JSON Schema, TypeScript and Zod.

Every model a contract module lists in `__all__` is exported, so a new model needs no change
here. Discriminated unions that are used in several places get a name of their own below,
so the generated code refers to them by name instead of repeating them inline.
"""

from __future__ import annotations

from types import ModuleType

from pydantic import BaseModel, RootModel

from lanyard_contracts import (
    activity,
    agent_run,
    api,
    case,
    case_chat,
    documents,
    envelope,
    events,
    intake,
    knowledge,
    mcp,
    proposal,
    review,
    rule_drafts,
    settings,
)

CONTRACT_MODULES: tuple[ModuleType, ...] = (
    intake,
    review,
    envelope,
    events,
    documents,
    case,
    proposal,
    knowledge,
    settings,
    activity,
    agent_run,
    api,
    case_chat,
    rule_drafts,
    mcp,
)


class ReviewDecision(RootModel[review.ReviewDecision]):
    """Every decision a person can send to a case, as carried by `case.review_decided`."""


class CaseReviewDecision(RootModel[review.CaseReviewDecision]):
    """Body of `POST /cases/{id}/review`."""


class FileVerdict(RootModel[events.FileVerdict]):
    """The scan result for one file: passed with a clean copy, or failed with a reason."""


class ActionParams(RootModel[events.ActionParams]):
    """The parameters of one outbound action, chosen by `type`."""


class DocumentData(RootModel[documents.DocumentData]):
    """The typed data of one document, chosen by `document_type`."""


class McpAuthInput(RootModel[mcp.McpAuthInput]):
    """How an MCP connection signs in, chosen by `kind` (SPEC-32)."""


class CaseAction(RootModel[case_chat.CaseAction]):
    """Every action the copilot may propose on its case, chosen by `kind` (SPEC-35)."""


NAMED_UNIONS: tuple[type[BaseModel], ...] = (
    events.Envelope,
    ReviewDecision,
    CaseReviewDecision,
    FileVerdict,
    ActionParams,
    DocumentData,
    CaseAction,
    McpAuthInput,
)


def _is_exportable(obj: object) -> bool:
    if not isinstance(obj, type) or not issubclass(obj, BaseModel):
        return False
    if obj.__name__.endswith("Base") or obj.__name__.startswith("_"):
        return False
    # An unparametrised generic (`ExtractedField`) is exported only through its aliases.
    return not obj.__pydantic_generic_metadata__["parameters"]


def exported_models() -> list[type[BaseModel]]:
    """Every exported model, each once, in a stable order."""
    found: dict[str, type[BaseModel]] = {}
    for module in CONTRACT_MODULES:
        for name in getattr(module, "__all__", ()):
            obj = getattr(module, name)
            if _is_exportable(obj):
                found.setdefault(obj.__name__, obj)
    for union in NAMED_UNIONS:
        found[union.__name__] = union
    return [found[name] for name in sorted(found)]
