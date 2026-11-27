// POST /auth/login, POST /auth/logout, GET /auth/me (architecture section 18).
import {
  CurrentUserSchema,
  LoginRequestSchema,
  LoginResponseSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import type { AuthService } from "./service.js";
import {
  authOf,
  clearSessionCookies,
  requireRole,
  setSessionCookies,
  type CookieSettings,
} from "./plugin.js";

export interface AuthRouteOptions {
  auth: AuthService;
  cookies: CookieSettings;
}

export const authRoutes: FastifyPluginAsyncZod<AuthRouteOptions> = async (app, options) => {
  app.post(
    "/auth/login",
    {
      schema: {
        tags: ["auth"],
        summary: "Sign in with email and password",
        body: LoginRequestSchema,
        response: { 200: LoginResponseSchema, 401: ProblemSchema, 429: ProblemSchema },
      },
    },
    async (request, reply) => {
      const result = await options.auth.login(
        request.body.email,
        request.body.password,
        request.ip,
      );
      setSessionCookies(reply, result, options.cookies);
      reply.header("cache-control", "no-store");
      return { user: result.user, csrf_token: result.csrfToken };
    },
  );

  app.post(
    "/auth/logout",
    {
      preValidation: requireRole(),
      schema: {
        tags: ["auth"],
        summary: "Sign out and revoke the session",
        response: { 204: z.null(), 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request, reply) => {
      await options.auth.logout(authOf(request), request.ip);
      clearSessionCookies(reply, options.cookies);
      return reply.code(204).send(null);
    },
  );

  app.get(
    "/auth/me",
    {
      preValidation: requireRole(),
      schema: {
        tags: ["auth"],
        summary: "The signed-in user and the clients they may see",
        response: { 200: CurrentUserSchema, 401: ProblemSchema },
      },
    },
    async (request, reply) => {
      reply.header("cache-control", "no-store");
      return options.auth.currentUser(authOf(request));
    },
  );
};
