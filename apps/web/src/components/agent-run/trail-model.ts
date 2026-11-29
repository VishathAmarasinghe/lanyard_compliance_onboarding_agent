// The view logic of the case agent's run trail (SPEC-33): events in, display entries out.
// Pure, so the web unit tests can check it without rendering.
import type {
  AgentRunEventSchema,
  AgentRunHeaderSchema,
  GatePayloadSchema,
  ProposalPayloadSchema,
  EndPayloadSchema,
} from "@lanyard/ts-common/contracts";
import type { z } from "zod";

import type { QueueState } from "@/components/ai/queue";

export type AgentRunEvent = z.output<typeof AgentRunEventSchema>;
export type AgentRunHeader = z.output<typeof AgentRunHeaderSchema>;

/** A bold verb per tool, Loopwix's `describeToolCall` map. */
export const TOOL_VERBS: Record<string, string> = {
  list_attachments: "Looking at the files",
  get_client_rules: "Looking at the rules",
  read_document: "Reading",
  check_passport_mrz: "Checking MRZ",
  validate_nic: "Checking the NIC",
  check_dates: "Checking dates",
  compare_names: "Comparing names",
  compare_fields: "Comparing dates of birth",
  check_university: "Checking the university",
  search_policy: "Searching policy",
  find_past_placement: "Looking up past placements",
  resolve_client: "Matching the client",
  resolve_institution: "Matching the university",
  draft_email: "Drafting the request",
  request_human_review: "Asking for review",
  propose_route: "Proposing",
  check_public_holiday: "Checking public holidays",
};

const SETUP_TOOLS = new Set(["list_attachments", "get_client_rules"]);

export function describeTool(event: AgentRunEvent): { verb: string; detail: string } {
  const tool = event.tool ?? "";
  const verb = TOOL_VERBS[tool] ?? (tool ? tool.replaceAll("_", " ") : "Step");
  const label = event.label ?? "";
  let detail = "";
  if (tool === "search_policy" && label.includes(":")) detail = label.slice(label.indexOf(":") + 1);
  else if (tool === "read_document" && label.toLowerCase().startsWith("reading "))
    detail = label.slice("reading ".length);
  return { verb, detail: detail.trim() };
}

export type ToolStep = {
  seq: number;
  verb: string;
  detail: string;
  outcome: AgentRunEvent["outcome"];
  durationMs: number | null;
};

export type TrailEntry =
  | { kind: "plan" | "note"; seq: number; text: string | null }
  | { kind: "thought"; seq: number; text: string | null; streaming: boolean }
  | {
      kind: "steps";
      seq: number;
      title: string;
      steps: ToolStep[];
      running: boolean;
      failed: boolean;
      durationMs: number | null;
    }
  | { kind: "warning"; seq: number; text: string; problems: string[] }
  | { kind: "proposal"; seq: number; proposal: z.output<typeof ProposalPayloadSchema> }
  | { kind: "gate"; seq: number; gate: z.output<typeof GatePayloadSchema> }
  | { kind: "end"; seq: number; end: z.output<typeof EndPayloadSchema> }
  | { kind: "truncated"; seq: number; text: string };

export type ChecklistRow = { requirementId: string; label: string; state: QueueState };

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/** "8 steps at once: Reading 3 documents, Searching policy ×5". */
export function groupTitle(steps: ToolStep[]): string {
  const only = steps.length === 1 ? steps[0] : undefined;
  if (only) return only.detail ? `${only.verb}: ${only.detail}` : only.verb;
  const counts = new Map<string, number>();
  for (const step of steps) counts.set(step.verb, (counts.get(step.verb) ?? 0) + 1);
  const parts = [...counts.entries()].map(([verb, n]) => {
    if (verb === "Reading") return `Reading ${plural(n, "document")}`;
    return n > 1 ? `${verb} ×${n}` : verb;
  });
  return `${steps.length} steps at once: ${parts.join(", ")}`;
}

const ENDINGS: Record<string, string> = {
  budget: "The run used up its budget before it could propose; a person reviews the case.",
  model_refused: "The model declined to check this case; a person reviews it.",
  model_unavailable: "No model was available; the case waits and is tried again.",
  invalid_output: "The run ended without a valid proposal; a person reviews the case.",
};

export function endingText(outcome: string): string | null {
  return ENDINGS[outcome] ?? null;
}

