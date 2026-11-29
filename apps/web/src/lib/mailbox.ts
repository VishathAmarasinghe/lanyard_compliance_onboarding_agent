// Settings → Email (SPEC-28): what the page says about the mailbox and Google's redirect.
// Pure functions, so the wording and the button rules are unit tested.
import type { MailboxConnectionView } from "@lanyard/ts-common/contracts";

import type { Tone } from "@/lib/cases";

/** Every `?mailbox=` outcome the API's OAuth callback can redirect with. */
export const OUTCOMES = {
  connected: { tone: "success", text: "Mailbox connected. New email reaches Lanyard from now on." },
  denied: {
    tone: "warning",
    text: "Google access was not approved, so nothing changed.",
  },
  invalid_state: {
    tone: "danger",
    text: "That sign-in link expired or was not started from this session. Start again with Connect.",
  },
  missing_read_scope: {
    tone: "danger",
    text: "Lanyard needs permission to read email. Connect again and leave “Read your email” ticked.",
  },
  no_refresh_token: {
    tone: "danger",
    text: "Google did not grant lasting access. Remove Lanyard under your Google account's third-party access, then connect again.",
  },
  failed: {
    tone: "danger",
    text: "Google could not be reached to finish connecting. Try again in a minute.",
  },
} as const satisfies Record<string, { tone: "success" | "warning" | "danger"; text: string }>;

export type Outcome = keyof typeof OUTCOMES;

export function outcomeOf(value: string | null | undefined): Outcome | null {
  return value && Object.hasOwn(OUTCOMES, value) ? (value as Outcome) : null;
}

export const STATUS: Record<MailboxConnectionView["status"], { label: string; tone: Tone }> = {
  connected: { label: "Connected", tone: "success" },
  needs_reconnect: { label: "Needs reconnecting", tone: "danger" },
  not_connected: { label: "Not connected", tone: "neutral" },
};

export const INTAKE: Record<MailboxConnectionView["intake_mode"], string> = {
  push: "Gmail notifies Lanyard as each email arrives (push).",
  pull: "Lanyard checks for new email every few seconds (pull).",
  test: "Test mode: email arrives only through the signed test webhook, not from the mailbox.",
};

/** Which buttons the page offers for this state. */
export function actionsFor(view: MailboxConnectionView) {
  const live = view.status !== "not_connected";
  return {
    connect: view.oauth_configured && !live,
    reconnect: view.oauth_configured && live,
    check: view.oauth_configured && live,
    disconnect: live,
  };
}

/** Plain-language warnings beside the status. */
export function warningsFor(view: MailboxConnectionView): string[] {
  const warnings: string[] = [];
  if (view.status === "connected" && !view.can_send) {
    warnings.push(
      "Lanyard can read this mailbox but was not allowed to send from it, so replies to candidates are held. Reconnect and allow sending.",
    );
  }
  if (view.status !== "not_connected" && view.intake_mode !== "test" && !view.watch_expires_at) {
    warnings.push(
      "Gmail is not notifying Lanyard yet. It retries daily; Check connection shows the latest state.",
    );
  }
  if (view.status !== "not_connected" && view.intake_mode === "test") {
    warnings.push(
      "This server runs email in test mode, so the connected mailbox is not read. The operator sets EMAIL_MODE to push.",
    );
  }
  return warnings;
}
