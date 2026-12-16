// Review, corrections, right-to-work checks and approvals (SPEC-16 commit 4, R16-1 to R16-4).
//
//   POST /cases/{id}/review        one decision per reason, ask for more, withdraw, reject,
//                                  assign a placement (triage), name an unknown document
//   POST /cases/{id}/rtw-check     the coordinator's official UK right-to-work check
//   POST /cases/{id}/corrections   change one extracted value, with a reason
//   POST /cases/{id}/rescan        check the case again, keeping or re-reading (SPEC-35)
//   POST /cases/{id}/documents/{document_id}/rescan   read one document again (SPEC-35)
//   POST /cases/{id}/client-actions/{action_id}/run   run a client's mapped MCP action (SPEC-32)
//   GET  /approvals                outbound actions waiting for a person
//   POST /approvals/{id}           approve, edit or reject one action
//   POST /approvals/batch          approve many drafted candidate requests at once
//   GET  /audit-samples            automatic Ready cases sampled for review (R16-6)
//   POST /audit-samples/{id}       record the reviewer's verdict on a sample
//
// Each decision becomes a `case.review_decided` message (see decisions.ts). The case actions
// live in actions.ts, shared with the copilot's confirm route (SPEC-35). The review screen
// has no "approve all": a case review must decide every reason in the packet on its own (ASI09).
// Batch approval exists only for templated candidate requests, never for a sign-off request or
// a write to a client's system.
import {
  ApprovalDecisionSchema,
  ApprovalListResponseSchema,
  ApprovalSummarySchema,
  AuditSampleListSchema,
  BatchApprovalRequestSchema,
  BatchApprovalResponseSchema,
  CaseReviewDecisionSchema,
  DecisionAcceptedSchema,
  DocumentRescanRequestSchema,
  EmailPurposeSchema,
  FieldCorrectionSchema,
  CaseClientActionListSchema,
  ProblemSchema,
  RescanRequestSchema,
  RtwCheckRequestSchema,
  SendEmailActionSchema,
} from "@lanyard/ts-common/contracts";
import { sql, type Selectable } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { AuthContext } from "../auth/service.js";
import type { Database, Tx } from "../db/database.js";
import type { ApiApprovals } from "../db/schema.generated.js";
import { HttpProblem } from "../http/problem.js";
import { uuidv7 } from "../ids.js";
import {
  correctField,
  DECIDERS,
  decideApproval,
  decideCase,
  recordRtwCheck,
  rescanCase,
  rescanDocument,
  runClientAction,
} from "./actions.js";
import { CASE_ID, submitDecision, visibleCase, type CaseRow } from "./decisions.js";

const BATCHABLE_PURPOSES = new Set(["candidate_request", "reminder", "resend_request"]);

const CaseParams = z.strictObject({ id: z.string().regex(CASE_ID) });
const IdParams = z.strictObject({ id: z.uuid() });
const DocumentParams = z.strictObject({ id: z.string().regex(CASE_ID), documentId: z.uuid() });

const ApprovalQueryString = z.strictObject({
  status: z
    .enum(["pending", "approved", "edited", "rejected", "sent", "superseded"])
    .default("pending"),
  client_id: z
    .string()
    .regex(/^[a-z][a-z0-9_-]{0,62}$/)
    .optional(),
  email_purpose: EmailPurposeSchema.optional(),
  case_id: z.string().regex(CASE_ID).optional(),
  cursor: z.string().min(1).max(500).optional(),
  limit: z.coerce.number().int().gte(1).lte(200).default(50),
});

const AuditVerdictBody = z.strictObject({
  verdict: z.enum(["correct", "wrong_ready"]),
  note: z.string().min(1).max(2000).nullable().default(null),
});

type ApprovalRow = Selectable<ApiApprovals>;
type ApprovalSummary = z.output<typeof ApprovalSummarySchema>;

const scope = (auth: AuthContext) => ({ tenantId: auth.tenantId, userId: auth.userId });

function isBatchable(row: ApprovalRow): boolean {
  return (
    row.status === "pending" &&
    row.templated === true &&
    row.action_type === "send_email" &&
    row.recipient === "candidate" &&
    BATCHABLE_PURPOSES.has(row.email_purpose ?? "")
  );
}

