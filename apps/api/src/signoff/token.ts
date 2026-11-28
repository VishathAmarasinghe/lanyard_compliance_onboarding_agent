// Sign-off link tokens (SPEC-18 commit 4): the same rule as the workflow's
// `lanyard_workflow.review.tokens`, so a link the workflow sends verifies here.
//
//   token = "<token id, 32 hex>.<HMAC-SHA256(secret, 'signoff:' + token id hex), first 32 hex>"
//
// Only the SHA-256 of the whole token is stored. A token with a wrong signature is refused before
// any database lookup, so a guessed link costs nothing but a hash.
import { createHash, createHmac, timingSafeEqual } from "node:crypto";

const TOKEN = /^([0-9a-f]{32})\.([0-9a-f]{32})$/;

export function signToken(tokenIdHex: string, secret: string): string {
  const mac = createHmac("sha256", secret).update(`signoff:${tokenIdHex}`).digest("hex");
  return `${tokenIdHex}.${mac.slice(0, 32)}`;
}

/** The token's stored hash when its signature is right, else null (constant-time compare). */
export function verifiedHash(token: string, secret: string): string | null {
  const match = TOKEN.exec(token);
  if (!match?.[1] || !match[2]) return null;
  const expected = signToken(match[1], secret).split(".")[1] ?? "";
  const given = Buffer.from(match[2], "utf8");
  const wanted = Buffer.from(expected, "utf8");
  if (given.length !== wanted.length || !timingSafeEqual(given, wanted)) return null;
  return createHash("sha256").update(token).digest("hex");
}
