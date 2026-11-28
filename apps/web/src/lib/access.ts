// Who may open what (SPEC-08 R08-2). One table for the proxy, the server pages and the nav, so
// they never disagree. The API enforces the same roles on every endpoint; this is the screen side.
import type { UserRole } from "@lanyard/ts-common/contracts";

export interface NavItem {
  href: string;
  label: string;
  roles: readonly UserRole[];
  section: "work" | "admin";
}

const STAFF = ["coordinator", "compliance_lead", "admin"] as const satisfies readonly UserRole[];
const LEAD = ["compliance_lead", "admin"] as const satisfies readonly UserRole[];
const ADMIN = ["admin"] as const satisfies readonly UserRole[];

export const NAV: readonly NavItem[] = [
  { href: "/inbox", label: "Inbox", roles: STAFF, section: "work" },
  { href: "/approvals", label: "Approvals", roles: STAFF, section: "work" },
  { href: "/batches", label: "Batches", roles: STAFF, section: "work" },
  { href: "/admin/rules", label: "Rules", roles: LEAD, section: "admin" },
  { href: "/admin/knowledge", label: "Knowledge", roles: LEAD, section: "admin" },
  { href: "/admin/clients", label: "Clients", roles: ADMIN, section: "admin" },
  { href: "/admin/tools", label: "Tools", roles: ADMIN, section: "admin" },
  { href: "/admin/mcp", label: "MCP connections", roles: ADMIN, section: "admin" },
  { href: "/admin/users", label: "Users", roles: ADMIN, section: "admin" },
];

export const PUBLIC_PATHS = ["/login"] as const;

/** Public path prefixes: a client's HR opens a sign-off link without an account (SPEC-18); the
 * link's signed, single-use token is the credential, and the API checks it on every call. */
export const PUBLIC_PREFIXES = ["/signoff/"] as const;

export function isPublic(pathname: string): boolean {
  return (
    PUBLIC_PATHS.some((path) => pathname === path) ||
    PUBLIC_PREFIXES.some((prefix) => pathname.startsWith(prefix))
  );
}

/** The roles allowed on a path; the longest matching prefix wins. Unknown app paths: staff. */
export function rolesFor(pathname: string): readonly UserRole[] {
  const match = NAV.filter(
    (item) => pathname === item.href || pathname.startsWith(`${item.href}/`),
  ).sort((a, b) => b.href.length - a.href.length)[0];
  if (match) return match.roles;
  if (pathname === "/admin" || pathname.startsWith("/admin/")) return LEAD;
  return STAFF;
}

export function canOpen(role: UserRole, pathname: string): boolean {
  return rolesFor(pathname).includes(role);
}

export function navFor(role: UserRole): NavItem[] {
  return NAV.filter((item) => item.roles.includes(role));
}

/** A safe place to return to after login: only same-site app paths. */
export function safeNext(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/login")) {
    return "/inbox";
  }
  return next;
}