/** The approval as the contract shows it, with the email exactly as it would be sent. */
export function toApprovalSummary(row: ApprovalRow): ApprovalSummary {
  const payload = (row.payload ?? {}) as Record<string, unknown>;
  const action = SendEmailActionSchema.safeParse(payload.action);
  const edited = payload.edited as { subject?: string; body_text?: string } | undefined;
  const preview = action.success
    ? {
        to: action.data.to,
        cc: action.data.cc,
        subject: edited?.subject ?? action.data.subject,
        body_text: edited?.body_text ?? action.data.body_text,
      }
    : null;
  return ApprovalSummarySchema.parse({
    approval_id: row.approval_id,
    case_id: row.case_id,
    client_id: row.client_id,
    candidate_name: row.candidate_name,
    action_type: row.action_type,
    email_purpose: row.email_purpose,
    recipient: row.recipient,
    status: row.status,
    templated: row.templated ?? false,
    batchable: isBatchable(row),
    summary: typeof payload.summary === "string" ? payload.summary : null,
    preview,
    created_at: row.created_at ? new Date(row.created_at).toISOString() : null,
    decided_at: row.decided_at ? new Date(row.decided_at).toISOString() : null,
  });
}

function encodeCursor(row: ApprovalRow): string {
  return Buffer.from(
    JSON.stringify([new Date(row.created_at ?? 0).toISOString(), row.approval_id]),
  ).toString("base64url");
}

function decodeCursor(cursor: string): [string, string] {
  try {
    const value: unknown = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
    if (
      Array.isArray(value) &&
      value.length === 2 &&
      typeof value[0] === "string" &&
      !Number.isNaN(Date.parse(value[0])) &&
      typeof value[1] === "string" &&
      /^[0-9a-f-]{36}$/.test(value[1])
    ) {
      return [value[0], value[1]];
    }
  } catch {
    // fall through
  }
  throw new HttpProblem(400, "The cursor is not valid; start again from the first page.");
}

async function caseVersion(trx: Tx, caseId: string): Promise<CaseRow> {
  return visibleCase(trx, caseId);
}

