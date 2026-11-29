// R06-9 at the route: in push mode a forged or missing OIDC token gets 401 and stores nothing.
import { describe, expect, it } from "vitest";

import { buildApp } from "../app.js";
import { loadConfig } from "../config.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { MemoryStore } from "../kv/store.js";
import { MemoryQuarantine } from "../storage/object-store.js";
import { CaseChangeHub } from "../stream/notifications.js";
import type { PushVerifier } from "./adapters/gmail/push.js";
import type { GmailSync } from "./adapters/gmail/sync.js";
import { SIGNATURE_HEADER, TIMESTAMP_HEADER, sign } from "./adapters/test-adapter.js";

const env = {
  POSTGRES_API_PASSWORD: "unused",
  VALKEY_API_PASSWORD: "unused",
  S3_API_ACCESS_KEY: "unused",
  S3_API_SECRET_KEY: "unused",
  EMAIL_MODE: "push",
  GMAIL_PUSH_AUDIENCE: "https://lanyard.example.test/v1/webhooks/email",
  GMAIL_PUSH_SERVICE_ACCOUNT: "lanyard-push@example-project.iam.gserviceaccount.com",
  GOOGLE_OAUTH_CLIENT_ID: "test-client.apps.googleusercontent.com",
  GOOGLE_OAUTH_REDIRECT_URI: "https://lanyard.example.test/v1/admin/mailbox/oauth/callback",
};
const HMAC = "push-mode-test-adapter-secret";

async function pushApp(extraEnv: Record<string, string> = {}) {
  const processed: unknown[] = [];
  const verifier: PushVerifier = {
    async verify(authorization) {
      if (authorization !== "Bearer valid-token") throw new HttpProblem(401, "bad token");
    },
  };
  const sync = {
    process: async (n: unknown) => (processed.push(n), "processed"),
  } as unknown as GmailSync;
  // The database is never reached on these paths; any call would throw.
  const db = new Proxy(
    {},
    { get: () => () => Promise.reject(new Error("no database here")) },
  ) as Database;
  const { app } = await buildApp({
    config: loadConfig({ ...env, ...extraEnv }),
    db,
    kv: new MemoryStore(),
    quarantine: new MemoryQuarantine(),
    caseChanges: new CaseChangeHub(),
    gmailSync: () => sync,
    pushVerifier: verifier,
    logger: false,
  });
  return { app, processed };
}

const notification = {
  message: {
    data: Buffer.from(
      JSON.stringify({ emailAddress: "compliance@example.test", historyId: "42" }),
    ).toString("base64"),
    messageId: "m-1",
    publishTime: new Date().toISOString(),
  },
  subscription: "projects/p/subscriptions/s",
};

describe("POST /webhooks/email in push mode", () => {
  it.each([
    ["no token", {}],
    ["a forged token", { authorization: "Bearer forged" }],
  ])("answers 401 to %s and processes nothing", async (_name, headers) => {
    const { app, processed } = await pushApp();
    const response = await app.inject({
      method: "POST",
      url: "/v1/webhooks/email",
      headers,
      payload: notification,
    });
    expect(response.statusCode).toBe(401);
    expect(processed).toEqual([]);
  });

  it("hands a verified notification to the Gmail sync and answers 204", async () => {
    const { app, processed } = await pushApp();
    const response = await app.inject({
      method: "POST",
      url: "/v1/webhooks/email",
      headers: { authorization: "Bearer valid-token" },
      payload: notification,
    });
    expect(response.statusCode).toBe(204);
    expect(processed).toHaveLength(1);
  });

  describe("beside the signed test adapter (SPEC-28)", () => {
    const payload = JSON.stringify({ raw: Buffer.from("not an email").toString("base64") });
    const signed = (secret: string) => {
      const timestamp = Math.floor(Date.now() / 1000);
      return {
        "content-type": "application/json",
        [TIMESTAMP_HEADER]: String(timestamp),
        [SIGNATURE_HEADER]: sign(secret, timestamp, payload),
      };
    };

    it("checks a signed request's HMAC instead of a push token when the secret is set", async () => {
      const { app, processed } = await pushApp({ WEBHOOK_HMAC_SECRET: HMAC });
      const forged = await app.inject({
        method: "POST",
        url: "/v1/webhooks/email",
        headers: signed("some-other-secret-value"),
        payload,
      });
      expect(forged.statusCode).toBe(401);
      expect(forged.json<{ detail: string }>().detail).toMatch(/signature/);

      // A valid signature gets past authentication to the parser (this body is no email).
      const valid = await app.inject({
        method: "POST",
        url: "/v1/webhooks/email",
        headers: signed(HMAC),
        payload,
      });
      expect(valid.statusCode).not.toBe(401);
      expect(processed).toEqual([]);
    });

    it("refuses a signed request when the test adapter is off", async () => {
      const { app } = await pushApp();
      const response = await app.inject({
        method: "POST",
        url: "/v1/webhooks/email",
        headers: signed(HMAC),
        payload,
      });
      expect(response.statusCode).toBe(404);
    });
  });
});
