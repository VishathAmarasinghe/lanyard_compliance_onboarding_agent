import { describe, expect, it } from "vitest";

import { canOpen, isPublic, navFor, rolesFor, safeNext } from "./access";

describe("role-aware navigation (R08-2)", () => {
  it("gives each role its screens", () => {
    // Coordinators open Knowledge for the Test knowledge drawer on their own clients (SPEC-31).
    expect(navFor("coordinator").map((item) => item.label)).toEqual([
      "Inbox",
      "Live",
      "Approvals",
      "Batches",
      "People",
      "Knowledge",
    ]);
    expect(navFor("compliance_lead").map((item) => item.label)).toEqual([
      "Inbox",
      "Live",
      "Approvals",
      "Batches",
      "People",
      "Rules",
      "Knowledge",
    ]);
    expect(navFor("admin").map((item) => item.label)).toEqual([
      "Inbox",
      "Live",
      "Approvals",
      "Batches",
      "People",
      "Rules",
      "Knowledge",
      "Clients",
      "Tools",
      "MCP connections",
      "Email",
      "Users",
    ]);
  });

  it("keeps coordinators out of every admin route", () => {
    for (const path of ["/admin", "/admin/users", "/admin/clients/lumio", "/admin/rules"]) {
      expect(canOpen("coordinator", path)).toBe(false);
    }
    expect(canOpen("coordinator", "/admin/knowledge")).toBe(true);
    expect(canOpen("coordinator", "/people")).toBe(true);
    expect(canOpen("compliance_lead", "/admin/rules")).toBe(true);
    expect(canOpen("compliance_lead", "/admin/users")).toBe(false);
    expect(canOpen("admin", "/admin/users")).toBe(true);
    expect(rolesFor("/inbox")).toContain("coordinator");
  });

  it("only returns to same-site app paths after login", () => {
    expect(safeNext("/admin/rules")).toBe("/admin/rules");
    expect(safeNext("https://evil.example")).toBe("/inbox");
    expect(safeNext("//evil.example")).toBe("/inbox");
    expect(safeNext("/login")).toBe("/inbox");
    expect(safeNext(undefined)).toBe("/inbox");
  });

  it("opens only the login page and sign-off links without a session", () => {
    expect(isPublic("/login")).toBe(true);
    expect(isPublic("/signoff/abc.def")).toBe(true);
    expect(isPublic("/signoff")).toBe(false);
    expect(isPublic("/signoffs/x")).toBe(false);
    expect(isPublic("/inbox")).toBe(false);
    expect(isPublic("/admin/users")).toBe(false);
  });
});
