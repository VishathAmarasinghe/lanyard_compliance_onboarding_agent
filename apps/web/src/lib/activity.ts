// The live activity board's view logic (SPEC-29), kept apart from React so it is unit-tested:
// labels and tones for each kind and status, durations, and what a card says at a glance.
import type {
  ActivityItem,
  ActivityKind,
  ActivityStatus,
  ActivityStep,
  ActivityStepStatus,
} from "@lanyard/ts-common/contracts";

import type { Tone } from "@/lib/cases";

export const KIND_LABEL: Record<ActivityKind, string> = {
  email: "Email",
  upload: "Upload",
  timer: "Timer",
  recheck: "Re-check",
  send: "Outbound",
};

export const STATUS_LABEL: Record<ActivityStatus, string> = {
  running: "In progress",
  done: "Done",
  not_accepted: "Not accepted",
  failed: "Failed",
  stalled: "Stalled",
};

export const STATUS_TONE: Record<ActivityStatus, Tone> = {
  running: "info",
  done: "success",
  not_accepted: "warning",
  failed: "danger",
  stalled: "warning",
};

export const STEP_TONE: Record<ActivityStepStatus, Tone> = {
  running: "info",
  done: "success",
  warning: "warning",
  failed: "danger",
};

/** A duration as people say it: "0.4s", "6s", "2m 10s", "1h 5m". */
export function duration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "";
  if (ms < 1000) return `${(ms / 1000).toFixed(1)}s`;
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return seconds % 60 ? `${minutes}m ${seconds % 60}s` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return minutes % 60 ? `${hours}h ${minutes % 60}m` : `${hours}h`;
}

/** How long something took, or has been running until `now`. */
export function elapsed(start: string, end: string | null | undefined, now: Date): string {
  const from = Date.parse(start);
  const to = end ? Date.parse(end) : now.getTime();
  return Number.isNaN(from) || Number.isNaN(to) ? "" : duration(Math.max(0, to - from));
}

export function clockTime(value: string): string {
  return new Date(value).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** The step a running card is on: the last one still running, else the last one. */
export function currentStep(item: ActivityItem): ActivityStep | null {
  const steps = item.steps ?? [];
  for (let index = steps.length - 1; index >= 0; index -= 1) {
    const step = steps[index];
    if (step?.status === "running") return step;
  }
  return steps.at(-1) ?? null;
}

/** One line for a card: where it is now, or how it ended. */
export function headline(item: ActivityItem): string {
  if (item.status !== "running" && item.status !== "stalled") {
    return item.outcome ?? STATUS_LABEL[item.status];
  }
  const step = currentStep(item);
  if (!step) return "Starting";
  return step.status === "running" ? `${step.label}…` : step.label;
}

/** What the card is about: the subject for an email, otherwise the title. */
export function subjectOf(item: ActivityItem): string {
  return item.kind === "email" ? (item.subject ?? item.title ?? "(no subject)") : item.title;
}

/** When a finished card leaves the board, e.g. "leaves in 2h 40m". */
export function leavesIn(item: ActivityItem, retentionHours: number, now: Date): string | null {
  if (!item.finished_at) return null;
  const left = Date.parse(item.finished_at) + retentionHours * 3_600_000 - now.getTime();
  if (left <= 0) return "leaving now";
  return `leaves in ${duration(Math.ceil(left / 60_000) * 60_000)}`;
}

export function fileText(count: number | null | undefined): string | null {
  if (count == null) return null;
  return count === 0 ? "no files" : `${count} file${count === 1 ? "" : "s"}`;
}

/** Counts for the page header. */
export function tally(items: ActivityItem[]): Record<ActivityStatus, number> {
  const counts: Record<ActivityStatus, number> = {
    running: 0,
    done: 0,
    not_accepted: 0,
    failed: 0,
    stalled: 0,
  };
  for (const item of items) counts[item.status] += 1;
  return counts;
}
