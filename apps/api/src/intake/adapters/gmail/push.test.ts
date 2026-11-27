import { createSign, generateKeyPairSync } from "node:crypto";

import { OAuth2Client } from "google-auth-library";
import { describe, expect, it } from "vitest";

import { HttpProblem } from "../../../http/problem.js";
import { GooglePushVerifier, notificationFromPush } from "./push.js";

const AUDIENCE = "https://lanyard.example.test/v1/webhooks/email";
const PUSHER = "lanyard-push@example-project.iam.gserviceaccount.com";
const ISSUERS = ["https://accounts.google.com", "accounts.google.com"];

const google = generateKeyPairSync("rsa", { modulusLength: 2048 });
const attacker = generateKeyPairSync("rsa", { modulusLength: 2048 });
const certs = { k1: google.publicKey.export({ type: "spki", format: "pem" }).toString() };

function jwt(claims: Record<string, unknown>, key = google.privateKey): string {
  const encode = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const body = `${encode({ alg: "RS256", kid: "k1", typ: "JWT" })}.${encode({
    iss: "https://accounts.google.com",
    aud: AUDIENCE,
    email: PUSHER,
    email_verified: true,
    sub: "1234567890",
    iat: now,
    exp: now + 600,
    ...claims,
  })}`;
  const signature = createSign("RSA-SHA256").update(body).sign(key).toString("base64url");
  return `${body}.${signature}`;
}

const client = new OAuth2Client();
const verifier = new GooglePushVerifier(AUDIENCE, PUSHER, (token) =>
  client.verifySignedJwtWithCertsAsync(token, certs, AUDIENCE, ISSUERS),
);

async function status(authorization: string | undefined): Promise<number> {
  try {
    await verifier.verify(authorization);
    return 200;
  } catch (error) {
    return error instanceof HttpProblem ? error.status : 500;
  }
}

describe("push OIDC verification", () => {
  it("accepts a token Google signed for this endpoint and service account", async () => {
    expect(await status(`Bearer ${jwt({})}`)).toBe(200);
  });

  it.each([
    ["no token", undefined],
    ["a forged signature", `Bearer ${jwt({}, attacker.privateKey)}`],
    ["another audience", `Bearer ${jwt({ aud: "https://elsewhere.example.test" })}`],
    [
      "another service account",
      `Bearer ${jwt({ email: "someone@example-project.iam.gserviceaccount.com" })}`,
    ],
    ["an unverified email", `Bearer ${jwt({ email_verified: false })}`],
    ["an expired token", `Bearer ${jwt({ iat: 1_000_000, exp: 1_000_600 })}`],
  ])("refuses %s with 401", async (_name, header) => {
    expect(await status(header)).toBe(401);
  });

  it("decodes the Gmail notification in a push body", () => {
    const data = Buffer.from(
      JSON.stringify({ emailAddress: "compliance@example.test", historyId: 4242 }),
    ).toString("base64");
    const notification = notificationFromPush({
      message: { data, messageId: "m-1", publishTime: "2026-11-27T09:00:00.000Z" },
      subscription: "projects/p/subscriptions/s",
    });
    expect(notification).toMatchObject({ pubsubMessageId: "m-1", gmail: { historyId: "4242" } });
  });
});
