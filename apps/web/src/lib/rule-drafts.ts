// Rule drafts from a client's policy (SPEC-36): labels and the pure pieces of the Drafts panel.
//
// A draft proposes the client's layer: its drafted requirements and the client's own items in
// force that the policy does not mention (kept, never removed silently). "Open in form" loads
// exactly that list into the ordinary rules form; saving it is the person's approval.
import type {
  BacktestOutcome,
  BoundaryRow,
  DraftRequirement,
  Requirement,
  RequirementChange,
  RuleDraftStatus,
  RuleDraftView,
  RuleSetProvenance,
} from "@lanyard/ts-common/contracts";

import type { Tone } from "@/lib/cases";

export const DRAFT_STATUS: Record<RuleDraftStatus, { label: string; tone: Tone }> = {
  drafting: { label: "Drafting", tone: "info" },
  ready: { label: "Ready to review", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
  discarded: { label: "Discarded", tone: "neutral" },
  saved: { label: "Saved", tone: "neutral" },
};

export const CHANGE: Record<RequirementChange, { label: string; tone: Tone }> = {
  added: { label: "Added", tone: "success" },
  tightens: { label: "Tightens inherited", tone: "info" },
  changed: { label: "Changed", tone: "warning" },
  unchanged: { label: "Unchanged", tone: "neutral" },
  kept: { label: "Kept", tone: "neutral" },
  repeats: { label: "Already inherited", tone: "neutral" },
};

export const OUTCOME: Record<BacktestOutcome, { label: string; tone: Tone }> = {
  satisfied: { label: "Satisfied", tone: "success" },
  not_accepted: { label: "Not accepted", tone: "danger" },
  missing: { label: "Missing", tone: "warning" },
  pending: { label: "Pending", tone: "info" },
  uncertain: { label: "Needs a person", tone: "warning" },
  not_required: { label: "Not required", tone: "neutral" },
};

const FIELD: Record<string, string> = {
  title: "Title",
  document_type: "Document",
  "conditions.accepted_types": "Accepted types",
  contract_types: "Contract types",
  "conditions.max_age_days": "Maximum age (days)",
  "conditions.pending_allowed_until_day": "May arrive by day",
  required_checks: "Checks",
  coordinator_verification: "Coordinator verifies",
};

export const fieldLabel = (field: string): string => FIELD[field] ?? field.replaceAll("_", " ");

/** "3 months → 90 days" for each period the code converted. */
export function conversions(draft: DraftRequirement): string[] {
  return (draft.conversions ?? []).map((c) =>
    /\bdays?$/i.test(c.phrase) || /^day\s/i.test(c.phrase)
      ? c.phrase
      : `${c.phrase} → ${c.days} days`,
  );
}

/** The client layer the draft proposes: its requirements, then the client's own kept ones. */
export function formRequirements(
  view: RuleDraftView,
  clientLatest: Requirement[] | undefined,
): Requirement[] {
  const drafted = (view.draft?.requirements ?? []).map((d) => d.requirement);
  const ids = new Set(drafted.map((r) => r.requirement_id));
  return [...drafted, ...(clientLatest ?? []).filter((r) => !ids.has(r.requirement_id))];
}

/** The boundary rows grouped by requirement, in the draft's order, failing ones first. */
export function boundaryGroups(rows: BoundaryRow[]): { id: string; rows: BoundaryRow[] }[] {
  const groups = new Map<string, BoundaryRow[]>();
  for (const row of rows)
    groups.set(row.requirement_id, [...(groups.get(row.requirement_id) ?? []), row]);
  return [...groups.entries()]
    .map(([id, list]) => ({ id, rows: list }))
    .sort((a, b) => Number(a.rows.every((r) => r.passed)) - Number(b.rows.every((r) => r.passed)));
}

/** "Drafted from Harbour policy 2.0, saved by Anjali" for a version saved from a draft. */
export function provenanceText(p: RuleSetProvenance): string {
  const docs = (p.documents ?? []).map((d) => `${d.title} ${d.version}`).join(", ");
  return [
    docs ? `Drafted from ${docs}` : "Drafted from policy",
    p.saved_by_name ? `saved by ${p.saved_by_name}` : null,
  ]
    .filter(Boolean)
    .join(", ");
}

/** A draft is still being made (poll and show the live trail). */
export const isLive = (status: RuleDraftStatus | undefined): boolean => status === "drafting";

/** One line about the replay for people. */
export function replaySummary(view: RuleDraftView): string | null {
  const replay = view.backtest?.replay;
  if (!replay) return null;
  const cases = new Set((replay.changes ?? []).map((c) => c.case_id)).size;
  if (!replay.cases_checked) return replay.note ?? "No past cases to replay.";
  return `${replay.cases_checked} past case${replay.cases_checked === 1 ? "" : "s"} re-checked: ${
    cases ? `${cases} would change` : "none would change"
  }.`;
}
