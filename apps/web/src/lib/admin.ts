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

/** The settings a person edits as numbers on the clients screen: thresholds and timers. */
export const NUMERIC_SETTINGS = [
  {
    key: "default_confidence_threshold",
    label: "Confidence threshold",
    step: 0.01,
    min: 0,
    max: 1,
  },
  {
    key: "audit_sample_rate",
    label: "Audit sample rate (share of automatic Ready)",
    step: 0.01,
    min: 0,
    max: 1,
  },
  {
    key: "urgent_window_working_days",
    label: "Urgent window (working days)",
    step: 1,
    min: 0,
    max: 60,
  },
  {
    key: "reminder_interval_working_days",
    label: "Reminder every (working days)",
    step: 1,
    min: 1,
    max: 30,
  },
  { key: "chase_limit", label: "Reminders before review", step: 1, min: 0, max: 20 },
  { key: "review_time_limit_hours", label: "Review time limit (hours)", step: 1, min: 1, max: 720 },
  {
    key: "escalation_working_days_before_start",
    label: "Escalate before start (working days)",
    step: 1,
    min: 0,
    max: 60,
  },
] as const satisfies readonly {
  key: keyof ClientSettings;
  label: string;
  step: number;
  min: number;
  max: number;
}[];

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
