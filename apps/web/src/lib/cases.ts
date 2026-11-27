// How a case reads on screen: state names, badge tones and urgency in plain words.
import type { CaseState, CaseSummary } from "@lanyard/ts-common/contracts";

export const STATE_LABEL: Record<CaseState, string> = {
  received: "Received",
  checking: "Checking",
  waiting_on_candidate: "Waiting on candidate",
  needs_review: "Needs review",
  client_signoff: "Client sign-off",
  ready: "Ready",
  closed: "Closed",
};

export type Tone = "neutral" | "info" | "warning" | "danger" | "success";

export const STATE_TONE: Record<CaseState, Tone> = {
  received: "neutral",
  checking: "info",
  waiting_on_candidate: "warning",
  needs_review: "danger",
  client_signoff: "info",
  ready: "success",
  closed: "neutral",
};

export const STATES = Object.keys(STATE_LABEL) as CaseState[];

/** "Starts in 3 working days", "Starts today", "Started 2 working days ago". */
export function startText(workingDays: number | null | undefined): string | null {
  if (workingDays == null) return null;
  if (workingDays === 0) return "Starts today";
  if (workingDays > 0) return `Starts in ${workingDays} working day${workingDays === 1 ? "" : "s"}`;
  const ago = -workingDays;
  return `Started ${ago} working day${ago === 1 ? "" : "s"} ago`;
}

/** "3h left", "45m left", "overdue 2h", or null when there is no review deadline. */
export function timeLeft(dueAt: string | null | undefined, now: Date = new Date()): string | null {
  if (!dueAt) return null;
  const minutes = Math.round((new Date(dueAt).getTime() - now.getTime()) / 60_000);
  const span = (value: number) => {
    const abs = Math.abs(value);
    if (abs >= 48 * 60) return `${Math.round(abs / (24 * 60))}d`;
    if (abs >= 60) return `${Math.round(abs / 60)}h`;
    return `${abs}m`;
  };
  return minutes >= 0 ? `${span(minutes)} left` : `overdue ${span(minutes)}`;
}

export function isOverdue(dueAt: string | null | undefined, now: Date = new Date()): boolean {
  return dueAt != null && new Date(dueAt).getTime() < now.getTime();
}

export function needsPerson(summary: CaseSummary, now: Date = new Date()): boolean {
  return (
    summary.state === "needs_review" ||
    summary.triage === true ||
    (summary.state === "client_signoff" && isOverdue(summary.review_due_at, now))
  );
}

export function clientLabel(clientId: string): string {
  return clientId.charAt(0).toUpperCase() + clientId.slice(1);
}
