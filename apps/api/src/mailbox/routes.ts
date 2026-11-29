// Settings → Email (SPEC-28, ADR-0045), admin only.
//
//   GET    /admin/mailbox                  the connection's status (never the token)
//   POST   /admin/mailbox/connect          start Google's OAuth flow: returns the URL to open
//   GET    /admin/mailbox/oauth/callback   Google's redirect: store the mailbox, back to the page
//   POST   /admin/mailbox/check            ask Gmail now, and repair or flag the status
//   DELETE /admin/mailbox                  stop the watch, revoke at Google, forget the token
//
// The callback is a top-level GET from Google, so the Lax session cookie arrives but the CSRF
// header cannot. It changes something only by consuming a `state` that this admin's session
// created a few minutes earlier (service.ts), and it always answers with a redirect.
import {
  MailboxConnectResponseSchema,
  MailboxConnectionViewSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole } from "../auth/plugin.js";
import { ADMIN } from "../admin/common.js";
import type { MailboxService } from "./service.js";

export const EMAIL_PAGE = "/admin/email";

const param = z.string().max(2000).optional();

/** Google's redirect parameters; Google may add others (`scope`, `authuser`, `iss`). */
const CallbackQuerySchema = z.object({
  state: param,
  code: param,
  error: z.string().max(200).optional(),
});

export const mailboxRoutes: FastifyPluginAsyncZod<{ mailbox: MailboxService }> = async (
  app,
  { mailbox },
) => {
  app.get(
    "/admin/mailbox",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The connected mailbox and whether it works",
        response: { 200: MailboxConnectionViewSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async () => mailbox.view(),
  );

  app.post(
    "/admin/mailbox/connect",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Start connecting a Gmail mailbox: open the returned URL to approve access",
        response: {
          200: MailboxConnectResponseSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request) => ({ authorize_url: await mailbox.start(authOf(request)) }),
  );

  app.get(
    "/admin/mailbox/oauth/callback",
    {
      schema: {
        tags: ["admin"],
        summary: "Google's redirect after the admin approves access (a browser redirect)",
        querystring: CallbackQuerySchema,
        response: { 303: z.null() },
      },
    },
    async (request, reply) => {
      const auth = request.auth;
      if (!auth) {
        // Signed out meanwhile: the state cannot be checked, so nothing is stored.
        return reply.redirect(`/login?next=${encodeURIComponent(EMAIL_PAGE)}`, 303);
      }
      const outcome =
        auth.role === "admin" ? await mailbox.complete(auth, request.query) : "invalid_state";
      request.log.info({ outcome }, "mailbox oauth callback");
      return reply.redirect(`${EMAIL_PAGE}?mailbox=${outcome}`, 303);
    },
  );

  app.post(
    "/admin/mailbox/check",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Check the mailbox now",
        response: {
          200: MailboxConnectionViewSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          502: ProblemSchema,
        },
      },
    },
    async (request) => mailbox.check(authOf(request)),
  );

  app.delete(
    "/admin/mailbox",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Disconnect the mailbox: stop the watch, revoke access, delete the stored sign-in",
        response: {
          200: MailboxConnectionViewSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => mailbox.disconnect(authOf(request)),
  );
};
