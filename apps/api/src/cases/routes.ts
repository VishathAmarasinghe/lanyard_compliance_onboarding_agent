// GET /cases, GET /cases/{id}, GET /cases/{id}/record (architecture section 18, SPEC-05).
import {
  CaseDetailSchema,
  CaseListQuerySchema,
  CaseListResponseSchema,
  CaseRecordSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { decodeCursor, encodeCursor } from "./cursor.js";
import { toCaseDetail, toCaseSummary } from "./mappers.js";
import { toCaseRecord } from "./record.js";
import { getCaseDetail, listCases, sortKeyOf } from "./repository.js";

// Query strings arrive as text: coerce the two non-text parameters, then the contract validates.
const CaseListQueryString = CaseListQuerySchema.extend({
  attention: z.stringbool().default(false),
  limit: z.coerce.number().int().gte(1).lte(100).default(50),
});

const CaseParams = z.strictObject({
  id: z.string().regex(/^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/),
});

export const caseRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/cases",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "The inbox: cases in urgency order (priority, start date, time left)",
        querystring: CaseListQueryString,
        response: { 200: CaseListResponseSchema, 400: ProblemSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const query = request.query;
      const after = query.cursor ? decodeCursor(query.cursor) : null;
      const rows = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
        listCases(trx, query, after),
      );
      const page = rows.slice(0, query.limit);
      const last = page.at(-1);
      return {
        items: page.map((row) => toCaseSummary(row)),
        next_cursor: rows.length > query.limit && last ? encodeCursor(sortKeyOf(last)) : null,
      };
    },
  );

  app.get(
    "/cases/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "Everything the case page shows",
        params: CaseParams,
        response: { 200: CaseDetailSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
        getCaseDetail(trx, request.params.id),
      );
      // A case of a client the user may not see is indistinguishable from a missing one.
      if (!rows) throw new HttpProblem(404, "No such case.");
      return toCaseDetail(rows, request.log).detail;
    },
  );

  app.get(
    "/cases/:id/record",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "The case as one structured JSON record (CaseRecord)",
        params: CaseParams,
        response: {
          200: CaseRecordSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
        getCaseDetail(trx, request.params.id),
      );
      if (!rows) throw new HttpProblem(404, "No such case.");
      return toCaseRecord(rows, toCaseDetail(rows, request.log));
    },
  );
};
