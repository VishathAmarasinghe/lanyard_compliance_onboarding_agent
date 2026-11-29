// Activity rows to the contract (SPEC-29). A card still running past the stall time is shown
// as `stalled`; the row itself stays `running` until it finishes or the sweep closes it.
import type {
  ActivityItemSchema,
  ActivityKind,
  ActivityStage,
  ActivityStatus,
  ActivityStepSchema,
  ActivityStepStatus,
} from "@lanyard/ts-common/contracts";
import type { z } from "zod";

import { traceUrl } from "../cases/mappers.js";
import type { ActivityRow, ActivityStepRow } from "./repository.js";

export type ActivityItem = z.output<typeof ActivityItemSchema>;
export type ActivityStep = z.output<typeof ActivityStepSchema>;

function iso(value: unknown): string | null {
  if (value == null) return null;
  const date = value instanceof Date ? value : new Date(String(value));
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

export function toActivityStep(row: ActivityStepRow, seq: number): ActivityStep {
  return {
    seq,
    stage: row.stage as ActivityStage,
    status: row.status as ActivityStepStatus,
    label: row.label ?? "Step",
    detail: row.detail ?? null,
    started_at: iso(row.started_at) ?? new Date(0).toISOString(),
    finished_at: iso(row.finished_at),
  };
}

export function isStalled(row: ActivityRow, now: Date, stallMinutes: number): boolean {
  if (row.status !== "running") return false;
  const updated = iso(row.updated_at) ?? iso(row.started_at);
  return updated !== null && now.getTime() - Date.parse(updated) > stallMinutes * 60_000;
}

export function toActivityItem(
  row: ActivityRow,
  steps: ActivityStepRow[],
  options: { now: Date; stallMinutes: number; traceUrlTemplate: string },
): ActivityItem {
  const status: ActivityStatus = isStalled(row, options.now, options.stallMinutes)
    ? "stalled"
    : (row.status as ActivityStatus);
  return {
    id: row.id ?? "",
    kind: row.kind as ActivityKind,
    status,
    title: row.title ?? "Activity",
    sender: row.sender ?? null,
    subject: row.subject ?? null,
    file_count: row.file_count ?? null,
    case_id: row.case_id ?? null,
    client_id: row.client_id ?? null,
    client_name: row.client_name ?? null,
    outcome:
      status === "stalled" && !row.outcome ? "Taking longer than expected" : (row.outcome ?? null),
    trace_url: traceUrl(options.traceUrlTemplate, row.trace_id),
    started_at: iso(row.started_at) ?? new Date(0).toISOString(),
    finished_at: iso(row.finished_at),
    updated_at: iso(row.updated_at) ?? iso(row.started_at) ?? new Date(0).toISOString(),
    steps: steps.map((step, index) => toActivityStep(step, index + 1)),
  };
}

/** Steps grouped by card, in the order the query returned them (started_at, id). */
export function stepsByCard(steps: ActivityStepRow[]): Map<string, ActivityStepRow[]> {
  const grouped = new Map<string, ActivityStepRow[]>();
  for (const step of steps) {
    if (!step.activity_id) continue;
    const list = grouped.get(step.activity_id) ?? [];
    list.push(step);
    grouped.set(step.activity_id, list);
  }
  return grouped;
}
