// Route protection before rendering (SPEC-08 commit 2). An optimistic check, as the Next.js
// guide recommends: no session cookie goes to the login page; admin paths also ask the API for
// the user's role. Pages check again through the session DAL, and the API checks every call.
import { NextResponse, type NextRequest } from "next/server";

import { PUBLIC_PATHS, rolesFor } from "@/lib/access";

const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:4000";

function toLogin(request: NextRequest): NextResponse {
  const url = new URL("/login", request.url);
  url.searchParams.set("next", request.nextUrl.pathname);
  return NextResponse.redirect(url);
}

export async function proxy(request: NextRequest): Promise<NextResponse> {
  const { pathname } = request.nextUrl;
  if (PUBLIC_PATHS.some((path) => pathname === path)) return NextResponse.next();
  if (!request.cookies.has("lanyard_session")) return toLogin(request);

  if (pathname.startsWith("/admin")) {
    const response = await fetch(`${API_URL}/v1/auth/me`, {
      headers: { cookie: request.headers.get("cookie") ?? "", accept: "application/json" },
      cache: "no-store",
    });
    if (response.status === 401) return toLogin(request);
    if (response.ok) {
      const user = (await response.json()) as { role?: string };
      if (!rolesFor(pathname).some((role) => role === user.role)) {
        return NextResponse.redirect(new URL("/inbox?denied=1", request.url));
      }
    }
  }
  return NextResponse.next();
}

export const config = {
  // Everything except the API (proxied to it), Next.js assets and public files.
  matcher: ["/((?!v1/|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|ico|txt)$).*)"],
};
