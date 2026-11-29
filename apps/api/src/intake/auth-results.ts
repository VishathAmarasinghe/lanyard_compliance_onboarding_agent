// SPF and DKIM results from the provider (SPEC-06 R06-7). The receiving server prepends its own
// `Authentication-Results` header, so the topmost one is the one to trust; anything lower down
// could have been written by the sender.
//
// SPEC-30 build 4: a result only proves who sent the email when its domain is aligned with the
// `From` domain (DMARC relaxed alignment: the organisational domains match, from the public-suffix
// list). `alignedDomain` returns the `From` organisational domain when DKIM passes with an
// aligned signing domain (`header.d`, or Gmail's `header.i=@domain`) or SPF passes with an
// aligned envelope domain (`smtp.mailfrom`); otherwise null, and the sender is not verified.
import type { AuthResult } from "@lanyard/ts-common/contracts";
import { getDomain } from "tldts";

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

export interface MethodResult {
  result: AuthResult;
  /** The domain the result speaks for (DKIM signing domain, SPF envelope domain), lowercased. */
  domain: string | null;
}

export interface AuthenticationResults {
  spf: AuthResult;
  dkim: AuthResult;
  spfResults: MethodResult[];
  dkimResults: MethodResult[];
}

function domainOf(value: string | undefined): string | null {
  if (!value) return null;
  const cleaned = value.trim().replace(/^"|"$/g, "").toLowerCase();
  const at = cleaned.lastIndexOf("@");
  const domain = (at >= 0 ? cleaned.slice(at + 1) : cleaned).replace(/\.$/, "");
  return /^[a-z0-9.-]{1,253}$/.test(domain) && domain.includes(".") ? domain : null;
}

function property(segment: string, name: string): string | undefined {
  const escaped = name.replace(/\./g, "\\.");
  return new RegExp(`(?:^|\\s)${escaped}\\s*=\\s*("[^"]*"|[^\\s;]+)`, "i").exec(segment)?.[1];
}

/** Prefer a pass; otherwise the first result reported; `none` when the method is missing. */
function summary(results: MethodResult[]): AuthResult {
  if (results.some((r) => r.result === "pass")) return "pass";
  return results[0]?.result ?? "none";
}

export function parseAuthenticationResults(
  header: string | undefined | null,
): AuthenticationResults {
  // Comments in parentheses may hold `=` and addresses (Gmail's "domain of x@y designates ...").
  const value = (header ?? "").replace(/\([^()]*\)/g, " ");
  const spfResults: MethodResult[] = [];
  const dkimResults: MethodResult[] = [];
  for (const segment of value.split(";")) {
    const method = /^\s*(spf|dkim)\s*=\s*([a-z]+)/i.exec(segment);
    if (!method) continue;
    const kind = (method[1] ?? "").toLowerCase();
    const result = toAuthResult(method[2]);
    if (kind === "spf") {
      spfResults.push({
        result,
        domain: domainOf(property(segment, "smtp.mailfrom") ?? property(segment, "smtp.helo")),
      });
    } else {
      dkimResults.push({
        result,
        domain: domainOf(property(segment, "header.d") ?? property(segment, "header.i")),
      });
    }
  }
  return { spf: summary(spfResults), dkim: summary(dkimResults), spfResults, dkimResults };
}

/** The organisational domain (registrable domain from the public-suffix list), or null. */
export function organisationalDomain(addressOrDomain: string): string | null {
  const domain = domainOf(addressOrDomain);
  return domain ? getDomain(domain, { allowPrivateDomains: false }) : null;
}

/** The `From` organisational domain when DKIM or SPF passes aligned to it; otherwise null. */
export function alignedDomain(from: string, auth: AuthenticationResults): string | null {
  const fromOrg = organisationalDomain(from);
  if (!fromOrg) return null;
  const aligned = (r: MethodResult): boolean =>
    r.result === "pass" && r.domain !== null && organisationalDomain(r.domain) === fromOrg;
  return auth.dkimResults.some(aligned) || auth.spfResults.some(aligned) ? fromOrg : null;
}
