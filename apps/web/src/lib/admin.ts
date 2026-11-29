// Helpers for the admin screens (SPEC-20).
import type { ClientSettings } from "@lanyard/ts-common/contracts";

import { ApiError } from "@/lib/api/errors";

/** The field problems in an API error, or a single line for any other failure. */
export function problemsOf(error: unknown): { path: string; message: string }[] {
  if (error instanceof ApiError) {
    const errors = error.problem?.errors ?? [];
    if (errors.length) return errors.map((e) => ({ path: e.path, message: e.message }));
    return [{ path: "(request)", message: error.message }];
  }
  return [{ path: "(request)", message: "Something went wrong; try again." }];
}

/** The settings a person edits as numbers on the clients screen, grouped as the form shows them,
 * each with what it means (the info icon next to its label). The texts follow what the workflow
 * does with each value (services/workflow: gate, scheduler timers, review routing). */
export const NUMERIC_SETTINGS = [
  {
    key: "default_confidence_threshold",
    label: "Confidence threshold",
    group: "quality",
    step: 0.01,
    min: 0,
    max: 1,
    help: "How sure the document reader must be about a required field (0 to 1). A field read with less confidence than this is not trusted: the case goes to Needs review with that field named. Higher is stricter. Per-field overrides are in the JSON tab (confidence_thresholds).",
  },
  {
    key: "audit_sample_rate",
    label: "Audit sample rate",
    group: "quality",
    step: 0.01,
    min: 0,
    max: 1,
    help: "The share of cases that pass automatically (Ready) that are also put in front of a person for a spot check, from 0 (none) to 1 (all). 0.1 samples about one Ready case in ten. Sampling never blocks the case.",
  },
  {
    key: "urgent_window_working_days",
    label: "Urgent window",
    unit: "working days",
    group: "timers",
    step: 1,
    min: 0,
    max: 60,
    help: "A case is urgent when the placement starts within this many working days (weekends and public holidays, including Poya days, are skipped). Urgent cases go to the urgent lane, are worked first and show the Urgent badge in the inbox.",
  },
  {
    key: "reminder_interval_working_days",
    label: "Reminder every",
    unit: "working days",
    group: "timers",
    step: 1,
    min: 1,
    max: 30,
    help: "While a case waits on the candidate, a reminder email is drafted this many working days after the last request, and again after each reminder, until the candidate replies or the chase limit is reached.",
  },
  {
    key: "chase_limit",
    label: "Reminders before review",
    unit: "reminders",
    group: "timers",
    step: 1,
    min: 0,
    max: 20,
    help: "How many reminders the candidate gets. When one more would be needed, the case stops waiting and goes to Needs review (reason: chase limit reached) so a person follows up. 0 means no reminders.",
  },
  {
    key: "review_time_limit_hours",
    label: "Review time limit",
    unit: "hours",
    group: "timers",
    step: 1,
    min: 1,
    max: 720,
    help: "How long a case may sit in Needs review before it is escalated one level (to the team lead). The inbox shows the time left, and 'overdue' once it has passed.",
  },
  {
    key: "escalation_working_days_before_start",
    label: "Escalate before start",
    unit: "working days",
    group: "timers",
    step: 1,
    min: 0,
    max: 60,
    help: "If a case is still not Ready this many working days before the placement starts (waiting on the candidate, in review or awaiting sign-off), it is escalated: moved to the urgent lane and announced to the coordinators.",
  },
] as const satisfies readonly {
  key: keyof ClientSettings;
  label: string;
  unit?: string;
  group: "quality" | "timers";
  step: number;
  min: number;
  max: number;
  help: string;
}[];

/** What the other settings on the form mean (the info icons beside them). */
export const SETTING_HELP = {
  automation_enabled:
    "The client's kill switch. Off: nothing is approved automatically; every case of this client goes to Needs review, whatever its checks say. Use it while you investigate a problem.",
  auto_approval_allowed:
    "Whether a case that passes every check may become Ready on its own. Off: such a case still goes to a person (Needs review). A client that requires sign-off cannot allow automatic approval.",
  signoff_required:
    "Whether the client's HR must approve each case. When on, a case that passes every check goes to Client sign-off: HR gets a signed, single-use link by email and approves or rejects there.",
  hr_contact: "The HR address sign-off links and hand-off emails go to.",
  link_ttl_hours:
    "How long a sign-off link stays valid. After that HR must be sent a new one (the case stays in Client sign-off).",
  retention:
    "When this client's candidate documents are deleted: a number of days after the case closes, or after the placement starts. The audit log is always kept.",
  tone: "The tone of emails drafted to candidates: friendly or formal. Every draft still uses the client's own templates.",
  approval_rules:
    "Whether each outbound action runs on its own or waits for a person's approval in Approvals. With no rule, emails need approval and other actions run on their own. A rule for one email purpose wins over the rule for all emails.",
} as const;
export type NumericSettingKey = (typeof NUMERIC_SETTINGS)[number]["key"];

/** Applies an edited number; an empty or non-numeric entry leaves the value unchanged. */
export function withNumber(
  settings: ClientSettings,
  key: NumericSettingKey,
  text: string,
): ClientSettings {
  const value = Number(text);
  if (text.trim() === "" || Number.isNaN(value)) return settings;
  return { ...settings, [key]: value };
}

/** A client id suggested from its name: lowercase letters, digits and dashes, starting with a
 * letter, at most 63 characters (the contract's ClientId). "Acme Retail Ltd" → "acme-retail-ltd". */
export function clientIdFrom(name: string): string {
  const slug = name
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^[^a-z]+/, "")
    .replace(/-+$/, "")
    .slice(0, 63)
    .replace(/-+$/, "");
  return slug === "shared" ? "shared-client" : slug;
}

export const COUNTRY_LABEL: Record<"LK" | "GB", string> = {
  LK: "Sri Lanka",
  GB: "United Kingdom",
};