/** Display entries, in order. Tool steps from one model call form one block. */
export function buildTrail(events: AgentRunEvent[], running: boolean): TrailEntry[] {
  const entries: TrailEntry[] = [];
  const sorted = [...events].sort((a, b) => a.seq - b.seq);
  const last = sorted.at(-1);
  let group: { mc: number | null; events: AgentRunEvent[] } | null = null;

  const flush = () => {
    if (!group) return;
    const toolEvents = group.events;
    const first = toolEvents[0];
    if (!first) {
      group = null;
      return;
    }
    const steps = toolEvents.map((e) => ({
      seq: e.seq,
      ...describeTool(e),
      outcome: e.outcome,
      durationMs: e.duration_ms ?? null,
    }));
    const setupOnly = toolEvents.every((e) => SETUP_TOOLS.has(e.tool ?? ""));
    const durations = steps.map((s) => s.durationMs ?? 0);
    // The files and the rules are shown once, even when they came from two model calls.
    const previous = entries.at(-1);
    if (
      setupOnly &&
      previous?.kind === "steps" &&
      previous.title === "Looking at the files and rules"
    ) {
      previous.steps.push(...steps);
      previous.running = previous.running || steps.some((s) => s.outcome === "running");
      previous.failed = previous.failed || steps.some((s) => s.outcome === "failed");
      group = null;
      return;
    }
    entries.push({
      kind: "steps",
      seq: first.seq,
      title: setupOnly ? "Looking at the files and rules" : groupTitle(steps),
      steps,
      running: steps.some((s) => s.outcome === "running"),
      failed: steps.some((s) => s.outcome === "failed"),
      durationMs: durations.length ? Math.max(...durations) : null,
    });
    group = null;
  };

  for (const event of sorted) {
    if (event.kind === "tool") {
      if (group && group.mc === (event.model_call_seq ?? null)) {
        group.events.push(event);
        continue;
      }
      flush();
      group = { mc: event.model_call_seq ?? null, events: [event] };
      continue;
    }
    if (event.kind === "checklist" || event.kind === "start") continue;
    flush();
    switch (event.kind) {
      case "plan":
      case "note":
        entries.push({ kind: event.kind, seq: event.seq, text: event.text ?? null });
        break;
      case "thought":
        entries.push({
          kind: "thought",
          seq: event.seq,
          text: event.text ?? null,
          streaming: running && last?.seq === event.seq,
        });
        break;
      case "rejected":
        entries.push({
          kind: "warning",
          seq: event.seq,
          text: "The proposal cited something this run did not retrieve or check; asked to fix it.",
          problems: event.problems ?? [],
        });
        break;
      case "repair":
        entries.push({
          kind: "warning",
          seq: event.seq,
          text: "Asked the agent to fix its proposal and try again.",
          problems: [],
        });
        break;
      case "proposal":
        if (event.proposal)
          entries.push({ kind: "proposal", seq: event.seq, proposal: event.proposal });
        break;
      case "gate":
        if (event.gate) entries.push({ kind: "gate", seq: event.seq, gate: event.gate });
        break;
      case "end":
        if (event.end) entries.push({ kind: "end", seq: event.seq, end: event.end });
        break;
      case "truncated":
        entries.push({
          kind: "truncated",
          seq: event.seq,
          text: event.label ?? "The rest of the steps are not shown.",
        });
        break;
    }
  }
  flush();
  return entries;
}

const LIVE_STATE: Record<string, QueueState> = {
  not_started: "pending",
  looking: "active",
  evidence_found: "done",
  problem_found: "problem",
};

/** The required items: live states from code, settled by the gate's verdict when it is in. */
export function buildChecklist(events: AgentRunEvent[]): ChecklistRow[] {
  const rows = new Map<string, ChecklistRow>();
  const sorted = [...events].sort((a, b) => a.seq - b.seq);
  for (const event of sorted) {
    if (event.kind === "start") {
      for (const id of event.start?.required_items ?? []) {
        rows.set(id, { requirementId: id, label: id, state: "pending" });
      }
    }
    if (event.kind === "checklist" && event.requirement_id) {
      rows.set(event.requirement_id, {
        requirementId: event.requirement_id,
        label: event.label ?? event.requirement_id,
        state: LIVE_STATE[event.state ?? "not_started"] ?? "pending",
      });
    }
    if (event.kind === "gate" && event.gate) {
      for (const item of event.gate.items ?? []) {
        const row = rows.get(item.requirement_id);
        rows.set(item.requirement_id, {
          requirementId: item.requirement_id,
          label: row?.label ?? item.requirement_id,
          state: item.status === "satisfied" ? "done" : "problem",
        });
      }
    }
  }
  return [...rows.values()];
}

export function checklistSummary(rows: ChecklistRow[]): string {
  const done = rows.filter((r) => r.state === "done").length;
  const problems = rows.filter((r) => r.state === "problem").length;
  const parts = [`✓ ${done} of ${rows.length}`];
  if (problems) parts.push(plural(problems, "problem"));
  return parts.join(" · ");
}

export const ROUTE_LABEL: Record<string, string> = {
  ready: "Ready",
  waiting_on_candidate: "Waiting on candidate",
  needs_review: "Needs review",
  client_signoff: "Client sign-off",
};

export function seconds(ms: number | null | undefined): string {
  if (ms == null) return "";
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}s`;
}
