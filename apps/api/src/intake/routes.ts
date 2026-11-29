// POST /webhooks/email and POST /intake/upload (architecture section 18, SPEC-06).
import multipart from "@fastify/multipart";
import {
  AcceptedSchema,
  ProblemSchema,
  UploadResponseSchema,
  type UserRole,
} from "@lanyard/ts-common/contracts";
import type { FastifyRequest } from "fastify";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import {
  SIGNATURE_HEADER,
  TIMESTAMP_HEADER,
  TestWebhookPayloadSchema,
  parseTestPayload,
  verifySignature,
} from "./adapters/test-adapter.js";
import { notificationFromPush, PushBodySchema, type PushVerifier } from "./adapters/gmail/push.js";
import { MailboxBusyError, type GmailSync } from "./adapters/gmail/sync.js";
import { MalformedEmailError } from "./mime.js";
import type { IntakeService } from "./service.js";
import type { IncomingFile } from "./types.js";

export interface IntakeRouteOptions {
  db: Database;
  intake: IntakeService;
  mode: "test" | "pull" | "push";
  /** The signed test adapter; accepted in any mode when set (SPEC-28: smoke tests, eval). */
  hmacSecret?: string;
  replayWindowSeconds: number;
  webhookMaxBodyBytes: number;
  maxFileBytes: number;
  maxFiles: number;
  mailbox: string;
  push?: { verifier: PushVerifier; sync: GmailSync };
}

declare module "fastify" {
  interface FastifyRequest {
    rawBody?: string;
  }
}

const POLICY_ROLES = new Set<UserRole>(["compliance_lead", "admin"]);
const UUID = z.uuid();
const CASE_ID = z.string().regex(/^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/);
const SCOPE = z.string().regex(/^[a-z][a-z0-9_-]{0,62}$/);

/** The non-file fields of the upload form (multipart, so not a JSON contract body). */
const UploadFieldsSchema = z
  .strictObject({
    purpose: z.enum(["case", "policy"]).default("case"),
    placement_id: UUID.optional(),
    case_id: CASE_ID.optional(),
    scope: SCOPE.optional(),
    // A policy's version and effective date, used when the document has no control block
    // (SPEC-31): an empty field means "read it from the document".
    version: z
      .string()
      .trim()
      .max(50)
      .regex(/^[A-Za-z0-9][A-Za-z0-9._-]*$/, "letters, digits, dots and dashes")
      .optional()
      .or(z.literal("").transform(() => undefined)),
    effective_date: z.iso
      .date()
      .optional()
      .or(z.literal("").transform(() => undefined)),
  })
  .superRefine((fields, context) => {
    if (fields.purpose === "policy" && !fields.scope) {
      context.addIssue({
        code: "custom",
        path: ["scope"],
        message: "a policy upload needs a scope",
      });
    }
    if (fields.purpose === "policy" && (fields.placement_id || fields.case_id)) {
      context.addIssue({
        code: "custom",
        path: ["purpose"],
        message: "a policy upload names no case",
      });
    }
    if (fields.purpose === "case" && (fields.version || fields.effective_date)) {
      context.addIssue({
        code: "custom",
        path: ["version"],
        message: "only policy uploads have a version and effective date",
      });
    }
    if (fields.purpose === "case" && fields.scope) {
      context.addIssue({
        code: "custom",
        path: ["scope"],
        message: "only policy uploads have a scope",
      });
    }
  });

async function readUpload(
  request: FastifyRequest,
): Promise<{ fields: Record<string, string>; files: IncomingFile[] }> {
  const fields: Record<string, string> = {};
  const files: IncomingFile[] = [];
  for await (const part of request.parts()) {
    if (part.type === "field") {
      if (part.valueTruncated)
        throw new HttpProblem(400, `The ${part.fieldname} field is too long.`);
      fields[part.fieldname] = String(part.value);
      continue;
    }
    const data = await part.toBuffer();
    files.push({
      filename: part.filename,
      contentType: part.mimetype,
      data,
      source: "manual_upload",
      inline: false,
      truncated: part.file.truncated,
    });
  }
  return { fields, files };
}

