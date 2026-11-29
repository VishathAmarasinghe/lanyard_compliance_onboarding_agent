// A client's contacts, email wording and hand-off test (SPEC-31 build 2).
//
//   GET, POST /admin/clients/{id}/contacts         who at the client emails the agency; any
//   DELETE /admin/clients/{id}/contacts/{email}     contact may send a roster (R19-1)
//   GET, PUT /admin/clients/{id}/templates          per purpose: the built-in default in the
//                                                   client's tone, or custom wording
//   POST /admin/clients/{id}/handoff-test           a synthetic message to one destination
//
// Every change is audited in its own transaction (ADR-0039). Templates are data: a placeholder
// outside the allowed list is refused, so nothing a template says can reach the drafter as an
// instruction. The test send goes to the action runner over request and reply (ADR-0040), the
// only process that talks to email, Slack and spreadsheets; it is not a case action, so it
// never touches a case or the outbox, and it carries no personal data.
import { createHash } from "node:crypto";

import {
  ClientContactListSchema,
  ClientContactSchema,
  ClientTemplatesResponseSchema,
  ClientTemplatesUpdateSchema,
  HandoffTestRequestSchema,
  HandoffTestResponseSchema,
  ProblemSchema,
  type EmailPurpose,
  type Tone,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import type { RpcClient } from "../rpc/client.js";
import { currentSettings } from "./clients.js";
import { CLIENT_ID, canonical, ClientParams, iso, LEAD_OR_ADMIN, scope } from "./common.js";

export const ACTIONS_TEST_QUEUE = "rpc.actions.test";

/** The purposes a client may word itself (the rest are internal notices). */
export const EDITABLE_PURPOSES: EmailPurpose[] = [
  "candidate_request",
  "resend_request",
  "reminder",
  "welcome",
  "signoff_request",
];

/** The placeholders `render` fills (`lanyard_agent_tools.drafting.template_values` and
 * `actions/plan.py`); anything else stays as written and fails the draft's safety check. */
export const PLACEHOLDERS = [
  "candidate_first_name",
  "candidate_name",
  "role",
  "start_date",
  "case_id",
  "missing_items",
  "accepted_formats",
  "coordinator_name",
  "client_name",
  "signoff_link",
  "signoff_expires",
] as const;

/**
 * The built-in wording by tone, the same text as `DEFAULT_TEMPLATES` in
 * `tools/agent_tools/src/lanyard_agent_tools/drafting.py` (the workflow renders from that one;
 * this copy only shows it in the editor). `client-setup.test.ts` keeps the two in step.
 */
export const DEFAULT_TEMPLATES: Record<Tone, { subject: string; body: string }> = {
  friendly: {
    subject: "A few more documents for your start, {candidate_first_name}",
    body:
      "Hi {candidate_first_name},\n\nThanks for your documents! To get you ready for " +
      "your start as {role} on {start_date}, we still need:\n\n{missing_items}\n\nYou can " +
      "reply to this email with the files attached. We accept {accepted_formats}.\n\n" +
      "Thanks,\n{coordinator_name}\nTalentBridge",
  },
  formal: {
    subject: "Documents required before your start ({case_id})",
    body:
      "Dear {candidate_name},\n\nTo complete your onboarding for the {role} role, " +
      "starting on {start_date}, please provide the following:\n\n{missing_items}\n\n" +
      "Please reply to this email with the documents attached. Accepted formats: " +
      "{accepted_formats}.\n\nKind regards,\n{coordinator_name}\nTalentBridge",
  },
};

/** The built-in wording of the other purposes, the same text as `PURPOSE_DEFAULTS` in
 * `services/workflow/src/lanyard_workflow/actions/plan.py` (SPEC-31). */
export const PURPOSE_DEFAULTS: Partial<
  Record<EmailPurpose, Record<Tone, { subject: string; body: string }>>
> = {
  reminder: {
    friendly: {
      subject: "Friendly reminder: documents for your start, {candidate_first_name}",
      body: "Hi {candidate_first_name},\n\nJust a quick nudge: we are still waiting for the items below before your start on {start_date}.\n\n{missing_items}\n\nReply with the files attached whenever you are ready.\n\nThanks,\n{coordinator_name}\nTalentBridge",
    },
    formal: {
      subject: "Reminder: documents outstanding ({case_id})",
      body: "Dear {candidate_name},\n\nThe following items remain outstanding ahead of your start on {start_date}:\n\n{missing_items}\n\nYours sincerely,\n{coordinator_name}\nTalentBridge",
    },
  },
  welcome: {
    friendly: {
      subject: "You're all set, {candidate_first_name}!",
      body: "Hi {candidate_first_name},\n\nGreat news: everything is in order for your start as {role} on {start_date}. The team at {client_name} will be in touch with your first-day details.\n\nWelcome aboard,\n{coordinator_name}\nTalentBridge",
    },
    formal: {
      subject: "Onboarding complete ({case_id})",
      body: "Dear {candidate_name},\n\nYour onboarding for the {role} role is complete. {client_name} will contact you with your first-day arrangements for {start_date}.\n\nYours sincerely,\n{coordinator_name}\nTalentBridge",
    },
  },
  signoff_request: {
    friendly: {
      subject: "Sign-off requested: {candidate_name}, {role} ({case_id})",
      body: "Hello,\n\nTalentBridge has completed its checks for {candidate_name}, starting as {role} on {start_date}. Please review the summary and approve or reject using this link: {signoff_link}\n\nThe link can be used once and expires on {signoff_expires}.\n\nThanks,\n{coordinator_name}\nTalentBridge",
    },
    formal: {
      subject: "Sign-off requested: {candidate_name}, {role} ({case_id})",
      body: "Dear {client_name} HR,\n\nTalentBridge has completed its checks for {candidate_name}, starting as {role} on {start_date}. Please review the summary and approve or reject using this link: {signoff_link}\n\nThe link can be used once and expires on {signoff_expires}.\n\nYours sincerely,\n{coordinator_name}\nTalentBridge",
    },
  },
  client_handoff: {
    friendly: {
      subject: "Ready to start: {candidate_name}, {role} ({case_id})",
      body: "Hello,\n\n{candidate_name} is ready to start as {role} on {start_date}. Every requirement has been verified.\n\nThanks,\n{coordinator_name}\nTalentBridge",
    },
    formal: {
      subject: "Ready to start: {candidate_name}, {role} ({case_id})",
      body: "Dear {client_name} HR,\n\n{candidate_name} is ready to start as {role} on {start_date}. Every requirement has been verified.\n\nYours sincerely,\n{coordinator_name}\nTalentBridge",
    },
  },
};

const PLACEHOLDER = /\{([a-z_]+)\}/g;

/** Placeholders a text uses that `render` does not know. */
export function unknownPlaceholders(text: string): string[] {
  const known = new Set<string>(PLACEHOLDERS);
  return [...text.matchAll(PLACEHOLDER)]
    .map((m) => m[1] ?? "")
    .filter((name, i, all) => !known.has(name) && all.indexOf(name) === i);
}

export function templateSha(subject: string, body: string): string {
  return createHash("sha256").update(canonical({ subject, body })).digest("hex");
}

const ContactParams = z.strictObject({ id: CLIENT_ID, email: z.string().min(3).max(320) });

async function assertClient(trx: Tx, clientId: string): Promise<void> {
  const found = await trx
    .selectFrom("clients")
    .select("id")
    .where("id", "=", clientId)
    .executeTakeFirst();
  if (!found) throw new HttpProblem(404, "No such client.");
}

async function contacts(trx: Tx, clientId: string) {
  const rows = await trx
    .selectFrom("client_contacts")
    .select(["email", "name", "kind", "created_at"])
    .where("client_id", "=", clientId)
    .orderBy("name")
    .execute();
  return ClientContactListSchema.parse({
    items: rows.map((r) => ({
      email: r.email,
      name: r.name,
      kind: r.kind,
      created_at: iso(r.created_at),
    })),
  });
}

async function templates(trx: Tx, clientId: string) {
  const settings = await currentSettings(trx, clientId);
  const rows = await trx
    .selectFrom("email_templates")
    .select(["purpose", "subject", "body", "content_sha256"])
    .where("client_id", "=", clientId)
    .execute();
  const byPurpose = new Map(rows.map((r) => [r.purpose, r]));
  const fallbackOf = (purpose: EmailPurpose) =>
    PURPOSE_DEFAULTS[purpose]?.[settings.tone] ?? DEFAULT_TEMPLATES[settings.tone];
  return ClientTemplatesResponseSchema.parse({
    client_id: clientId,
    tone: settings.tone,
    placeholders: [...PLACEHOLDERS],
    items: EDITABLE_PURPOSES.map((purpose) => {
      const own = byPurpose.get(purpose);
      const fallback = fallbackOf(purpose);
      return {
        purpose,
        custom: own !== undefined,
        subject: own?.subject ?? fallback.subject,
        body: own?.body ?? fallback.body,
        default_subject: fallback.subject,
        default_body: fallback.body,
        content_sha256: own?.content_sha256 ?? null,
      };
    }),
  });
}

export const clientSetupRoutes: FastifyPluginAsyncZod<{ db: Database; rpc: RpcClient }> = async (
  app,
  { db, rpc },
) => {
  app.get(
    "/admin/clients/:id/contacts",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The client's contacts: who may send a roster",
        params: ClientParams,
        response: { 200: ClientContactListSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        await assertClient(trx, request.params.id);
        return contacts(trx, request.params.id);
      });
    },
  );

  app.post(
    "/admin/clients/:id/contacts",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Add a contact, or change a contact's name and kind (same email)",
        params: ClientParams,
        body: ClientContactSchema,
        response: {
          200: ClientContactListSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const clientId = request.params.id;
      const email = request.body.email.trim().toLowerCase();
      return db.transaction(scope(auth), async (trx) => {
        await assertClient(trx, clientId);
        // The unique index is on lower(email), so an existing contact is updated in place.
        const updated = await trx
          .updateTable("client_contacts")
          .set({ name: request.body.name.trim(), kind: request.body.kind })
          .where("client_id", "=", clientId)
          .where(sql`lower(email)`, "=", email)
          .executeTakeFirst();
        if (Number(updated.numUpdatedRows) === 0) {
          await trx
            .insertInto("client_contacts")
            .values({
              tenant_id: auth.tenantId,
              client_id: clientId,
              email,
              name: request.body.name.trim(),
              kind: request.body.kind,
            })
            .execute();
        }
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.contact_saved",
          target: `client:${clientId}`,
          // The address is not logged: the audit names the kind, never the person.
          details: { kind: request.body.kind },
        });
        return contacts(trx, clientId);
      });
    },
  );

  app.delete(
    "/admin/clients/:id/contacts/:email",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Remove a contact; their next spreadsheet goes to triage",
        params: ContactParams,
        response: { 200: ClientContactListSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const clientId = request.params.id;
      return db.transaction(scope(auth), async (trx) => {
        await assertClient(trx, clientId);
        const removed = await trx
          .deleteFrom("client_contacts")
          .where("client_id", "=", clientId)
          .where(sql`lower(email)`, "=", request.params.email.trim().toLowerCase())
          .executeTakeFirst();
        if (Number(removed.numDeletedRows) === 0) throw new HttpProblem(404, "No such contact.");
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.contact_removed",
          target: `client:${clientId}`,
        });
        return contacts(trx, clientId);
      });
    },
  );

  app.get(
    "/admin/clients/:id/templates",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Email wording per purpose: the default in the client's tone, or custom",
        params: ClientParams,
        response: { 200: ClientTemplatesResponseSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), (trx) => templates(trx, request.params.id));
    },
  );

  app.put(
    "/admin/clients/:id/templates",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Save custom wording, or go back to the default, for one or more purposes",
        params: ClientParams,
        body: ClientTemplatesUpdateSchema,
        response: {
          200: ClientTemplatesResponseSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const clientId = request.params.id;
      const errors: { path: string; message: string }[] = [];
      request.body.items.forEach((item, index) => {
        if (!EDITABLE_PURPOSES.includes(item.purpose)) {
          errors.push({
            path: `body.items.${index}.purpose`,
            message: "this email's wording is not editable",
          });
        }
        if (!item.custom) return;
        for (const field of ["subject", "body"] as const) {
          const value = item[field];
          if (!value?.trim()) {
            errors.push({ path: `body.items.${index}.${field}`, message: "is required" });
            continue;
          }
          const unknown = unknownPlaceholders(value);
          if (unknown.length) {
            errors.push({
              path: `body.items.${index}.${field}`,
              message: `unknown placeholder ${unknown.map((u) => `{${u}}`).join(", ")}`,
            });
          }
        }
        if (item.custom && !(item.body ?? "").includes("{missing_items}")) {
          if (item.purpose === "candidate_request" || item.purpose === "resend_request") {
            errors.push({
              path: `body.items.${index}.body`,
              message: "a document request must include {missing_items}",
            });
          }
        }
      });
      if (errors.length) {
        throw new HttpProblem(422, "The wording breaks a rule; nothing was saved.", { errors });
      }
      return db.transaction(scope(auth), async (trx) => {
        await assertClient(trx, clientId);
        const changed: string[] = [];
        for (const item of request.body.items) {
          if (!item.custom) {
            const removed = await trx
              .deleteFrom("email_templates")
              .where("client_id", "=", clientId)
              .where("purpose", "=", item.purpose)
              .executeTakeFirst();
            if (Number(removed.numDeletedRows) > 0) changed.push(`${item.purpose}:default`);
            continue;
          }
          const subject = (item.subject ?? "").trim();
          const body = (item.body ?? "").replace(/\r\n/g, "\n").trim();
          const sha = templateSha(subject, body);
          await trx
            .insertInto("email_templates")
            .values({
              tenant_id: auth.tenantId,
              client_id: clientId,
              purpose: item.purpose,
              subject,
              body,
              content_sha256: sha,
            })
            .onConflict((c) =>
              c.columns(["tenant_id", "client_id", "purpose"]).doUpdateSet({
                subject,
                body,
                content_sha256: sha,
                updated_at: sql`now()`,
              }),
            )
            .execute();
          changed.push(`${item.purpose}:${sha.slice(0, 12)}`);
        }
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.templates_saved",
          target: `client:${clientId}`,
          details: { changed },
        });
        return templates(trx, clientId);
      });
    },
  );

  app.post(
    "/admin/clients/:id/handoff-test",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Send a synthetic test message to one hand-off destination",
        params: ClientParams,
        body: HandoffTestRequestSchema,
        response: {
          200: HandoffTestResponseSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const clientId = request.params.id;
      await db.transaction(scope(auth), (trx) => assertClient(trx, clientId));
      const result = await rpc.request(
        ACTIONS_TEST_QUEUE,
        auth.tenantId,
        { client_id: clientId, destination: request.body.destination },
        HandoffTestResponseSchema,
      );
      await db.transaction(scope(auth), (trx) =>
        audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "client.handoff_tested",
          target: `client:${clientId}`,
          details: { destination: result.destination, ok: result.ok },
        }),
      );
      return result;
    },
  );
};
