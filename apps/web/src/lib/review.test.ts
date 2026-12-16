import type { Extraction, Reason } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { confidenceText, confidenceTone, fieldsOf } from "./fields";
import {
  canSubmit,
  citationLabel,
  decided,
  EMPTY,
  problemOf,
  reasonKey,
  toDecisions,
  type DraftDecision,
} from "./review";

const reasons: Reason[] = [
  { code: "NAME_MISMATCH", text: "Names differ", citations: ["rule:agency.photo_id"] },
  { code: "NAME_MISMATCH", text: "Names differ again", citations: ["document:x"] },
  { code: "RTW_CHECK_NOT_RECORDED", text: "No check", citations: ["rule:uk.rtw"] },
];

const approve: DraftDecision = { ...EMPTY, decision: "approve" };

describe("the review screen's submit rule", () => {
  it("stays disabled until every reason, including repeated codes, has a decision", () => {
    const drafts: Record<string, DraftDecision> = {};
    expect(canSubmit(reasons, drafts)).toBe(false);
    drafts[reasonKey(reasons[0]!, 0)] = approve;
    drafts[reasonKey(reasons[2]!, 2)] = approve;
    expect(canSubmit(reasons, drafts)).toBe(false);
    expect(decided(reasons, drafts)).toBe(2);
    drafts[reasonKey(reasons[1]!, 1)] = approve;
    expect(canSubmit(reasons, drafts)).toBe(true);
  });

  it("needs a reason code to reject and a note to edit", () => {
    expect(problemOf({ ...EMPTY, decision: "reject" })).toMatch(/reason/);
    expect(problemOf({ ...EMPTY, decision: "reject", rejectReasonCode: "OTHER" })).toMatch(/note/);
    expect(problemOf({ ...EMPTY, decision: "reject", rejectReasonCode: "DOC_EXPIRED" })).toBeNull();
    expect(problemOf({ ...EMPTY, decision: "edit" })).toMatch(/note/);
    expect(problemOf({ ...EMPTY, decision: "edit", note: "Use the passport" })).toBeNull();
  });

  it("is never true for an empty packet (nothing to approve all at once)", () => {
    expect(canSubmit([], {})).toBe(false);
  });

  it("sends one decision per reason in packet order, with the cited requirement", () => {
    const drafts = Object.fromEntries(
      reasons.map((r, i) => [
        reasonKey(r, i),
        i === 2
          ? { ...EMPTY, decision: "reject" as const, rejectReasonCode: "DOC_NOT_ACCEPTED" }
          : approve,
      ]),
    );
    expect(toDecisions(reasons, drafts)).toEqual([
      {
        reason_code: "NAME_MISMATCH",
        requirement_id: "agency.photo_id",
        decision: "approve",
        reject_reason_code: null,
        note: null,
      },
      {
        reason_code: "NAME_MISMATCH",
        requirement_id: null,
        decision: "approve",
        reject_reason_code: null,
        note: null,
      },
      {
        reason_code: "RTW_CHECK_NOT_RECORDED",
        requirement_id: "uk.rtw",
        decision: "reject",
        reject_reason_code: "DOC_NOT_ACCEPTED",
        note: null,
      },
    ]);
  });

  it("records the copilot's suggestion beside each reason, but sends the reviewer's choice", () => {
    const drafts = Object.fromEntries(reasons.map((r, i) => [reasonKey(r, i), approve]));
    const suggestions = new Map([
      [0, { actionId: "0193a1b2-0000-7000-8000-0000000000a5", suggestion: "approve" as const }],
      [2, { actionId: "0193a1b2-0000-7000-8000-0000000000a6", suggestion: "reject" as const }],
    ]);
    const sent = toDecisions(reasons, drafts, suggestions);
    expect(sent.map((d) => d.decision)).toEqual(["approve", "approve", "approve"]);
    expect(sent[0]?.copilot).toEqual({
      action_id: "0193a1b2-0000-7000-8000-0000000000a5",
      suggestion: "approve",
      followed: true,
    });
    expect(sent[1]).not.toHaveProperty("copilot");
    expect(sent[2]?.copilot?.followed).toBe(false);
  });

  it("names citations in plain words", () => {
    expect(citationLabel("rule:lumio.nda")).toEqual({ kind: "rule", label: "Rule lumio.nda" });
    expect(citationLabel("roster:abc:row:24").label).toBe("Roster row 24");
  });
});

describe("extracted fields", () => {
  const extraction = {
    document_id: "d1",
    file_id: "f1",
    pages: [1],
    data: {
      document_type: "nic",
      full_name: {
        value: "Kasun Perera",
        status: "found",
        confidence: 0.96,
        model_confidence: 0.9,
        evidence: {
          source: "file",
          file_id: "f1",
          page: 1,
          quote: "KASUN",
          bbox: [0.1, 0.2, 0.5, 0.3],
        },
      },
      date_of_birth: { value: null, status: "not_found", confidence: 0, model_confidence: 0 },
      address: {
        value: "1 Main St",
        status: "found",
        confidence: 0.6,
        model_confidence: 0.6,
        evidence: {
          source: "file",
          file_id: "f1",
          page: 1,
          quote: "1 Main St",
          bbox: [2, 0, 1, 1],
        },
      },
    },
  } as unknown as Extraction;

  it("lists top-level fields with their evidence box, dropping an invalid box", () => {
    const fields = fieldsOf(extraction);
    expect(fields.map((f) => f.path)).toEqual(["full_name", "date_of_birth", "address"]);
    expect(fields[0]?.bbox).toEqual([0.1, 0.2, 0.5, 0.3]);
    expect(fields[2]?.bbox).toBeNull(); // a field without a usable box opens the page without one
  });

  it("gives confidence badges a tone", () => {
    const [name, dob, address] = fieldsOf(extraction);
    expect([confidenceTone(name!), confidenceTone(dob!), confidenceTone(address!)]).toEqual([
      "success",
      "neutral",
      "danger",
    ]);
    expect(confidenceText(name!)).toBe("96%");
    expect(confidenceText(dob!)).toBe("Not found");
  });
});