export const intakeRoutes: FastifyPluginAsyncZod<IntakeRouteOptions> = async (app, options) => {
  // ------------------------------------------------------------------- POST /webhooks/email
  await app.register(async (webhook) => {
    // Keep the exact bytes: the HMAC is computed over the raw body, not a re-serialisation.
    webhook.removeContentTypeParser("application/json");
    webhook.addContentTypeParser(
      "application/json",
      { parseAs: "string", bodyLimit: options.webhookMaxBodyBytes },
      (request, body, done) => {
        request.rawBody = body as string;
        try {
          done(null, JSON.parse(body as string));
        } catch {
          done(new HttpProblem(400, "The body is not valid JSON."), undefined);
        }
      },
    );

    // A request carrying the test adapter's signature is a test-adapter email; any other request
    // in push mode is a Pub/Sub push. Both kinds can arrive in push mode (SPEC-28).
    const isPush = (request: FastifyRequest) =>
      options.mode === "push" && request.headers[SIGNATURE_HEADER] === undefined;
    const bodySchema =
      options.mode !== "push"
        ? TestWebhookPayloadSchema
        : options.hmacSecret
          ? z.union([PushBodySchema, TestWebhookPayloadSchema])
          : PushBodySchema;

    webhook.post(
      "/webhooks/email",
      {
        bodyLimit: options.webhookMaxBodyBytes,
        // Authenticate before validating, so an unsigned caller learns nothing from the schema.
        preValidation: async (request) => {
          if (isPush(request)) {
            if (!options.push) throw new HttpProblem(503, "Push intake is not configured.");
            await options.push.verifier.verify(request.headers.authorization);
            return;
          }
          if (!options.hmacSecret) {
            throw new HttpProblem(404, "Email arrives by pull in this mode, not by webhook.");
          }
          const header = (name: string) => {
            const value = request.headers[name];
            return Array.isArray(value) ? value[0] : value;
          };
          verifySignature({
            secret: options.hmacSecret,
            body: request.rawBody ?? "",
            timestamp: header(TIMESTAMP_HEADER),
            signature: header(SIGNATURE_HEADER),
            windowSeconds: options.replayWindowSeconds,
          });
        },
        schema: {
          tags: ["intake"],
          summary: "Inbound email: the test adapter (HMAC) or a Gmail Pub/Sub push (OIDC)",
          body: bodySchema,
          response: {
            202: AcceptedSchema,
            204: z.null(),
            400: ProblemSchema,
            401: ProblemSchema,
            413: ProblemSchema,
            422: ProblemSchema,
            503: ProblemSchema,
          },
        },
      },
      async (request, reply) => {
        if (isPush(request) && options.push) {
          const notification = notificationFromPush(request.body);
          try {
            const outcome = await options.push.sync.process(notification);
            request.log.info({ outcome }, "gmail notification handled");
          } catch (error) {
            if (error instanceof MailboxBusyError) {
              throw new HttpProblem(503, "The mailbox is being synchronised; retry later.", {
                headers: { "retry-after": "5" },
              });
            }
            throw error;
          }
          return reply.code(204).send(null);
        }
        const payload = TestWebhookPayloadSchema.parse(request.body);
        let email;
        try {
          email = await parseTestPayload(payload, options.mailbox);
        } catch (error) {
          if (error instanceof MalformedEmailError) throw new HttpProblem(422, error.message);
          throw error;
        }
        const outcome = await options.intake.ingestEmail(email, { provider: "test" });
        request.log.info({ outcome: outcome.status }, "inbound email handled");
        return reply.code(202).send({ status: "accepted", id: outcome.emailId });
      },
    );
  });

  // -------------------------------------------------------------------- POST /intake/upload
  await app.register(async (upload) => {
    await upload.register(multipart, {
      throwFileSizeLimit: false,
      limits: {
        fileSize: options.maxFileBytes,
        // Files past `maxFiles` are recorded as rejected; this is only the hard stop.
        files: options.maxFiles * 2 + 10,
        fields: 10,
        fieldSize: 1024,
        parts: options.maxFiles * 2 + 20,
      },
    });

    upload.post(
      "/intake/upload",
      {
        preValidation: requireRole(...STAFF),
        schema: {
          tags: ["intake"],
          summary: "Manual upload (multipart): files for a case, or a policy document",
          consumes: ["multipart/form-data"],
          response: {
            202: UploadResponseSchema,
            400: ProblemSchema,
            401: ProblemSchema,
            403: ProblemSchema,
            404: ProblemSchema,
            409: ProblemSchema,
            413: ProblemSchema,
          },
        },
      },
      async (request, reply) => {
        const auth = authOf(request);
        if (!request.isMultipart())
          throw new HttpProblem(415, "Send the files as multipart/form-data.");
        const { fields, files } = await readUpload(request);
        const parsed = UploadFieldsSchema.safeParse(fields);
        if (!parsed.success) {
          throw new HttpProblem(400, "The upload form is not valid.", {
            errors: parsed.error.issues.map((issue) => ({
              path: `body.${issue.path.join(".") || "form"}`,
              message: issue.message,
            })),
          });
        }
        const form = parsed.data;
        if (files.length === 0) throw new HttpProblem(400, "The upload has no files.");
        if (form.purpose === "policy" && !POLICY_ROLES.has(auth.role)) {
          throw new HttpProblem(403, "Only the compliance lead or an admin may upload policies.");
        }
        await assertTargetVisible(options.db, auth, form);

        const outcome = await options.intake.ingestUpload({
          purpose: form.purpose,
          files,
          uploadedBy: auth.userId,
          placementId: form.placement_id ?? null,
          caseId: form.case_id ?? null,
          scope: form.scope ?? null,
          policyVersion: form.version ?? null,
          policyEffectiveDate: form.effective_date ?? null,
        });
        return reply.code(202).send({
          upload_id: outcome.uploadId,
          case_id: outcome.caseId,
          files: outcome.files,
        });
      },
    );
  });
};

/** The placement, case or policy scope must exist and be visible to the uploader. */
async function assertTargetVisible(
  db: Database,
  auth: { tenantId: string; userId: string },
  form: z.output<typeof UploadFieldsSchema>,
): Promise<void> {
  await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, async (trx) => {
    if (form.placement_id) {
      const placement = await trx
        .selectFrom("api_placements")
        .select("placement_id")
        .where("placement_id", "=", form.placement_id)
        .executeTakeFirst();
      if (!placement) throw new HttpProblem(404, "No such placement.");
    }
    if (form.case_id) {
      const found = await trx
        .selectFrom("api_case_detail")
        .select(["state", "placement_id"])
        .where("case_id", "=", form.case_id)
        .executeTakeFirst();
      if (!found) throw new HttpProblem(404, "No such case.");
      if (found.state === "closed") throw new HttpProblem(409, "The case is closed.");
      if (form.placement_id && found.placement_id && found.placement_id !== form.placement_id) {
        throw new HttpProblem(409, "The case belongs to a different placement.");
      }
    }
    if (form.scope && form.scope !== "shared") {
      const client = await trx
        .selectFrom("api_clients")
        .select("client_id")
        .where("client_id", "=", form.scope)
        .executeTakeFirst();
      if (!client) throw new HttpProblem(404, "No such client.");
    }
  });
}
