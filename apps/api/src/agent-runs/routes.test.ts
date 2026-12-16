// The second check's trail lines through the API (SPEC-34): payloads pass through, and its
// thinking is hidden like the agent's when the server hides thoughts (AGENT_SHOW_THOUGHTS).
import { describe, expect, it } from "vitest";

import type { AgentRunEventRow } from "./repository.js";
import { toEvent } from "./routes.js";

function row(kind: string, extra: Record<string, unknown> = {}): AgentRunEventRow {
  return {
    tenant_id: "talentbridge",
    run_id: "01a22b5e-0000-7000-8000-000000000001",
    case_id: "TB-2026-0001",
    client_id: "lumio",
    seq: 12,
    kind,
    model_call_seq: null,
    label: null,
    text: null,
    tool: null,
    outcome: null,
    duration_ms: null,
    ids: [],
    requirement_id: null,
    state: null,
    payload: null,
    created_at: new Date("2026-11-30T09:00:00Z"),
    updated_at: new Date("2026-11-30T09:00:00Z"),
    trace_id: null,
    run_duration_ms: null,
    run_model_calls: null,
    run_tool_calls: null,
    run_cost_usd: null,
    run_outcome: null,
    ...extra,
  } as unknown as AgentRunEventRow;
}

describe("second check events", () => {
  it("hides the verifier's thinking when thoughts are hidden, and shows it otherwise", () => {
    const thought = row("verifier_thought", { text: "The clearance is too old." });
    expect(toEvent(thought, false).text).toBeNull();
    expect(toEvent(thought, true).text).toBe("The clearance is too old.");
  });

  it("passes the start, item and end payloads through on their own kinds", () => {
    const item = toEvent(
      row("verifier_item", {
        requirement_id: "agency.contract",
        payload: {
          requirement_id: "agency.contract",
          objection: true,
          problem: "Unsigned.",
          citations: ["document:x"],
        },
      }),
      false,
    );
    expect(item.verifier_item?.objection).toBe(true);
    expect(item.verifier_end).toBeNull();
    const end = toEvent(
      row("verifier_end", {
        payload: { outcome: "kept_ready", objections: 0, duration_ms: 10, cost_usd: "0" },
      }),
      false,
    );
    expect(end.verifier_end?.outcome).toBe("kept_ready");
    expect(end.verifier_item).toBeNull();
  });
});
