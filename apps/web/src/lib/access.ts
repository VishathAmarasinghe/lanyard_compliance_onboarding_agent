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
  { href: "/live", label: "Live", roles: STAFF, section: "work" },
  { href: "/approvals", label: "Approvals", roles: STAFF, section: "work" },
  { href: "/batches", label: "Batches", roles: STAFF, section: "work" },
  { href: "/people", label: "People", roles: STAFF, section: "work" },
  { href: "/admin/rules", label: "Rules", roles: LEAD, section: "admin" },
  // Coordinators open it for the Test knowledge drawer on their own clients (SPEC-31).
  { href: "/admin/knowledge", label: "Knowledge", roles: STAFF, section: "admin" },
  { href: "/admin/clients", label: "Clients", roles: ADMIN, section: "admin" },
  { href: "/admin/tools", label: "Tools", roles: ADMIN, section: "admin" },
  { href: "/admin/mcp", label: "MCP connections", roles: ADMIN, section: "admin" },
  { href: "/admin/email", label: "Email", roles: ADMIN, section: "admin" },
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

/** The nav item a path belongs to: the longest href the path is, or starts with. A case page
 * belongs to the inbox it was opened from. */
export function activeHref(pathname: string, items: readonly NavItem[]): string | null {
  const path = pathname.startsWith("/cases/") ? "/inbox" : pathname;
  const match = items
    .filter((item) => path === item.href || path.startsWith(`${item.href}/`))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match?.href ?? null;
}

export interface Crumb {
  label: string;
  href: string | null;
}

const SEGMENT_LABEL: Record<string, string> = { review: "Review", admin: "Admin" };

/** The top bar's breadcrumbs for a path: section, then page, then the record (a case reference,
 * a batch) and its sub-page. The last crumb has no link. */
export function breadcrumbsFor(pathname: string): Crumb[] {
  const crumbs: Crumb[] = [];
  const parts = pathname.split("/").filter(Boolean);
  if (parts[0] === "cases" && parts[1]) {
    crumbs.push({ label: "Inbox", href: "/inbox" });
    crumbs.push({ label: decodeURIComponent(parts[1]), href: `/cases/${parts[1]}` });
    if (parts[2]) crumbs.push({ label: SEGMENT_LABEL[parts[2]] ?? parts[2], href: null });
  } else if (parts[0] === "people" && parts[1]) {
    crumbs.push({ label: "People", href: "/people" });
    crumbs.push({ label: "Person", href: null });
  } else if (parts[0] === "batches" && parts[1]) {
    crumbs.push({ label: "Batches", href: "/batches" });
    crumbs.push({ label: `Batch ${parts[1].slice(0, 8)}`, href: null });
  } else {
    const item = NAV.find((n) => n.href === `/${parts.join("/")}`);
    if (parts[0] === "admin") crumbs.push({ label: "Admin", href: null });
    crumbs.push({ label: item?.label ?? parts.at(-1) ?? "Home", href: null });
  }
  const last = crumbs.at(-1);
  if (last) last.href = null;
  return crumbs;
}
