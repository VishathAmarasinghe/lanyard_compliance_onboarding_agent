import { describe, expect, it } from "vitest";

import { mask, maskValue, REDACTED } from "./mask.js";

describe("mask", () => {
  it.each([
    ["kasun.perera@example.test wrote", "***@example.test wrote"],
    ["call +94 77 000 0101 now", "call [PHONE] now"],
    ["NIC 971234567V on file", "NIC [NIC] on file"],
    ["born 1997-01-23", "born [DOB]"],
    ["born 23/01/1997", "born [DOB]"],
    ["passport Z1234567", "passport [PASSPORT]"],
    ["NIC 199701234567", "NIC [NUMBER]"],
    ["account 1234 5678 9012", "account [NUMBER]"],
  ])("masks %s", (input, expected) => {
    expect(mask(input)).toBe(expected);
  });

  it("keeps case references and start dates readable", () => {
    expect(mask("TB-2026-0142 starts 2026-12-14")).toBe("TB-2026-0142 starts 2026-12-14");
  });

  it("redacts sensitive keys and masks nested strings", () => {
    expect(
      maskValue({
        password: "secret",
        nested: { note: "mail kasun@example.test" },
        list: ["Z1234567"],
      }),
    ).toEqual({
      password: REDACTED,
      nested: { note: "mail ***@example.test" },
      list: ["[PASSPORT]"],
    });
  });
});
