import type { CaseAction, CaseChatConversation } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import {
  answerBlocks,
  confirmLabel,
  editableText,
  plainAnswer,
  RUN_KINDS,
  suggestionsOf,
  withEdits,
} from "./model";

const AT = "2026-12-02T09:00:00Z";
const LATER = "2026-12-02T09:05:00Z";

function card(id: string, action: CaseAction, status = "proposed", created = AT) {
  return {
    action_id: id,
    turn_id: "0193a1b2-0000-7000-8000-0000000000c2",
    action,
    summary: "A card",
    effects: [],
    citations: [],
    status,
    case_version: 7,
    expires_at: LATER,
    created_at: created,
  } as const;
}

function chat(actions: ReturnType<typeof card>[]): CaseChatConversation {
  return {
    conversation_id: "0193a1b2-0000-7000-8000-0000000000c1",
    case_id: "TB-2026-0142",
    turns: [
      {
        turn_id: "0193a1b2-0000-7000-8000-0000000000c2",
        question: "What should I do with reason 2?",
        status: "answered",
        created_at: AT,
        actions: actions as unknown as CaseChatConversation["turns"][number]["actions"],
      },
    ],
  };
}

const decide = (index: number, decision: "approve" | "reject"): CaseAction => ({
  kind: "decide_reason",
  reason_code: "POLICE_CLEARANCE_TOO_OLD",
  reason_index: index,
  decision,
  reject_reason_code: decision === "reject" ? "DOC_EXPIRED" : null,
  note: null,
});

describe("the copilot's suggestions on the review form", () => {
  it("keeps the newest live decision card per reason", () => {
    const found = suggestionsOf([
      chat([
        card("a1", decide(1, "approve")),
        card("a2", decide(1, "reject"), "proposed", LATER),
        card("a3", decide(0, "approve"), "cancelled"),
      ]),
    ]);
    expect([...found.keys()]).toEqual([1]);
    expect(found.get(1)?.decision).toBe("reject");
    expect(found.get(1)?.actionId).toBe("a2");
  });

  it("never treats a cancelled or stale card as a suggestion", () => {
    expect(suggestionsOf([chat([card("a1", decide(0, "approve"), "stale")])]).size).toBe(0);
  });

  it("labels a decision card as filling the form, never as deciding", () => {
    expect(confirmLabel(decide(0, "approve"))).toBe("Use on the review form");
    expect(RUN_KINDS.has("decide_reason")).toBe(false);
    expect(RUN_KINDS.has("rescan_document")).toBe(true);
  });
});

describe("editing a card before confirming", () => {
  const correction: CaseAction = {
    kind: "correct_field",
    correction: {
      document_id: "0193a1b2-0000-7000-8000-0000000000d1",
      field_path: "expiry_date",
      new_value: "2031-04-30",
      reason: "The reader dropped a digit.",
    },
  };

  it("offers only the person's own fields", () => {
    expect(editableText(correction).map((f) => f.key)).toEqual(["new_value", "reason"]);
    expect(editableText({ kind: "rtw_check" })).toEqual([]);
  });

  it("applies edits and refuses an empty required field", () => {
    const edited = withEdits(correction, { new_value: "2031-04-03" });
    expect(edited?.kind === "correct_field" && edited.correction.new_value).toBe("2031-04-03");
    expect(withEdits(correction, { reason: "  " })).toBeNull();
  });
});

describe("an answer shown as plain text", () => {
  it("drops bold and turns a table a model slipped in into readable lines", () => {
    const shown = plainAnswer(
      "**Main change** [1].\n| Item | Before | After |\n| --- | --- | --- |\n| Emergency contact | complete [2] | missing [3] |",
    );
    expect(shown).toBe(
      "Main change [1].\nItem · Before · After\nEmergency contact · complete [2] · missing [3]",
    );
  });
});

describe("an answer's lists", () => {
  it("turns consecutive '- ' lines into one bulleted list and keeps paragraphs apart", () => {
    expect(
      answerBlocks(
        "The clearance is too old [1].\n- Issued 1 December 2025 [2].\n- The start is 1 March 2027 [3].\nA person decides [4].",
      ),
    ).toEqual([
      { kind: "paragraph", text: "The clearance is too old [1]." },
      { kind: "bullets", items: ["Issued 1 December 2025 [2].", "The start is 1 March 2027 [3]."] },
      { kind: "paragraph", text: "A person decides [4]." },
    ]);
  });

  it("reads '* ' and '• ' as bullets and '1. ' as a numbered list", () => {
    expect(answerBlocks("* one [1].\n• two [2].")).toEqual([
      { kind: "bullets", items: ["one [1].", "two [2]."] },
    ]);
    expect(answerBlocks("1. First [1].\n2) Second [2].")).toEqual([
      { kind: "numbers", items: ["First [1].", "Second [2]."] },
    ]);
  });

  it("never mistakes a negative number or a dash inside a sentence for a bullet", () => {
    expect(answerBlocks("Balance -5 is shown [1].")).toEqual([
      { kind: "paragraph", text: "Balance -5 is shown [1]." },
    ]);
  });
});
