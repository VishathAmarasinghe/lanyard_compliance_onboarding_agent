import type { MailboxConnectionView } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { actionsFor, outcomeOf, warningsFor } from "./mailbox";

const base: MailboxConnectionView = {
  status: "not_connected",
  email_address: null,
  can_read: false,
  can_send: false,
  connected_at: null,
  connected_by: null,
  last_checked_at: null,
  last_error: null,
  watch_expires_at: null,
  intake_mode: "push",
  oauth_configured: true,
};
const connected: MailboxConnectionView = {
  ...base,
  status: "connected",
  email_address: "compliance@talentbridge.example.test",
  can_read: true,
  can_send: true,
  connected_at: "2026-11-29T08:00:00.000Z",
  watch_expires_at: "2026-12-06T08:00:00.000Z",
};

describe("the Email page (SPEC-28)", () => {
  it("offers Connect only when nothing is connected and Google sign-in is set up", () => {
    expect(actionsFor(base)).toEqual({
      connect: true,
      reconnect: false,
      check: false,
      disconnect: false,
    });
    expect(actionsFor({ ...base, oauth_configured: false }).connect).toBe(false);
    expect(actionsFor(connected)).toEqual({
      connect: false,
      reconnect: true,
      check: true,
      disconnect: true,
    });
    // A server without Google sign-in can still forget a stored mailbox.
    expect(actionsFor({ ...connected, oauth_configured: false })).toMatchObject({
      reconnect: false,
      disconnect: true,
    });
  });

  it("warns when the mailbox cannot send, is not watched, or the server is in test mode", () => {
    expect(warningsFor(connected)).toEqual([]);
    expect(warningsFor({ ...connected, can_send: false })[0]).toMatch(/not allowed to send/);
    expect(warningsFor({ ...connected, watch_expires_at: null })[0]).toMatch(/not notifying/);
    expect(warningsFor({ ...connected, intake_mode: "test" })[0]).toMatch(/test mode/);
    expect(warningsFor(base)).toEqual([]);
  });

  it("reads only the callback outcomes it knows", () => {
    expect(outcomeOf("connected")).toBe("connected");
    expect(outcomeOf("missing_read_scope")).toBe("missing_read_scope");
    expect(outcomeOf("<script>")).toBeNull();
    expect(outcomeOf("toString")).toBeNull();
    expect(outcomeOf(undefined)).toBeNull();
  });
});
