// The test adapter (EMAIL_MODE=test): a signed webhook carrying the raw email, used by tests,
// CI and `make send-email`. The request is signed with HMAC-SHA256 over `<timestamp>.<body>` and
// refused outside the replay window (architecture section 20).
//
//   x-lanyard-timestamp: 1764235200
//   x-lanyard-signature: v1=<hex hmac>
//   { "raw": "<base64 RFC 5322 email>", "spf": "pass", "dkim": "pass", "authenticated": true }
//
// A test email counts as sent by an authenticated sender (SPEC-30) unless the payload says
// otherwise: `authenticated: false`, or SPF and DKIM given with neither a pass.
import { createHmac, timingSafeEqual } from "node:crypto";

import { AuthResultSchema } from "@lanyard/ts-common/contracts";
import { z } from "zod";

import { HttpProblem } from "../../http/problem.js";
import { parseRawEmail } from "../mime.js";
import type { ParsedEmail } from "../types.js";

export const TIMESTAMP_HEADER = "x-lanyard-timestamp";
export const SIGNATURE_HEADER = "x-lanyard-signature";

/** The test provider's own payload format; adapters translate it into a `ParsedEmail`. */
export const TestWebhookPayloadSchema = z.strictObject({
  raw: z.base64().min(1),
  received_at: z.iso.datetime({ offset: true }).optional(),
  provider_thread_id: z.string().min(1).max(998).optional(),
  spf: AuthResultSchema.optional(),
  dkim: AuthResultSchema.optional(),
  authenticated: z.boolean().optional(),
});

export type TestWebhookPayload = z.infer<typeof TestWebhookPayloadSchema>;

export function sign(secret: string, timestamp: number, body: string): string {
  return `v1=${createHmac("sha256", secret).update(`${timestamp}.${body}`).digest("hex")}`;
}

/** Throws 401 unless the signature matches and the timestamp is inside the replay window. */
export function verifySignature(options: {
  secret: string;
  body: string;
  timestamp: string | undefined;
  signature: string | undefined;
  windowSeconds: number;
  now?: number;
}): void {
  const { secret, body, timestamp, signature, windowSeconds } = options;
  if (!timestamp || !signature || !/^\d{1,12}$/.test(timestamp)) {
    throw new HttpProblem(401, "The webhook signature is missing.");
  }
  const seconds = Number(timestamp);
  const now = Math.floor((options.now ?? Date.now()) / 1000);
  if (Math.abs(now - seconds) > windowSeconds) {
    throw new HttpProblem(401, "The webhook timestamp is outside the replay window.");
  }
  const expected = Buffer.from(sign(secret, seconds, body));
  // Several signatures may be sent while a secret is being rotated.
  const valid = signature
    .split(",")
    .map((part) => Buffer.from(part.trim()))
    .some(
      (candidate) => candidate.length === expected.length && timingSafeEqual(candidate, expected),
    );
  if (!valid) throw new HttpProblem(401, "The webhook signature does not match.");
}

export async function parseTestPayload(
  payload: TestWebhookPayload,
  defaultRecipient: string,
): Promise<ParsedEmail> {
  return parseRawEmail(Buffer.from(payload.raw, "base64"), {
    receivedAt: payload.received_at ? new Date(payload.received_at) : undefined,
    providerThreadId: payload.provider_thread_id ?? null,
    spf: payload.spf,
    dkim: payload.dkim,
    authenticated:
      payload.authenticated ??
      (payload.spf === undefined && payload.dkim === undefined
        ? true
        : payload.spf === "pass" || payload.dkim === "pass"),
    defaultRecipient,
  });
}
