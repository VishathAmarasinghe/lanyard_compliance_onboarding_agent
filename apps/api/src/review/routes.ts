// Review, corrections, right-to-work checks and approvals (SPEC-16 commit 4, R16-1 to R16-4).
//
//   POST /cases/{id}/review        one decision per reason, ask for more, withdraw, reject,
//                                  assign a placement (triage), name an unknown document
//   POST /cases/{id}/rtw-check     the coordinator's official UK right-to-work check
//   POST /cases/{id}/corrections   change one extracted value, with a reason
//   GET  /approvals                outbound actions waiting for a person
//   POST /approvals/{id}           approve, edit or reject one action
//   POST /approvals/batch          approve many drafted candidate requests at once
//   GET  /audit-samples            automatic Ready cases sampled for review (R16-6)
//   POST /audit-samples/{id}       record the reviewer's verdict on a sample
//
// Each decision becomes a `case.review_decided` message (see decisions.ts). The review screen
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
  EmailPurposeSchema,
  FieldCorrectionSchema,
  ProblemSchema,
  ReasonSchema,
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
import { CASE_ID, requireState, submitDecision, visibleCase, type CaseRow } from "./decisions.js";

const DECIDERS = ["coordinator", "compliance_lead", "admin"] as const;
const LEADS = new Set(["compliance_lead", "admin"]);
const OPEN = [
  "received",
  "checking",
  "waiting_on_candidate",
  "needs_review",
  "client_signoff",
  "ready",
];
const BATCHABLE_PURPOSES = new Set(["candidate_request", "reminder", "resend_request"]);

const CaseParams = z.strictObject({ id: z.string().regex(CASE_ID) });
const IdParams = z.strictObject({ id: z.uuid() });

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

/** Every reason in the packet decided exactly once (codes may repeat; counts must match). */
function checkCoverage(row: CaseRow, codes: string[]): void {
  const packet = z
    .array(ReasonSchema)
    .catch([])
    .parse(row.reasons ?? []);
  const want = new Map<string, number>();
  for (const reason of packet) want.set(reason.code, (want.get(reason.code) ?? 0) + 1);
  const got = new Map<string, number>();
  for (const code of codes) got.set(code, (got.get(code) ?? 0) + 1);
  const missing = [...want].filter(([code, n]) => got.get(code) !== n).map(([code]) => code);
  const extra = [...got.keys()].filter((code) => !want.has(code));
  if (missing.length || extra.length) {
    throw new HttpProblem(422, "Decide every reason in the review packet once, and only those.", {
      errors: [
        ...missing.map((code) => ({
          path: "body.decisions",
          message: `missing a decision for ${code}`,
        })),
        ...extra.map((code) => ({
          path: "body.decisions",
          message: `${code} is not in the packet`,
        })),
      ],
    });
  }
}

function requireLeadOnSecurity(row: CaseRow, auth: AuthContext): void {
  if (row.security_flag && !LEADS.has(auth.role)) {
    throw new HttpProblem(
      403,
      "A security issue froze this case; only the compliance lead decides it.",
    );
  }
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
      const decision = request.body;
      const result = await db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, request.params.id);
        switch (decision.kind) {
          case "decide_reasons":
            requireState(row, ["needs_review"], "Deciding the reasons");
            if (row.triage)
              throw new HttpProblem(409, "Choose the placement before deciding reasons.");
            requireLeadOnSecurity(row, auth);
            checkCoverage(
              row,
              decision.decisions.map((d) => d.reason_code),
            );
            break;
          case "ask_for_more": {
            requireState(row, ["needs_review"], "Asking for more");
            requireLeadOnSecurity(row, auth);
            const known = new Set(
              z
                .array(z.object({ requirement_id: z.string() }).loose())
                .catch([])
                .parse(row.items ?? [])
                .map((i) => i.requirement_id),
            );
            const unknown = decision.requirement_ids.filter((r) => known.size > 0 && !known.has(r));
            if (unknown.length) {
              throw new HttpProblem(
                422,
                `Not a required item of this case: ${unknown.join(", ")}.`,
              );
            }
            break;
          }
          case "withdraw":
          case "reject":
            requireState(row, OPEN, "Closing the case");
            break;
          case "assign_placement": {
            if (!row.triage)
              throw new HttpProblem(409, "Only a triage case needs a placement chosen.");
            const placement = await trx
              .selectFrom("api_placements")
              .select(["placement_id", "status"])
              .where("placement_id", "=", decision.placement_id)
              .executeTakeFirst();
            if (!placement)
              throw new HttpProblem(422, "That placement does not exist or is not yours.");
            break;
          }
          case "set_document_type": {
            requireState(row, OPEN, "Naming a document");
            const document = await trx
              .selectFrom("api_case_documents")
              .select(["document_id", "document_type"])
              .where("case_id", "=", request.params.id)
              .where("document_id", "=", decision.document_id)
              .executeTakeFirst();
            if (!document) throw new HttpProblem(422, "That document is not on this case.");
            if (document.document_type !== "unknown") {
              throw new HttpProblem(409, "Only an unknown document can be named.");
            }
            break;
          }
        }
        return submitDecision(trx, auth, row, decision);
      });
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
      const result = await db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, request.params.id);
        requireState(row, OPEN, "Recording a right-to-work check");
        if (row.country !== "GB") {
          throw new HttpProblem(409, "A right-to-work check is recorded only on UK placements.");
        }
        return submitDecision(trx, auth, row, {
          kind: "record_rtw_check",
          check: { ...request.body, checked_by: auth.userId },
        });
      });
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
      const result = await db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, request.params.id);
        requireState(row, OPEN, "Correcting a value");
        const extraction = await trx
          .selectFrom("api_case_extractions")
          .select(["extraction_id", "data"])
          .where("case_id", "=", request.params.id)
          .where("document_id", "=", request.body.document_id)
          .executeTakeFirst();
        if (!extraction) throw new HttpProblem(422, "That document has no reading on this case.");
        const field = request.body.field_path.split(/[.[]/)[0] ?? "";
        const data = (extraction.data as { data?: Record<string, unknown> } | null)?.data ?? {};
        if (!(field in data) || field === "document_type") {
          throw new HttpProblem(422, `${field} is not a field of that document.`, {
            errors: [{ path: "body.field_path", message: "no such field on the document" }],
          });
        }
        return submitDecision(
          trx,
          auth,
          row,
          {
            kind: "correct_field",
            correction: request.body,
          },
          {
            auditDetails: {
              document_id: request.body.document_id,
              field_path: request.body.field_path,
            },
          },
        );
      });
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
      const body = request.body;
      const result = await db.transaction(scope(auth), async (trx) => {
        const row = await trx
          .selectFrom("api_approvals")
          .selectAll()
          .where("approval_id", "=", request.params.id)
          .executeTakeFirst();
        if (!row) throw new HttpProblem(404, "No such approval.");
        if (row.status === "superseded")
          throw new HttpProblem(409, "A newer draft replaced this request; open the current one.");
        if (row.status !== "pending")
          throw new HttpProblem(409, `This action was already ${row.status}.`);
        if (body.decision === "edit" && row.action_type !== "send_email") {
          throw new HttpProblem(422, "Only an email can be edited before it is sent.");
        }
        const found = await caseVersion(trx, row.case_id ?? "");
        return submitDecision(
          trx,
          auth,
          found,
          {
            kind: "decide_approval",
            approval_id: request.params.id,
            batch_approval_id: null,
            decision: body,
          },
          { auditDetails: { approval_id: request.params.id, decision: body.decision } },
        );
      });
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
