import { describe, expect, it } from "vitest";

import { SealedTokenError, TokenKeyError, TokenSealer } from "./crypto.js";

const KEY = Buffer.alloc(32, 7).toString("base64");
const ROW = { tenantId: "talentbridge", connectionId: "0197c0de-0000-7000-8000-000000000001" };
/** Sealed with KEY and ROW; the action runner's tests open the same vector (one format). */
const VECTOR = "v1.AQEBAQEBAQEBAQEBBJWk5MD6r0eckZIMI24-ZeC-QL1b4MuSuqz1gbSbbzEgQvB5tQ";
const TOKEN = "rt-SPECIMEN-SYNTHETIC";

describe("TokenSealer", () => {
  const sealer = TokenSealer.fromSecret(KEY);

  it("opens what it sealed, and never stores the plain token", () => {
    const sealed = sealer.seal(TOKEN, ROW);
    expect(sealed.startsWith("v1.")).toBe(true);
    expect(sealed).not.toContain(TOKEN);
    expect(sealer.open(sealed, ROW)).toBe(TOKEN);
    expect(sealer.seal(TOKEN, ROW)).not.toBe(sealed); // a fresh IV every time
  });

  it("opens the shared vector, the format the action runner reads", () => {
    expect(sealer.open(VECTOR, ROW)).toBe(TOKEN);
  });

  it.each([
    ["another row", { ...ROW, connectionId: "0197c0de-0000-7000-8000-000000000002" }],
    ["another tenant", { ...ROW, tenantId: "rival" }],
  ])("refuses a token moved to %s", (_name, context) => {
    expect(() => sealer.open(VECTOR, context)).toThrow(SealedTokenError);
  });

  it("refuses a changed byte and another key", () => {
    const sealed = sealer.seal(TOKEN, ROW);
    // Change a character well inside the text: the last one may only carry padding bits,
    // which decoding drops, so changing it would not change a byte.
    const at = sealed.length - 6;
    const changed = sealed.slice(0, at) + (sealed[at] === "A" ? "B" : "A") + sealed.slice(at + 1);
    expect(() => sealer.open(changed, ROW)).toThrow(SealedTokenError);
    const other = TokenSealer.fromSecret(Buffer.alloc(32, 9).toString("base64url"));
    expect(() => other.open(sealed, ROW)).toThrow(SealedTokenError);
    expect(() => sealer.open("plain-text", ROW)).toThrow(SealedTokenError);
  });

  it("accepts only a 32-byte key", () => {
    expect(() => TokenSealer.fromSecret(Buffer.alloc(16).toString("base64"))).toThrow(
      TokenKeyError,
    );
    expect(() => TokenSealer.fromSecret("not base64 at all!")).toThrow(TokenKeyError);
  });
});
