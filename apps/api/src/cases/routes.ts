// GET /cases, GET /cases/{id}, GET /cases/{id}/record (architecture section 18, SPEC-05), and
// GET /cases/{id}/documents/{docId}/url: a short-lived signed link to a clean file (R17-1).
import {
  CaseDetailSchema,
  CaseListQuerySchema,
  CaseListResponseSchema,
  CaseRecordSchema,
  ProblemSchema,
  SignedUrlResponseSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import type { CleanUrlSigner } from "../storage/signer.js";
import { decodeCursor, decodeNewestCursor, encodeCursor, encodeNewestCursor } from "./cursor.js";
import { toCaseDetail, toCaseSummary } from "./mappers.js";
import { toCaseRecord } from "./record.js";
import { getCaseDetail, listCases, listNewestCases, newestKeyOf, sortKeyOf } from "./repository.js";

// Query strings arrive as text: coerce the two non-text parameters, then the contract validates.
const CaseListQueryString = CaseListQuerySchema.extend({
  attention: z.stringbool().default(false),
  limit: z.coerce.number().int().gte(1).lte(100).default(50),
});

const CaseParams = z.strictObject({
  id: z.string().regex(/^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/),
});

const DocumentParams = CaseParams.extend({ docId: z.uuid() });
const DocumentQuery = z.object({ part: z.uuid().optional() });

const PartKeys = z.array(
  z.object({ file_id: z.string(), filename: z.string(), clean_key: z.string().nullable() }).loose(),
);

/** One photo of a document across photos, by its file ID; none when it is not a part. */
export function partFile(
  parts: unknown,
  fileId: string,
): { clean_key: string | null; filename: string } | undefined {
  const parsed = PartKeys.safeParse(parts);
  return parsed.success ? parsed.data.find((p) => p.file_id === fileId) : undefined;
}

export interface CaseRouteOptions {
  db: Database;
  signer: CleanUrlSigner;
  /** The trace link's URL, with {trace_id} (SPEC-21 R21-2); empty: no link. */
  traceUrlTemplate?: string;
}

export const caseRoutes: FastifyPluginAsyncZod<CaseRouteOptions> = async (
  app,
  { db, signer, traceUrlTemplate = "" },
) => {
  app.get(
    "/cases",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary:
          "The inbox: urgency order (triage, priority, start date, time left) or newest first",
        querystring: CaseListQueryString,
        response: { 200: CaseListResponseSchema, 400: ProblemSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const query = request.query;
      const scope = { tenantId: auth.tenantId, userId: auth.userId };
      const newest = query.sort === "newest";
      const rows = newest
        ? await db.transaction(scope, (trx) =>
            listNewestCases(trx, query, query.cursor ? decodeNewestCursor(query.cursor) : null),
          )
        : await db.transaction(scope, (trx) =>
            listCases(trx, query, query.cursor ? decodeCursor(query.cursor) : null),
          );
      const page = rows.slice(0, query.limit);
      const last = page.at(-1);
      const more = rows.length > query.limit && last;
      return {
        items: page.map((row) => toCaseSummary(row)),
        next_cursor: more
          ? newest
            ? encodeNewestCursor(newestKeyOf(last))
            : encodeCursor(sortKeyOf(last))
          : null,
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
      return toCaseDetail(rows, request.log, new Date(), traceUrlTemplate).detail;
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
      return toCaseRecord(rows, toCaseDetail(rows, request.log, new Date(), traceUrlTemplate));
    },
  );

  app.get(
    "/cases/:id/documents/:docId/url",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "A short-lived signed link to a document's clean copy (the viewer loads it)",
        params: DocumentParams,
        querystring: DocumentQuery,
        response: { 200: SignedUrlResponseSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const document = await db.transaction(
        { tenantId: auth.tenantId, userId: auth.userId },
        (trx) =>
          trx
            .selectFrom("api_case_documents")
            .select(["clean_key", "filename", "parts"])
            .where("case_id", "=", request.params.id)
            .where("document_id", "=", request.params.docId)
            .executeTakeFirst(),
      );
      // Another client's case, a deleted file, a file that never passed: all look the same.
      if (!document?.clean_key) throw new HttpProblem(404, "No such document.");
      // A document across photos (SPEC-37): `?part=<file_id>` opens one of its photos.
      const target = request.query.part
        ? partFile(document.parts, request.query.part)
        : { clean_key: document.clean_key, filename: document.filename };
      if (!target?.clean_key) throw new HttpProblem(404, "No such document.");
      const link = await signer.sign(target.clean_key, target.filename ?? "document");
      return { url: link.url, expires_at: link.expiresAt.toISOString() };
    },
  );
};
