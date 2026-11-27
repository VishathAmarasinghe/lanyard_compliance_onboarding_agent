import { describe, expect, it } from "vitest";

import { HttpProblem } from "../../http/problem.js";
import { sign, verifySignature } from "./test-adapter.js";

const secret = "test-secret-at-least-16";
const body = JSON.stringify({ raw: "AAAA" });
const now = 1_800_000_000_000;
const timestamp = Math.floor(now / 1000);

function check(overrides: Partial<Parameters<typeof verifySignature>[0]>) {
  return () =>
    verifySignature({
      secret,
      body,
      timestamp: String(timestamp),
      signature: sign(secret, timestamp, body),
      windowSeconds: 300,
      now,
      ...overrides,
    });
}

describe("webhook signature", () => {
  it("accepts a valid signature, also among several during rotation", () => {
    expect(check({})).not.toThrow();
    expect(check({ signature: `v1=deadbeef, ${sign(secret, timestamp, body)}` })).not.toThrow();
  });

  it.each([
    ["a missing signature", { signature: undefined }],
    [
      "a signature made with another secret",
      { signature: sign("another-secret-16chars", timestamp, body) },
    ],
    ["a changed body", { body: `${body} ` }],
    [
      "an old timestamp",
      { timestamp: String(timestamp - 301), signature: sign(secret, timestamp - 301, body) },
    ],
  ])("refuses %s with 401", (_name, overrides) => {
    try {
      check(overrides)();
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(HttpProblem);
      expect((error as HttpProblem).status).toBe(401);
    }
  });
});
