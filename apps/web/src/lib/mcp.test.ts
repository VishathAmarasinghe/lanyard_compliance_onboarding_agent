import type { McpToolReview } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { canAllow, draftsFor, grantsFrom, reviewKey } from "./mcp";

const hashA = "a".repeat(64);
const hashB = "b".repeat(64);

const create: McpToolReview = {
  name: "create_ticket",
  description: "Create a ticket",
  description_sha256: hashB,
  read_only: false,
  pinned_description: "Create a ticket (old)",
  pinned_sha256: hashA,
  changed: true,
  grants: [
    {
      client_id: "orbit",
      approval: "approval_required",
      enabled: false,
      description_sha256: hashA,
    },
  ],
};
const get: McpToolReview = {
  name: "get_ticket",
  description: "Read a ticket",
  description_sha256: hashA,
  read_only: true,
  pinned_description: null,
  pinned_sha256: null,
  changed: false,
  grants: [],
};

describe("MCP allow-listing", () => {
  it("starts a changed tool as not allowed, and a read-only tool as automatic", () => {
    const drafts = draftsFor([create, get], "orbit");
    expect(drafts.create_ticket).toEqual({ allowed: false, approval: "approval_required" });
    expect(drafts.get_ticket).toEqual({ allowed: false, approval: "automatic" });
  });

  it("needs the current description read before a tool can be allowed", () => {
    expect(canAllow(create, new Set([`create_ticket:${hashA}`]))).toBe(false);
    expect(canAllow(create, new Set([reviewKey(create)]))).toBe(true);
  });

  it("builds grants only for tools that were read", () => {
    const drafts = {
      create_ticket: { allowed: true, approval: "approval_required" as const },
      get_ticket: { allowed: true, approval: "automatic" as const },
    };
    const { grants, unread } = grantsFrom(
      "orbit-ticketing",
      [create, get],
      drafts,
      new Set([reviewKey(get)]),
    );
    expect(grants).toEqual([
      { connection: "orbit-ticketing", tool: "get_ticket", approval: "automatic" },
    ]);
    expect(unread).toEqual(["create_ticket"]);
  });
});