export const reviewRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.post(
    "/cases/:id/review",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary:
          "Decide a case: one decision per reason, or ask for more, withdraw, reject, triage",
        params: CaseParams,
        body: CaseReviewDecisionSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        decideCase(trx, auth, request.params.id, request.body),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.post(
    "/cases/:id/rtw-check",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Record the official UK right-to-work check (Lanyard never performs it)",
        params: CaseParams,
        body: RtwCheckRequestSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        recordRtwCheck(trx, auth, request.params.id, request.body),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.post(
    "/cases/:id/corrections",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Correct one extracted value, with a reason; dependent checks run again",
        params: CaseParams,
        body: FieldCorrectionSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        correctField(trx, auth, request.params.id, request.body),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.post(
    "/cases/:id/rescan",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Check the case again: keep the readings (recheck) or read every document again",
        params: CaseParams,
        body: RescanRequestSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        rescanCase(trx, auth, request.params.id, request.body),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.get(
    "/cases/:id/client-actions",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "The client's hand-off actions this case can run now (SPEC-32)",
        params: CaseParams,
        response: {
          200: CaseClientActionListSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, request.params.id);
        if (!row.client_id) return { items: [] };
        const client = await trx
          .selectFrom("clients")
          .select(["settings"])
          .where("id", "=", row.client_id)
          .executeTakeFirst();
        const raw = (client?.settings as { mcp_actions?: unknown[] } | null)?.mcp_actions ?? [];
        return CaseClientActionListSchema.parse({
          items: raw.map((a) => {
            const action = a as Record<string, unknown>;
            return {
              action_id: action.action_id,
              label: action.label,
              connection: action.connection,
              tool: action.tool,
              trigger: action.trigger ?? "ready",
              approval: action.approval ?? "approval_required",
            };
          }),
        });
      });
    },
  );

  app.post(
    "/cases/:id/client-actions/:actionId/run",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Run one of the client's hand-off actions on this case now (inputs from the case)",
        params: z.strictObject({
          id: CaseParams.shape.id,
          actionId: z.string().regex(/^[a-z][a-z0-9_-]{0,62}$/),
        }),
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        runClientAction(trx, auth, request.params.id, request.params.actionId),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.post(
    "/cases/:id/documents/:documentId/rescan",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Read one document again with its current type, then check the case",
        params: DocumentParams,
        body: DocumentRescanRequestSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        rescanDocument(
          trx,
          auth,
          request.params.id,
          request.params.documentId,
          request.body.reason,
        ),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.get(
    "/approvals",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["approvals"],
        summary: "Outbound actions waiting for a person (filter by client and template)",
        querystring: ApprovalQueryString,
        response: { 200: ApprovalListResponseSchema, 400: ProblemSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const q = request.query;
      const rows = await db.transaction(scope(auth), (trx) => {
        let select = trx.selectFrom("api_approvals").selectAll().where("status", "=", q.status);
        if (q.client_id) select = select.where("client_id", "=", q.client_id);
        if (q.email_purpose) select = select.where("email_purpose", "=", q.email_purpose);
        if (q.case_id) select = select.where("case_id", "=", q.case_id);
        if (q.cursor) {
          const [at, id] = decodeCursor(q.cursor);
          select = select.where(
            sql<boolean>`(created_at, approval_id) > (${at}::timestamptz, ${id}::uuid)`,
          );
        }
        return select
          .orderBy("created_at")
          .orderBy("approval_id")
          .limit(q.limit + 1)
          .execute();
      });
      const page = rows.slice(0, q.limit);
      const last = page.at(-1);
      return {
        items: page.map(toApprovalSummary),
        next_cursor: rows.length > q.limit && last ? encodeCursor(last) : null,
      };
    },
  );

  app.post(
    "/approvals/batch",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["approvals"],
        summary: "Approve many drafted candidate requests at once (each keeps its own audit entry)",
        body: BatchApprovalRequestSchema,
        response: {
          200: BatchApprovalResponseSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const ids = request.body.approval_ids;
      const batchId = uuidv7();
      await db.transaction(scope(auth), async (trx) => {
        const rows = await trx
          .selectFrom("api_approvals")
          .selectAll()
          .where("approval_id", "in", ids)
          .execute();
        if (rows.length !== ids.length)
          throw new HttpProblem(404, "An approval in the batch does not exist.");
        const decided = rows.filter((r) => r.status !== "pending");
        if (decided.length) {
          throw new HttpProblem(409, "Every approval in a batch must still be waiting.", {
            errors: decided.map((r) => ({
              path: "body.approval_ids",
              message: `${r.approval_id} is ${r.status}`,
            })),
          });
        }
        const refused = rows.filter((r) => !isBatchable(r));
        if (refused.length) {
          throw new HttpProblem(
            422,
            "A batch may hold only drafted candidate requests rendered from a template; sign-off " +
              "requests and writes to a client's system each need their own approval.",
            {
              errors: refused.map((r) => ({
                path: "body.approval_ids",
                message: `${r.approval_id} (${r.email_purpose ?? r.action_type}) cannot be batch-approved`,
              })),
            },
          );
        }
        const versions = new Map<string, CaseRow>();
        for (const row of rows) {
          const caseId = row.case_id ?? "";
          const found = versions.get(caseId) ?? (await caseVersion(trx, caseId));
          versions.set(caseId, found);
          await submitDecision(
            trx,
            auth,
            found,
            {
              kind: "decide_approval",
              approval_id: row.approval_id ?? "",
              batch_approval_id: batchId,
              decision: {
                decision: "approve",
                edited_email: null,
                reject_reason_code: null,
                note: null,
              },
            },
            { auditDetails: { approval_id: row.approval_id, batch_approval_id: batchId } },
          );
        }
        // The batch is one coordinator touch for the metrics (R16-4).
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "approval.batch",
          target: `batch:${batchId}`,
          details: { approvals: ids.length },
        });
      });
      return { batch_approval_id: batchId, approval_ids: ids };
    },
  );

  app.post(
    "/approvals/:id",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["approvals"],
        summary: "Approve, edit or reject one outbound action",
        params: IdParams,
        body: ApprovalDecisionSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), (trx) =>
        decideApproval(trx, auth, request.params.id, request.body),
      );
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );

  app.get(
    "/audit-samples",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Automatic Ready cases sampled for review after the fact",
        response: { 200: AuditSampleListSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction(scope(auth), (trx) =>
        trx
          .selectFrom("api_audit_samples")
          .selectAll()
          .orderBy("sampled_at", "desc")
          .limit(200)
          .execute(),
      );
      return AuditSampleListSchema.parse({
        items: rows.map((r) => ({
          sample_id: r.sample_id,
          case_id: r.case_id,
          client_id: r.client_id,
          candidate_name: r.candidate_name,
          sampled_at: r.sampled_at ? new Date(r.sampled_at).toISOString() : null,
          verdict: r.verdict,
        })),
      });
    },
  );

  app.post(
    "/audit-samples/:id",
    {
      preValidation: requireRole(...DECIDERS),
      schema: {
        tags: ["review"],
        summary: "Record whether a sampled automatic Ready was right",
        params: IdParams,
        body: AuditVerdictBody,
        response: { 204: z.null(), 401: ProblemSchema, 404: ProblemSchema, 409: ProblemSchema },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      await db.transaction(scope(auth), async (trx) => {
        const visible = await trx
          .selectFrom("api_audit_samples")
          .select(["sample_id", "verdict"])
          .where("sample_id", "=", request.params.id)
          .executeTakeFirst();
        if (!visible) throw new HttpProblem(404, "No such sample.");
        if (visible.verdict) throw new HttpProblem(409, "This sample already has a verdict.");
        await trx
          .updateTable("audit_samples")
          .set({
            verdict: request.body.verdict,
            note: request.body.note,
            reviewed_by: auth.userId,
            reviewed_at: new Date(),
          })
          .where("id", "=", request.params.id)
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: `audit_sample.${request.body.verdict}`,
          target: `audit_sample:${request.params.id}`,
        });
      });
      return reply.code(204).send(null);
    },
  );
};
