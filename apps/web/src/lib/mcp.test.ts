// The MCP screens' rules (SPEC-32): sign-in input, approval defaults and the Read tick, the
// "Approve suggestions" set, the Tools page's server switch and the token setup lines.
import type { McpTool } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import {
  approvable,
  approveItem,
  authInput,
  builtinGroup,
  draftFor,
  EMPTY_SIGN_IN,
  needsReadTick,
  serverSwitch,
  signInMessage,
  snippets,
  suggestedReady,
} from "./mcp";

const SHA = "a".repeat(64);

function tool(overrides: Partial<McpTool> = {}): McpTool {
  return {
    tool_id: "0192a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a60",
    connection_id: "0192a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
    name: "lookup_licence",
    contract: {
      title: null,
      description: "Looks up a licence.",
      input_schema_json: "{}",
      output_schema_json: null,
    },
    contract_sha256: SHA,
    state: "pending",
    review_status: "done",
    review_error: null,
    suggestion: null,
    approval: null,
    approved_contract: null,
    first_seen_at: "2026-12-05T09:00:00Z",
    last_seen_at: "2026-12-05T09:00:00Z",
    ...overrides,
  };
}

const suggestion = (kind: "read" | "write", checkThis = false) => ({
  summary: "Looks up a licence.",
  kind,
  ai_kind: kind,
  confidence: "high" as const,
  reason: "It only reads.",
  group: "checks" as const,
  check_this: checkThis,
  reviewed_at: "2026-12-05T09:00:00Z",
  for_sha256: SHA,
});

describe("authInput", () => {
  it("sends an empty secret as null, so an edit keeps the stored one", () => {
    expect(authInput({ ...EMPTY_SIGN_IN, kind: "bearer", token: "  " })).toEqual({
      kind: "bearer",
      token: null,
    });
  });
  it("drops header rows without a name", () => {
    const input = authInput({
      ...EMPTY_SIGN_IN,
      kind: "headers",
      headers: [
        { name: "X-Tenant", value: "abc" },
        { name: " ", value: "ignored" },
      ],
    });
    expect(input).toEqual({ kind: "headers", headers: [{ name: "X-Tenant", value: "abc" }] });
  });
  it("defaults the API key header", () => {
    expect(authInput({ ...EMPTY_SIGN_IN, kind: "api_key", header: "", value: "k" })).toMatchObject({
      header: "X-API-Key",
      value: "k",
    });
  });
});

describe("approval", () => {
  it("starts from the suggestion, and Write without one", () => {
    expect(draftFor(tool()).kind).toBe("write");
    expect(draftFor(tool({ suggestion: suggestion("read") })).kind).toBe("read");
  });
  it("needs the tick to approve Read when the review did not suggest Read", () => {
    const writeSuggested = tool({ suggestion: suggestion("write") });
    const draft = { ...draftFor(writeSuggested), kind: "read" as const };
    expect(needsReadTick(writeSuggested, "read")).toBe(true);
    expect(approvable(writeSuggested, draft)).toMatch(/Tick/);
    expect(approvable(writeSuggested, { ...draft, descriptionRead: true })).toBeNull();
    expect(needsReadTick(tool({ suggestion: suggestion("read") }), "read")).toBe(false);
  });
  it("pins the approval to the contract the admin looked at", () => {
    const t = tool({ suggestion: suggestion("write") });
    expect(approveItem(t, draftFor(t))).toMatchObject({ sha256: SHA, kind: "write" });
  });
  it("approves as suggested only unflagged suggestions for this version", () => {
    const ok = tool({ suggestion: suggestion("read") });
    const flagged = tool({ name: "send_x", suggestion: suggestion("write", true) });
    const stale = tool({
      name: "old",
      suggestion: { ...suggestion("read"), for_sha256: "b".repeat(64) },
    });
    const approved = tool({ name: "done", state: "approved", suggestion: suggestion("read") });
    expect(suggestedReady([ok, flagged, stale, approved]).map((t) => t.name)).toEqual([
      "lookup_licence",
    ]);
  });
});

describe("Tools page", () => {
  it("groups built-in tools", () => {
    expect(builtinGroup("read_document")).toBe("reading_the_case");
    expect(builtinGroup("search_policy")).toBe("rules_and_policy");
    expect(builtinGroup("propose_route")).toBe("outcome");
  });
  it("shows a server on, off or mixed for a client", () => {
    const on = { state: "approved" as const, clients: [{ client_id: "lumio", enabled: true }] };
    const off = { state: "approved" as const, clients: [] };
    const pending = { state: "pending" as const, clients: [] };
    expect(serverSwitch([on, pending], "lumio")).toBe("on");
    expect(serverSwitch([on, off], "lumio")).toBe("mixed");
    expect(serverSwitch([off], "lumio")).toBe("off");
    expect(serverSwitch([pending], "lumio")).toBe("off");
  });
});

describe("outside assistants and sign-in", () => {
  it("writes the setup lines with the token", () => {
    const lines = snippets("https://api.example.test/mcp", "lny_x");
    expect(lines[0]?.text).toContain('--header "Authorization: Bearer lny_x"');
    expect(lines[1]?.text).toContain("https://api.example.test/mcp");
  });
  it("reads the sign-in outcome", () => {
    expect(signInMessage(new URLSearchParams("signin=ok"))?.ok).toBe(true);
    expect(signInMessage(new URLSearchParams("signin=failed&reason=Refused"))).toEqual({
      ok: false,
      text: "Refused",
    });
    expect(signInMessage(new URLSearchParams(""))).toBeNull();
  });
});
