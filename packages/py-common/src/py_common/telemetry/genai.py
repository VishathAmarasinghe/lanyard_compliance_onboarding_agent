"""Span names and attribute keys (architecture section 23, SPEC-21 R21-1).

The GenAI semantic conventions are still in Development status, so Lanyard pins one version:
the keys below are those of semantic conventions 1.44.0, shipped in
`opentelemetry-semantic-conventions` 0.66b2 (`test_telemetry_genai_keys_match_the_pinned_version`
fails if an upgrade changes one). Spans carry `GENAI_SCHEMA_URL` on their tracer.

Span names are the operation names from section 23, without a suffix, so dashboards and the
collector's span metrics group them without high-cardinality names. The `langfuse.*` keys tell
Langfuse how to show a span that reaches it through the collector.
"""

from __future__ import annotations

from typing import Final

GENAI_SEMCONV_VERSION: Final = "1.44.0"
GENAI_SCHEMA_URL: Final = f"https://opentelemetry.io/schemas/{GENAI_SEMCONV_VERSION}"

# ---------------------------------------------------------------------------- span names

SPAN_WORKFLOW: Final = "invoke_workflow"
SPAN_SCAN: Final = "scan"
SPAN_AGENT: Final = "invoke_agent"
SPAN_CHAT: Final = "chat"
SPAN_TOOL: Final = "execute_tool"
SPAN_RETRIEVAL: Final = "retrieval"
SPAN_GATE: Final = "policy_gate"
SPAN_ACTION: Final = "action"

SPAN_TYPES: Final = (
    SPAN_WORKFLOW,
    SPAN_SCAN,
    SPAN_AGENT,
    SPAN_CHAT,
    SPAN_TOOL,
    SPAN_RETRIEVAL,
    SPAN_GATE,
    SPAN_ACTION,
)

# ---------------------------------------------------------------------------- GenAI (1.44.0)

GEN_AI_OPERATION_NAME: Final = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME: Final = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL: Final = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL: Final = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS: Final = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS: Final = "gen_ai.usage.output_tokens"
GEN_AI_AGENT_NAME: Final = "gen_ai.agent.name"
GEN_AI_AGENT_ID: Final = "gen_ai.agent.id"
GEN_AI_CONVERSATION_ID: Final = "gen_ai.conversation.id"
GEN_AI_TOOL_NAME: Final = "gen_ai.tool.name"
GEN_AI_TOOL_CALL_ARGUMENTS: Final = "gen_ai.tool.call.arguments"
GEN_AI_DATA_SOURCE_ID: Final = "gen_ai.data_source.id"

# `gen_ai.operation.name` values.
OP_INVOKE_WORKFLOW: Final = "invoke_workflow"
OP_INVOKE_AGENT: Final = "invoke_agent"
OP_CHAT: Final = "chat"
OP_EXECUTE_TOOL: Final = "execute_tool"
OP_RETRIEVAL: Final = "retrieval"

# ---------------------------------------------------------------------------- Langfuse

LF_OBSERVATION_TYPE: Final = "langfuse.observation.type"
# JSON objects. Given on a generation, Langfuse uses them instead of pricing the call itself.
LF_USAGE_DETAILS: Final = "langfuse.observation.usage_details"
LF_COST_DETAILS: Final = "langfuse.observation.cost_details"
LF_INPUT: Final = "langfuse.observation.input"
LF_OUTPUT: Final = "langfuse.observation.output"
LF_LEVEL: Final = "langfuse.observation.level"
LF_STATUS_MESSAGE: Final = "langfuse.observation.status_message"
LF_MODEL_PARAMETERS: Final = "langfuse.observation.model.parameters"
LF_PROMPT_NAME: Final = "langfuse.observation.prompt.name"
LF_PROMPT_VERSION: Final = "langfuse.observation.prompt.version"
LF_SESSION_ID: Final = "langfuse.session.id"
LF_TRACE_NAME: Final = "langfuse.trace.name"
LF_TRACE_TAGS: Final = "langfuse.trace.tags"
LF_ENVIRONMENT: Final = "langfuse.environment"

# An inner step between GenAI spans (a Checking pass, one file read). The collector forwards
# only typed spans to Langfuse, so without the type the model calls under it lose their parent.
LANGFUSE_STEP: Final = {LF_OBSERVATION_TYPE: "span"}


def langfuse_hop(*, trace_name: str | None, case_id: str | None = None) -> dict[str, str]:
    """Attributes for a span that carries a case from one process to the next (an API request,
    a queue delivery, an RPC call). Langfuse receives only spans with a Langfuse type, and it
    builds a trace's tree from parent links: drop these hops and every step after them shows
    as a separate, nameless piece ("undefined"). Langfuse also needs the trace's root span, so
    a hop that starts a trace (`trace_name` set) names it; one that continues a trace does not.
    """
    out = {LF_OBSERVATION_TYPE: "span"}
    if trace_name:
        out[LF_TRACE_NAME] = trace_name
    if case_id:
        out[LF_SESSION_ID] = case_id
        out[GEN_AI_CONVERSATION_ID] = case_id
    return out


# ---------------------------------------------------------------------------- Lanyard

CASE_ID: Final = "lanyard.case_id"
CLIENT_ID: Final = "lanyard.client_id"
TENANT_ID: Final = "lanyard.tenant_id"
SPAN_TYPE: Final = "lanyard.span.type"
