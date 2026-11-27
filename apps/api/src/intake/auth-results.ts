// SPF and DKIM results from the provider (SPEC-06 R06-7). The receiving server prepends its own
// `Authentication-Results` header, so the topmost one is the one to trust; anything lower down
// could have been written by the sender.
import type { AuthResult } from "@lanyard/ts-common/contracts";

const RESULTS = new Set<AuthResult>([
  "pass",
  "fail",
  "softfail",
  "neutral",
  "none",
  "temperror",
  "permerror",
]);

export function toAuthResult(value: string | undefined | null): AuthResult {
  const normalised = (value ?? "").trim().toLowerCase();
  if (normalised === "hardfail") return "fail";
  return RESULTS.has(normalised as AuthResult) ? (normalised as AuthResult) : "none";
}

export function parseAuthenticationResults(header: string | undefined | null): {
  spf: AuthResult;
  dkim: AuthResult;
} {
  const value = header ?? "";
  return {
    spf: toAuthResult(/\bspf\s*=\s*([a-z]+)/i.exec(value)?.[1]),
    dkim: toAuthResult(/\bdkim\s*=\s*([a-z]+)/i.exec(value)?.[1]),
  };
}
