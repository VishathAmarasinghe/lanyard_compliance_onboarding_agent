"""Metric instruments behind the dashboard and the alert rules (SPEC-21 commits 1 and 5).

The instruments come from the global meter provider. Before `init_telemetry` installs the SDK
they are the API's proxies, which start forwarding once it does, so module-level instruments
are safe. Names are Prometheus-style with no unit suffix of their own: the collector sends them
to Prometheus over OTLP, which adds `_total` to counters and `_seconds` to second histograms.
Attribute values are low-cardinality only: a client ID, a route, a role, never a case ID.
"""

from __future__ import annotations

from opentelemetry import metrics

_meter = metrics.get_meter("lanyard")

# Model calls (from the `chat` spans): cost per client, role and model.
llm_calls = _meter.create_counter(
    "lanyard_llm_calls", description="Model calls by role, provider, model and attempt"
)
llm_tokens = _meter.create_counter(
    "lanyard_llm_tokens", description="Model tokens by role, model and direction (input, output)"
)
llm_cost = _meter.create_counter(
    "lanyard_llm_cost_usd", description="Model cost in US dollars by client, role and model"
)

# Agent runs: outcomes, degraded runs, budget hits and cost per run.
agent_runs = _meter.create_counter(
    "lanyard_agent_runs", description="Agent runs by client, outcome, route and degraded flag"
)
agent_run_events_failed = _meter.create_counter(
    "lanyard_agent_run_events_failed",
    description="Agent run trail events that could not be written (SPEC-33); the run carries on",
)
agent_run_cost = _meter.create_histogram(
    "lanyard_agent_run_cost_usd",
    description="Cost of one agent run in US dollars, by client",
    explicit_bucket_boundaries_advisory=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0],
)

# Retrieval: the "no rule found" rate per client.
# The second check before Ready (SPEC-34): outcome by mode, and the objections it raised.
verifier_runs = _meter.create_counter(
    "lanyard_verifier_runs",
    description="Second checks by mode and outcome (kept_ready, sent_to_review, "
    "shadow_objected, unavailable)",
)
verifier_objections = _meter.create_counter(
    "lanyard_verifier_objections",
    description="Objections the second check raised (after its citation check), by mode",
)
retrievals = _meter.create_counter(
    "lanyard_retrievals", description="Policy searches by client, no-rule-found and degraded"
)

# Cost of a case so far, recorded at each gate decision from its agent runs (R21-2).
case_cost = _meter.create_histogram(
    "lanyard_case_cost_usd",
    description="Model cost of a case so far, in US dollars, at each gate decision, by client",
    explicit_bucket_boundaries_advisory=[0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0],
)

# The policy gate and people's review.
gate_decisions = _meter.create_counter(
    "lanyard_gate_decisions", description="Gate decisions by client, proposed and final route"
)
review_corrections = _meter.create_counter(
    "lanyard_review_corrections", description="Field corrections by reviewers, by client and field"
)
review_decisions = _meter.create_counter(
    "lanyard_review_decisions", description="Review decisions by client and decision"
)
model_unavailable_alerts = _meter.create_counter(
    "lanyard_case_model_unavailable_alerts",
    description="Cases parked as 'model unavailable' past the alert limit, by client",
)

# Files and messages.
scan_verdicts = _meter.create_counter(
    "lanyard_scan_verdicts", description="Scan verdicts by status and failure reason"
)
messages = _meter.create_counter(
    "lanyard_messaging_messages", description="Messages handled by queue and outcome"
)
message_wait = _meter.create_histogram(
    "lanyard_messaging_wait",
    unit="s",
    description="Seconds from a message's occurred_at to the start of its handling, by queue",
    explicit_bucket_boundaries_advisory=[0.1, 0.5, 1, 5, 15, 30, 60, 120, 300, 900, 1800, 3600],
)
actions = _meter.create_counter(
    "lanyard_actions", description="Outbound actions by type and outcome"
)

# Prompt releases (SPEC-22).
prompt_watchdog_mismatches = _meter.create_counter(
    "lanyard_prompt_watchdog_mismatches",
    description="Live 'production' labels that did not match prompt_releases, by prompt",
)
prompt_watchdog_checks = _meter.create_counter(
    "lanyard_prompt_watchdog_checks", description="Prompt watchdog passes by result"
)
prompt_fallbacks = _meter.create_counter(
    "lanyard_prompt_fallbacks",
    description="Prompts served from the bundled copy because Langfuse was unreachable",
)
