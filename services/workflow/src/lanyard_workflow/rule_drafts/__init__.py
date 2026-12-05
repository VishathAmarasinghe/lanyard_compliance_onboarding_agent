"""Draft a client's rules from its policy, with a backtest (SPEC-36, ADR-0055).

A person asks for a draft from a client's active policy versions. The knowledge process runs a
read-only drafting agent that proposes requirements one at a time; code checks each as it is
proposed (citations and quotes, numbers and their conversion, stricter-only against inherited
items), then diffs the draft against the rules in force and backtests it with no model calls.
A person reviews it and saves it through the ordinary rules form; nothing here writes rules.

- `periods`: "3 months" → 90 days, a fixed table.
- `layers`: the country, agency and client rule sets in force.
- `sources`: the selected policy versions' chunks, tagged for the agent, and their search.
- `validation`: the checks on one proposed requirement.
- `diff`: the draft against the rules in force.
- `synthetic` and `backtest`: boundary readings through the gate's item rules, and a replay of
  the client's stored readings.
- `store`: the draft's row, its trail and the live notifications.
- `tools` and `agent`: the drafting agent; `consumer`: `rules.draft.requested`.
"""

QUEUE = "rules.draft.requested"
CHANNEL = "lanyard_rule_draft"
