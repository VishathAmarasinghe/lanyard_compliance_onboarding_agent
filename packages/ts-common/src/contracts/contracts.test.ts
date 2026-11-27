import { describe, expect, it } from "vitest";

import { CaseSummarySchema, EnvelopeSchema, type Envelope } from "./index.js";

const envelope = {
  message_id: "0b6f0c1e-7d2a-4c8e-9a51-3f2d8e6b1c40",
  type: "case.review_decided",
  schema_version: 1,
  tenant_id: "talentbridge",
  case_id: "TB-2026-0142",
  expected_case_version: 7,
  occurred_at: "2026-11-27T09:14:03Z",
  idempotency_key: "TB-2026-0142:review:7",
  payload: {
    review_id: "5f0e8a43-2b8c-4d7e-9a1b-6c3d2e1f0a9b",
    reviewer_id: "8c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
    decided_at: "2026-11-27T09:14:00+05:30",
    decision: { kind: "withdraw", note: null },
  },
} as const;

describe("generated contracts", () => {
  it("parses an envelope into its event type", () => {
    const parsed: Envelope = EnvelopeSchema.parse(envelope);
    expect(parsed.type).toBe("case.review_decided");
    if (parsed.type === "case.review_decided") {
      expect(parsed.payload.decision.kind).toBe("withdraw");
    }
  });

  it("rejects unknown fields, unknown types and naive timestamps", () => {
    expect(EnvelopeSchema.safeParse({ ...envelope, surprise: true }).success).toBe(false);
    expect(EnvelopeSchema.safeParse({ ...envelope, type: "case.unknown" }).success).toBe(false);
    expect(
      EnvelopeSchema.safeParse({ ...envelope, occurred_at: "2026-11-27T09:14:03" }).success,
    ).toBe(false);
  });

  it("applies the same defaults as the Python models", () => {
    const summary = CaseSummarySchema.parse({
      case_id: "TB-2026-0150",
      version: 1,
      state: "needs_review",
      priority: "normal",
      lane: "normal",
      updated_at: "2026-11-27T09:00:00Z",
    });
    expect(summary.triage).toBe(false);
    expect(summary.client_id).toBeNull();
    expect(summary.reason_count).toBe(0);
  });
});
