// The case copilot's rules for the browser (SPEC-35): which cards start a run, what a decision
// card suggests for the review form, and the fields a person may edit before confirming. The
// API enforces all of it again; these keep the drawer honest about what will happen.
import type {
  CaseAction,
  CaseActionProposal,
  CaseChatConversation,
  CaseChatTurn,
  CaseCitationKind,
  ReasonVerdict,
} from "@lanyard/ts-common/contracts";

/** Cards whose confirmation sends the case back through a run the drawer then follows. */
export const RUN_KINDS = new Set<CaseAction["kind"]>([
  "rescan_case",
  "rescan_document",
  "set_document_type",
  "correct_field",
  "assign_placement",
  "reopen",
  "rtw_check",
]);

export const KIND_LABEL: Record<CaseAction["kind"], string> = {
  rescan_case: "Check again",
  rescan_document: "Read a document again",
  set_document_type: "Name a document",
  correct_field: "Correct a value",
  decide_reason: "Suggested decision",
  ask_for_more: "Ask the candidate",
  withdraw: "Close: withdrawn",
  reject: "Close: rejected",
  assign_placement: "Choose the placement",
  decide_message: "Decide a message",
  rtw_check: "Right-to-work check",
  reopen: "Reopen",
  run_client_action: "Run a hand-off action",
};

export const CITATION_KIND_LABEL: Record<CaseCitationKind, string> = {
  reason: "Reason",
  rule: "Rule",
  policy: "Policy",
  check: "Check",
  document: "Document",
  trail: "Agent step",
  what_if: "What if",
};

export const busy = (turn: CaseChatTurn | undefined) =>
  turn !== undefined && (turn.status === "queued" || turn.status === "running");

export function confirmLabel(action: CaseAction): string {
  switch (action.kind) {
    case "decide_reason":
      return "Use on the review form";
    case "rtw_check":
      return "Record the check";
    default:
      return "Confirm";
  }
}

/** A suggestion the review form shows beside one reason. */
export interface Suggestion {
  actionId: string;
  chatId: string;
  reasonIndex: number;
  reasonCode: string;
  decision: ReasonVerdict;
  rejectReasonCode: string | null;
  note: string | null;
  status: CaseActionProposal["status"];
}

/** The newest live decision card per reason, across the person's conversations on the case. */
export function suggestionsOf(conversations: CaseChatConversation[]): Map<number, Suggestion> {
  const out = new Map<number, Suggestion & { at: string }>();
  for (const chat of conversations) {
    for (const turn of chat.turns) {
      for (const card of turn.actions ?? []) {
        const action = card.action;
        if (action.kind !== "decide_reason") continue;
        if (card.status !== "proposed" && card.status !== "applied") continue;
        const seen = out.get(action.reason_index);
        if (seen && seen.at >= card.created_at) continue;
        out.set(action.reason_index, {
          actionId: card.action_id,
          chatId: chat.conversation_id,
          reasonIndex: action.reason_index,
          reasonCode: action.reason_code,
          decision: action.decision,
          rejectReasonCode: action.reject_reason_code ?? null,
          note: action.note ?? null,
          status: card.status,
          at: card.created_at,
        });
      }
    }
  }
  return new Map([...out].map(([k, { at: _at, ...s }]) => [k, s]));
}

/** The text fields a person may change on a card, by kind (the API allows only these). */
export function editableText(
  action: CaseAction,
): { key: string; label: string; multiline: boolean; value: string }[] {
  switch (action.kind) {
    case "correct_field":
      return [
        {
          key: "new_value",
          label: "New value",
          multiline: false,
          value: String(action.correction.new_value ?? ""),
        },
        {
          key: "reason",
          label: "Reason (kept in the audit log)",
          multiline: true,
          value: action.correction.reason,
        },
      ];
    case "ask_for_more":
    case "withdraw":
    case "reject":
      return [{ key: "note", label: "Note", multiline: true, value: action.note ?? "" }];
    case "reopen":
    case "rescan_case":
    case "rescan_document":
      return [
        {
          key: "reason",
          label: "Reason (kept in the audit log)",
          multiline: true,
          value: action.reason,
        },
      ];
    case "decide_message":
      if (action.decision.decision === "edit") {
        return [
          {
            key: "subject",
            label: "Subject",
            multiline: false,
            value: action.decision.edited_email?.subject ?? "",
          },
          {
            key: "body_text",
            label: "Email",
            multiline: true,
            value: action.decision.edited_email?.body_text ?? "",
          },
        ];
      }
      return [{ key: "note", label: "Note", multiline: true, value: action.decision.note ?? "" }];
    default:
      return [];
  }
}

/** The card with the person's edits applied, or null when a required field is empty. */
export function withEdits(action: CaseAction, edits: Record<string, string>): CaseAction | null {
  const value = (key: string, fallback: string) => (key in edits ? edits[key]!.trim() : fallback);
  switch (action.kind) {
    case "correct_field": {
      const newValue = value("new_value", String(action.correction.new_value ?? ""));
      const reason = value("reason", action.correction.reason);
      if (!newValue || !reason) return null;
      return { ...action, correction: { ...action.correction, new_value: newValue, reason } };
    }
    case "ask_for_more":
    case "withdraw":
    case "reject":
      return { ...action, note: value("note", action.note ?? "") || null };
    case "reopen":
    case "rescan_case":
    case "rescan_document": {
      const reason = value("reason", action.reason);
      return reason ? { ...action, reason } : null;
    }
    case "decide_message": {
      if (action.decision.decision === "edit") {
        const subject = value("subject", action.decision.edited_email?.subject ?? "");
        const body = value("body_text", action.decision.edited_email?.body_text ?? "");
        if (!subject || !body) return null;
        return {
          ...action,
          decision: { ...action.decision, edited_email: { subject, body_text: body } },
        };
      }
      return {
        ...action,
        decision: { ...action.decision, note: value("note", action.decision.note ?? "") || null },
      };
    }
    default:
      return action;
  }
}

/** The answer as plain text: markdown emphasis and table pipes a model slipped in are
 * dropped (the prompt asks for plain sentences and "- " lists). */
export function plainAnswer(text: string): string {
  return text
    .replace(/\*\*|__/g, "")
    .split("\n")
    .filter((line) => !/^\s*\|?\s*:?-{3,}/.test(line))
    .map((line) =>
      line
        .replace(/^\s*\|\s*/, "")
        .replace(/\s*\|\s*$/, "")
        .replace(/\s+\|\s+/g, " · "),
    )
    .join("\n");
}

/** One block of an answer: a paragraph, or a bulleted or numbered list. */
export type AnswerBlock =
  | { kind: "paragraph"; text: string }
  | { kind: "bullets"; items: string[] }
  | { kind: "numbers"; items: string[] };

const BULLET = /^\s*[-*•]\s+/;
const NUMBER = /^\s*\d{1,2}[.)]\s+/;

/** The answer as blocks: consecutive "- " (or "* ", "• ") lines become one bulleted list,
 * consecutive "1. " lines one numbered list, and anything else a paragraph. */
export function answerBlocks(text: string): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  for (const raw of plainAnswer(text).split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const kind = BULLET.test(line) ? "bullets" : NUMBER.test(line) ? "numbers" : "paragraph";
    const last = blocks.at(-1);
    if (kind === "paragraph") {
      blocks.push({ kind, text: line });
    } else {
      const item = line.replace(kind === "bullets" ? BULLET : NUMBER, "");
      if (last && last.kind === kind) last.items.push(item);
      else blocks.push({ kind, items: [item] });
    }
  }
  return blocks;
}
