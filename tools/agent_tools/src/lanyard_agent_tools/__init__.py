"""The agent's tools (SPEC-14, architecture section 9): one module per tool, each registered
once with the registry decorator. Read, check, draft, signal and terminal tools only: the agent
never calls a write tool; outbound actions are proposed by type and run by the workflow after
the policy gate.

    from lanyard_agent_tools import REGISTRY, ToolServices, RunRecorder
    tools = REGISTRY.langchain_tools(client_id, switched_on=settings.enabled_tools)
"""

from lanyard_agent_tools import (
    attachments,  # noqa: F401 - registers list_attachments
    checking,  # noqa: F401 - registers the code-check tools
    drafting,  # noqa: F401 - registers draft_email
    entities,  # noqa: F401 - registers the entity tools
    policy,  # noqa: F401 - registers search_policy and get_client_rules
    proposal,  # noqa: F401 - registers propose_route
    reading,  # noqa: F401 - registers read_document
    review,  # noqa: F401 - registers request_human_review
)
from lanyard_agent_tools.catalog import REGISTRY
from lanyard_agent_tools.drafting import TemplateDrafter
from lanyard_agent_tools.facts import (
    CandidateFacts,
    CaseDocument,
    CaseFacts,
    EffectiveRequirement,
    EmailBodyFacts,
    EmailTemplate,
    IgnoredPart,
    LinkFacts,
    PlacementFacts,
    RefusedFile,
)
from lanyard_agent_tools.proposal import (
    RECIPIENT_FOR,
    ProposalInput,
    ProposalRejected,
    standing_reviews,
    to_proposed_route,
    validate_proposal,
)
from lanyard_agent_tools.recorder import Draft, DraftItem, NoRuleFound, RunRecorder, ToolCall
from lanyard_agent_tools.review import (
    MULTIPLE_IDENTITIES,
    NO_RULE_FOUND,
    SECURITY_SUSPECTED_INJECTION,
)
from lanyard_agent_tools.services import (
    CleanStore,
    Drafter,
    PastPlacement,
    PastPlacements,
    Reader,
    Resolver,
    Search,
    ToolServices,
)

__all__ = [
    "MULTIPLE_IDENTITIES",
    "NO_RULE_FOUND",
    "RECIPIENT_FOR",
    "REGISTRY",
    "SECURITY_SUSPECTED_INJECTION",
    "CandidateFacts",
    "CaseDocument",
    "CaseFacts",
    "CleanStore",
    "Draft",
    "DraftItem",
    "Drafter",
    "EffectiveRequirement",
    "EmailBodyFacts",
    "EmailTemplate",
    "IgnoredPart",
    "LinkFacts",
    "NoRuleFound",
    "PastPlacement",
    "PastPlacements",
    "PlacementFacts",
    "ProposalInput",
    "ProposalRejected",
    "Reader",
    "RefusedFile",
    "Resolver",
    "RunRecorder",
    "Search",
    "TemplateDrafter",
    "ToolCall",
    "ToolServices",
    "standing_reviews",
    "to_proposed_route",
    "validate_proposal",
]
