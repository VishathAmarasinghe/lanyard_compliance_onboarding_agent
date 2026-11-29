import { describe, expect, it } from "vitest";

import {
  GoogleMailboxOAuth,
  isInvalidGrant,
  SCOPE_GMAIL_READONLY,
  SCOPE_GMAIL_SEND,
} from "./google.js";

const oauth = new GoogleMailboxOAuth({
  clientId: "test-client.apps.googleusercontent.com",
  clientSecret: "test-client-secret",
  redirectUri: "https://lanyard.example.test/v1/admin/mailbox/oauth/callback",
});

describe("GoogleMailboxOAuth", () => {
  it("asks Google for offline access, consent every time, PKCE and the four scopes", async () => {
    const { verifier, challenge } = await oauth.pkce();
    expect(verifier.length).toBeGreaterThanOrEqual(43);
    const url = new URL(oauth.authorizeUrl({ state: "s".repeat(43), codeChallenge: challenge }));
    expect(url.origin).toBe("https://accounts.google.com");
    const params = url.searchParams;
    expect(params.get("access_type")).toBe("offline");
    expect(params.get("prompt")).toBe("consent");
    expect(params.get("include_granted_scopes")).toBe("false");
    expect(params.get("response_type")).toBe("code");
    expect(params.get("state")).toBe("s".repeat(43));
    expect(params.get("code_challenge")).toBe(challenge);
    expect(params.get("code_challenge_method")).toBe("S256");
    expect(params.get("redirect_uri")).toBe(
      "https://lanyard.example.test/v1/admin/mailbox/oauth/callback",
    );
    expect(params.get("scope")?.split(" ").sort()).toEqual(
      ["email", "openid", SCOPE_GMAIL_READONLY, SCOPE_GMAIL_SEND].sort(),
    );
    // The verifier never leaves the server.
    expect(url.toString()).not.toContain(verifier);
  });
});

describe("isInvalidGrant", () => {
  it.each([
    [{ response: { data: { error: "invalid_grant" } } }, true],
    [new Error("invalid_grant: Token has been expired or revoked."), true],
    [{ response: { status: 500, data: { error: "backend_error" } } }, false],
    [new Error("socket hang up"), false],
    [null, false],
  ])("%o → %s", (error, expected) => {
    expect(isInvalidGrant(error)).toBe(expected);
  });
});
