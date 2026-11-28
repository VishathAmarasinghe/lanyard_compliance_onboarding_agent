import type { ApprovalSummary } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { canBatch, clientsIn, decisionProblem, pruneSelection, selectable } from "./approvals";

const preview = {
  to: ["nimal@example.test"],
  cc: [],
  subject: "Documents for your Orbit start",
  body_text: "Hello Nimal. SPECIMEN – SYNTHETIC",
};

function approval(id: string, extra: Partial<ApprovalSummary> = {}): ApprovalSummary {
  return {
    approval_id: id,
    case_id: "LAN-2026-00001",
    client_id: "orbit",
    candidate_name: "Nimal Perera",
    action_type: "send_email",
    email_purpose: "candidate_request",
    recipient: "candidate",
    status: "pending",
    templated: true,
    batchable: true,
    summary: null,
    preview,
    created_at: "2026-11-28T09:00:00Z",
    decided_at: null,
    ...extra,
  } as ApprovalSummary;
}

const a = approval("a");
const b = approval("b", { client_id: "lumio" });
const signoff = approval("s", { email_purpose: "signoff_request", recipient: "client_hr" });
const ticket = approval("t", {
  action_type: "update_client_system",
  email_purpose: null,
  preview: null,
});
const free = approval("f", { templated: false, batchable: false });

describe("what may join a batch approval", () => {
  it("allows only drafted candidate requests rendered from a template", () => {
    expect(selectable(a)).toBe(true);
    expect(selectable(signoff)).toBe(false);
    expect(selectable(ticket)).toBe(false);
    expect(selectable(free)).toBe(false);
  });

  it("refuses a sign-off request even when the API marks it batchable", () => {
    expect(selectable({ ...signoff, batchable: true, templated: true })).toBe(false);
  });

  it("refuses an item that is no longer pending", () => {
    expect(selectable({ ...a, status: "approved" })).toBe(false);
  });
});

describe("the batch button", () => {
  const items = [a, b, signoff];

  it("stays disabled until every selected item's preview has been shown", () => {
    expect(canBatch(items, new Set(), new Set())).toBe(false);
    expect(canBatch(items, new Set(["a", "b"]), new Set(["a"]))).toBe(false);
    expect(canBatch(items, new Set(["a", "b"]), new Set(["a", "b"]))).toBe(true);
  });

  it("stays disabled when a selection cannot be batched or left the queue", () => {
    expect(canBatch(items, new Set(["a", "s"]), new Set(["a", "s"]))).toBe(false);
    expect(canBatch(items, new Set(["gone"]), new Set(["gone"]))).toBe(false);
  });

  it("drops stale selections after a refresh", () => {
    expect([...pruneSelection([a], new Set(["a", "b", "s"]))]).toEqual(["a"]);
  });
});

describe("single decisions", () => {
  const draft = { subject: "Hi", body: "Body", rejectCode: "", note: "" };

  it("needs a subject and a body to edit", () => {
    expect(decisionProblem("edit", draft)).toBeNull();
    expect(decisionProblem("edit", { ...draft, body: "  " })).toMatch(/body/);
  });

  it("needs a reason to reject, and a note for OTHER", () => {
    expect(decisionProblem("reject", draft)).toMatch(/reason/);
    expect(decisionProblem("reject", { ...draft, rejectCode: "OTHER" })).toMatch(/note/);
    expect(decisionProblem("reject", { ...draft, rejectCode: "NOT_NEEDED" })).toBeNull();
  });

  it("lists the clients in the queue for the filter", () => {
    expect(clientsIn([a, b, signoff])).toEqual(["lumio", "orbit"]);
  });
});
