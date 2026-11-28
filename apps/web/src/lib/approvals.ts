// The approvals queue's rules (SPEC-17 commit 4, R17-4; SPEC-16 R16-4).
//
// Batch approval is for drafted candidate requests rendered from a template only. Sign-off
// requests and writes to a client's system always need their own decision, and every selected
// item must have had its preview on screen before the batch button enables. This is an action
// queue; the review screen still has no approve-all.
import type { ApprovalSummary, EmailPurpose } from "@lanyard/ts-common/contracts";

/** Purposes that are never batch-approved, whatever the API marks as batchable. */
const NEVER_BATCHED: ReadonlySet<EmailPurpose> = new Set(["signoff_request", "client_handoff"]);

export const PURPOSE_LABEL: Record<EmailPurpose, string> = {
  candidate_request: "Document request",
  reminder: "Reminder",
  resend_request: "Resend request",
  welcome: "Welcome",
  signoff_request: "Client sign-off request",
  client_handoff: "Client hand-off",
};

export const ACTION_LABEL: Record<ApprovalSummary["action_type"], string> = {
  save_record: "Save the record",
  send_email: "Send an email",
  notify_slack: "Slack message",
  append_sheet_row: "Add a sheet row",
  update_client_system: "Write to the client's system",
};

/** Reason codes for rejecting an outbound action (upper-snake, contract format). */
export const APPROVAL_REJECT_CODES: { code: string; label: string }[] = [
  { code: "WRONG_RECIPIENT", label: "Wrong recipient" },
  { code: "WRONG_CONTENT", label: "The content is wrong" },
  { code: "NOT_NEEDED", label: "Not needed any more" },
  { code: "DUPLICATE_ACTION", label: "Already done another way" },
  { code: "OTHER", label: "Other (explain in the note)" },
];

/** True when the item may join a batch approval. */
export function selectable(item: ApprovalSummary): boolean {
  return (
    item.status === "pending" &&
    item.action_type === "send_email" &&
    item.templated === true &&
    item.batchable === true &&
    item.preview !== null &&
    item.preview !== undefined &&
    (item.email_purpose === null ||
      item.email_purpose === undefined ||
      !NEVER_BATCHED.has(item.email_purpose))
  );
}

/** The batch may be sent once something is selected, every selected item may be batched, and
 * every selected preview has been shown. */
export function canBatch(
  items: readonly ApprovalSummary[],
  selected: ReadonlySet<string>,
  previewed: ReadonlySet<string>,
): boolean {
  if (selected.size === 0) return false;
  const byId = new Map(items.map((item) => [item.approval_id, item]));
  for (const id of selected) {
    const item = byId.get(id);
    if (!item || !selectable(item) || !previewed.has(id)) return false;
  }
  return true;
}

/** Drops selections that left the queue or can no longer be batched (after a refresh). */
export function pruneSelection(
  items: readonly ApprovalSummary[],
  selected: ReadonlySet<string>,
): Set<string> {
  const ok = new Set(items.filter(selectable).map((item) => item.approval_id));
  return new Set([...selected].filter((id) => ok.has(id)));
}

export interface ApprovalFilters {
  clientId: string | null;
  purpose: EmailPurpose | null;
}

/** Distinct clients in the queue, for the filter (coordinators cannot list clients). */
export function clientsIn(items: readonly ApprovalSummary[]): string[] {
  return [...new Set(items.map((item) => item.client_id).filter((c): c is string => !!c))].sort();
}

/** Problems with a single decision before it is sent; null when it can be sent. */
export function decisionProblem(
  decision: "approve" | "edit" | "reject",
  draft: { subject: string; body: string; rejectCode: string; note: string },
): string | null {
  if (decision === "edit") {
    if (!draft.subject.trim()) return "The subject cannot be empty";
    if (!draft.body.trim()) return "The email body cannot be empty";
  }
  if (decision === "reject") {
    if (!draft.rejectCode) return "A rejection needs a reason";
    if (draft.rejectCode === "OTHER" && !draft.note.trim())
      return "Explain the rejection in the note";
  }
  return null;
}
