import { describe, expect, it } from "vitest";

import { clientIdFrom } from "./admin";

describe("clientIdFrom", () => {
  it("makes a contract-valid id from a company name", () => {
    expect(clientIdFrom("Acme Retail Ltd")).toBe("acme-retail-ltd");
    expect(clientIdFrom("  Lumio  ")).toBe("lumio");
    expect(clientIdFrom("Café Société")).toBe("cafe-societe");
    expect(clientIdFrom("3M Lanka")).toBe("m-lanka");
    expect(clientIdFrom("Shared")).toBe("shared-client");
    expect(clientIdFrom("!!!")).toBe("");
  });

  it("stays within 63 characters and never ends with a dash", () => {
    const id = clientIdFrom(`${"a".repeat(62)} b`);
    expect(id.length).toBeLessThanOrEqual(63);
    expect(id).toMatch(/^[a-z][a-z0-9_-]{0,62}$/);
    expect(id.endsWith("-")).toBe(false);
  });
});
