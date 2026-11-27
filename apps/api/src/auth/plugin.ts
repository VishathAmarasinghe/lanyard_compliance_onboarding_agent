// Request authentication, CSRF and role checks.
//
// A global hook reads the session cookie and sets `request.auth` (or null). Routes opt in with
// `requireRole(...)`, which answers 401 without a session, 403 for the wrong role, and checks the
// CSRF header on every unsafe method. The CSRF token is also in a readable cookie, so the web
// app can send it after a reload; the server compares it with the hash stored on the session.
import type {} from "@fastify/cookie";
import type { UserRole } from "@lanyard/ts-common/contracts";
import type { FastifyReply, FastifyRequest } from "fastify";
import fp from "fastify-plugin";

import { HttpProblem } from "../http/problem.js";
import { tokensMatch, type AuthContext, type AuthService } from "./service.js";

export const SESSION_COOKIE = "lanyard_session";
export const CSRF_COOKIE = "lanyard_csrf";
export const CSRF_HEADER = "x-csrf-token";

declare module "fastify" {
  interface FastifyRequest {
    auth: AuthContext | null;
  }
}

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

export interface CookieSettings {
  secure: boolean;
}

export function setSessionCookies(
  reply: FastifyReply,
  tokens: { sessionToken: string; csrfToken: string; expiresAt: Date },
  settings: CookieSettings,
): void {
  const base = { path: "/", secure: settings.secure, expires: tokens.expiresAt };
  reply.setCookie(SESSION_COOKIE, tokens.sessionToken, {
    ...base,
    httpOnly: true,
    sameSite: "lax",
  });
  reply.setCookie(CSRF_COOKIE, tokens.csrfToken, { ...base, httpOnly: false, sameSite: "strict" });
}

export function clearSessionCookies(reply: FastifyReply, settings: CookieSettings): void {
  reply.clearCookie(SESSION_COOKIE, { path: "/", secure: settings.secure, httpOnly: true });
  reply.clearCookie(CSRF_COOKIE, { path: "/", secure: settings.secure });
}

export const authPlugin = fp<{ auth: AuthService }>(
  async (app, options) => {
    app.decorateRequest("auth", null);
    app.addHook("onRequest", async (request) => {
      const token = request.cookies[SESSION_COOKIE];
      request.auth = token ? await options.auth.authenticate(token) : null;
    });
  },
  { name: "lanyard-auth", dependencies: ["@fastify/cookie"] },
);

function assertCsrf(request: FastifyRequest, auth: AuthContext): void {
  if (SAFE_METHODS.has(request.method)) return;
  const header = request.headers[CSRF_HEADER];
  const token = Array.isArray(header) ? header[0] : header;
  if (!token || !tokensMatch(token, auth.csrfTokenHash)) {
    throw new HttpProblem(403, "The CSRF token is missing or does not match this session.");
  }
}

/**
 * A guard that requires a session, one of `roles` (any role when empty) and, on unsafe methods,
 * the CSRF token. Use it as a route's `preValidation` hook, so an anonymous caller never learns
 * anything from body validation, and the idempotency check (a `preHandler`) runs after it.
 */
export function requireRole(...roles: UserRole[]): (request: FastifyRequest) => Promise<void> {
  const allowed = new Set(roles);
  return async function guard(request: FastifyRequest): Promise<void> {
    const auth = request.auth;
    if (!auth) throw new HttpProblem(401, "Sign in to continue.");
    if (allowed.size > 0 && !allowed.has(auth.role)) {
      throw new HttpProblem(403, "Your role may not use this endpoint.");
    }
    assertCsrf(request, auth);
  };
}

/** The authenticated context inside a guarded handler. */
export function authOf(request: FastifyRequest): AuthContext {
  if (!request.auth) throw new HttpProblem(401, "Sign in to continue.");
  return request.auth;
}

export const STAFF: UserRole[] = ["coordinator", "compliance_lead", "admin"];
