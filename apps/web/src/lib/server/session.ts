// The data access layer for the session (Next.js authentication guide): every protected page
// asks the API who is signed in, once per render. The proxy's cookie check is only optimistic;
// this is the check that counts, and the API checks again on every call.
import "server-only";

import { CurrentUserSchema, type CurrentUser, type UserRole } from "@lanyard/ts-common/contracts";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import type { z } from "zod";

import { canOpen } from "@/lib/access";

export const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:4000";

export type SessionUser = z.output<typeof CurrentUserSchema>;

export const getCurrentUser = cache(async (): Promise<SessionUser | null> => {
  const cookieHeader = (await cookies()).toString();
  if (!cookieHeader.includes("lanyard_session=")) return null;
  const response = await fetch(`${API_URL}/v1/auth/me`, {
    headers: { cookie: cookieHeader, accept: "application/json" },
    cache: "no-store",
  });
  if (response.status === 401) return null;
  if (!response.ok) throw new Error(`the API answered ${response.status} to /auth/me`);
  return CurrentUserSchema.parse(await response.json());
});

/** The signed-in user for a page at `pathname`; redirects to login, or to the inbox when the
 * role may not open the page. */
export async function requireUser(
  pathname: string,
  roles?: readonly UserRole[],
): Promise<CurrentUser & SessionUser> {
  const user = await getCurrentUser();
  if (!user) redirect(`/login?next=${encodeURIComponent(pathname)}`);
  const allowed = roles ? roles.includes(user.role) : canOpen(user.role, pathname);
  if (!allowed) redirect("/inbox?denied=1");
  return user;
}
