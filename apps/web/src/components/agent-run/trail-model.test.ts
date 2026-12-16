// The second check before Ready in the run trail (SPEC-34): its events fold into one entry.
import { describe, expect, it } from "vitest";

import {
  type AgentRunEvent,
  type VerifierEntry,
  buildTrail,
  verifierOutcomeText,
} from "./trail-model";

const AT = "2026-11-30T09:00:00.000Z";

function event(seq: number, kind: string, extra: Partial<AgentRunEvent> = {}): AgentRunEvent {
  return {
    seq,
    kind,
    created_at: AT,
    updated_at: AT,
    model_call_seq: null,
    label: null,
    text: null,
    tool: null,
    outcome: null,
    duration_ms: null,
    ids: [],
    requirement_id: null,
    state: null,
    problems: [],
    start: null,
    proposal: null,
    gate: null,
    end: null,
    verifier_start: null,
    verifier_item: null,
    verifier_end: null,
    ...extra,
  } as AgentRunEvent;
}

const start = event(10, "verifier_start", {
  verifier_start: {
    items: ["lk.identity", "agency.contract"],
    model: "gpt-6-luna",
    fallback: false,
    mode: "enforce",
  },
});

function verifier(entries: ReturnType<typeof buildTrail>): VerifierEntry {
  const found = entries.find((e) => e.kind === "verifier");
  if (!found || found.kind !== "verifier") throw new Error("no verifier entry");
  return found;
}

describe("the second check", () => {
  it("shows as checking until its end arrives", () => {
    const entry = verifier(buildTrail([start], false));
    expect(entry.running).toBe(true);
    expect(verifierOutcomeText(entry)).toBe("Checking 2 items…");
  });

  it("folds thoughts, verdicts and the outcome into one entry", () => {
    const events = [
      start,
      event(11, "verifier_thought", { text: "The clearance is 120 days old." }),
      event(12, "verifier_item", {
        verifier_item: {
          requirement_id: "lk.identity",
          objection: false,
          problem: null,
          citations: [],
        },
      }),
      event(13, "verifier_item", {
        verifier_item: {
          requirement_id: "agency.contract",
          objection: true,
          problem: "Issued 120 days before the start; the policy allows 90.",
          citations: ["chunk:harbour-3-1"],
        },
      }),
      event(14, "verifier_end", {
        verifier_end: {
          outcome: "sent_to_review",
          objections: 1,
          dropped: 0,
          dropped_why: [],
          model: "gpt-6-luna",
          fallback: false,
          duration_ms: 4200,
          cost_usd: "0.001200",
        },
      }),
    ];
    const entries = buildTrail(events, false);
    expect(entries.filter((e) => e.kind === "verifier")).toHaveLength(1);
    const entry = verifier(entries);
    expect(entry.running).toBe(false);
    expect(entry.thoughts).toEqual(["The clearance is 120 days old."]);
    expect(entry.verdicts.map((v) => v.objection)).toEqual([false, true]);
    expect(verifierOutcomeText(entry)).toBe("Sent to review: 1 objection");
  });

  it("names shadow, unavailable and off plainly", () => {
    const end = (outcome: string, objections = 0) =>
      event(20, "verifier_end", {
        verifier_end: {
          outcome,
          objections,
          dropped: 0,
          dropped_why: [],
          model: null,
          fallback: false,
          duration_ms: 0,
          cost_usd: "0",
        },
      } as Partial<AgentRunEvent>);
    expect(
      verifierOutcomeText(verifier(buildTrail([start, end("shadow_objected", 2)], false))),
    ).toBe("Objected in shadow mode; the route was not changed: 2 objections");
    expect(verifierOutcomeText(verifier(buildTrail([start, end("unavailable")], false)))).toBe(
      "Check unavailable: sent to review",
    );
    expect(verifierOutcomeText(verifier(buildTrail([end("off")], false)))).toBe(
      "The second check is off",
    );
  });
});
