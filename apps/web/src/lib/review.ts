// The review screen's rules (SPEC-17 commit 3; architecture section 15, ASI09).
//
// The screen is a security control against rubber-stamping: each reason in the packet gets its
// own decision, a rejection needs a reason code, an edit needs a note, and the submit button
// stays disabled until every reason is decided. There is no "approve all".
import type { Reason, ReasonDecision, ReasonVerdict } from "@lanyard/ts-common/contracts";

export interface DraftDecision {
  decision: ReasonVerdict | null;
  rejectReasonCode: string;
  note: string;
}

export const EMPTY: DraftDecision = { decision: null, rejectReasonCode: "", note: "" };

/** Reason codes a reviewer may give for rejecting an item (upper-snake, contract format). */
export const REJECT_CODES: { code: string; label: string }[] = [
  { code: "DOC_NOT_ACCEPTED", label: "Document not accepted for this item" },
  { code: "DOC_EXPIRED", label: "Document expired" },
  { code: "DOC_ILLEGIBLE", label: "Not legible" },
  { code: "NAME_MISMATCH", label: "Name does not match" },
  { code: "DOB_MISMATCH", label: "Date of birth does not match" },
  { code: "WRONG_PERSON", label: "Another person's document" },
  { code: "SUSPECTED_TAMPERING", label: "Suspected tampering" },
  { code: "OTHER", label: "Other (explain in the note)" },
];

/** Keys reasons by position: a packet can hold the same code twice. */
export function reasonKey(reason: Reason, index: number): string {
  return `${index}:${reason.code}`;
}

export function problemOf(draft: DraftDecision | undefined): string | null {
  if (!draft?.decision) return "Choose approve, edit or reject";
  if (draft.decision === "reject" && !draft.rejectReasonCode) return "A rejection needs a reason";
  if (draft.decision === "reject" && draft.rejectReasonCode === "OTHER" && !draft.note.trim()) {
    return "Explain the rejection in the note";
  }
  if (draft.decision === "edit" && !draft.note.trim()) return "Say what to change in the note";
  return null;
}

/** True only when every reason has a complete decision. */
export function canSubmit(reasons: Reason[], drafts: Record<string, DraftDecision>): boolean {
  return (
    reasons.length > 0 &&
    reasons.every((reason, i) => problemOf(drafts[reasonKey(reason, i)]) === null)
  );
}

export function decided(reasons: Reason[], drafts: Record<string, DraftDecision>): number {
  return reasons.filter((reason, i) => problemOf(drafts[reasonKey(reason, i)]) === null).length;
}

/** The API body: one decision per reason, in packet order. */
export function toDecisions(
  reasons: Reason[],
  drafts: Record<string, DraftDecision>,
): ReasonDecision[] {
  return reasons.map((reason, i) => {
    const draft = drafts[reasonKey(reason, i)] ?? EMPTY;
    return {
      reason_code: reason.code,
      requirement_id: requirementOf(reason),
      decision: draft.decision ?? "approve",
      reject_reason_code: draft.decision === "reject" ? draft.rejectReasonCode || null : null,
      note: draft.note.trim() || null,
    };
  });
}

/** The required item a reason cites (`rule:<requirement>`), when it cites one. */
export function requirementOf(reason: Reason): string | null {
  const cited = reason.citations.find((c) => c.startsWith("rule:"));
  return cited ? cited.slice("rule:".length) : null;
}

/** What a citation points at, in words a coordinator reads. */
export function citationLabel(citation: string): { kind: string; label: string } {
  const [kind, ...rest] = citation.split(":");
  const value = rest.join(":");
  switch (kind) {
    case "rule":
      return { kind: "rule", label: `Rule ${value}` };
    case "policy":
    case "chunk":
      return { kind: "policy", label: `Policy ${value}` };
    case "document":
      return { kind: "document", label: "Document" };
    case "check":
      return { kind: "check", label: `Check ${value}` };
    case "scan":
      return { kind: "scan", label: "Scan result" };
    case "agent_run":
      return { kind: "run", label: "Agent run" };
    case "roster":
      return { kind: "roster", label: `Roster row ${value.split(":").at(-1) ?? ""}` };
    default:
      return { kind: kind ?? "other", label: citation };
  }
}

/** Reason codes that mean the system, not the documents, needs attention. */
export const SYSTEM_CODES = new Set([
  "DEGRADED_RUN",
  "TOOL_OUTAGE",
  "BUDGET",
  "MODEL_REFUSED",
  "INVALID_OUTPUT",
  "CLIENT_SYSTEM_FAILED",
]);
