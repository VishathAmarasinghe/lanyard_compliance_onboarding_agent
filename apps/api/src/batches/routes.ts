// Roster batches (SPEC-19 commit 2): GET /batches and GET /batches/{id}.
//
// Read through the api_batches and api_batch_rows views, which already limit rows to the clients
// the user may see. A row's display name and errors are text from the roster file: shown as
// text, never evaluated (a formula cell stays a string, R19-2).
import {
  BatchDetailSchema,
  BatchListResponseSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { Selectable } from "kysely";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { Database } from "../db/database.js";
import type { ApiBatchRows, ApiBatches } from "../db/schema.generated.js";
import { HttpProblem } from "../http/problem.js";

const ListQuery = z.strictObject({
  client_id: z
    .string()
    .regex(/^[a-z][a-z0-9_-]{0,62}$/)
    .optional(),
  cursor: z.string().min(1).max(500).optional(),
  limit: z.coerce.number().int().gte(1).lte(100).default(25),
});
const IdParams = z.strictObject({ id: z.uuid() });

const iso = (value: unknown): string | null =>
  value == null ? null : new Date(value as string | Date).toISOString();

function summary(row: Selectable<ApiBatches>) {
  return {
    batch_id: row.batch_id,
    client_id: row.client_id,
    client_name: row.client_name,
    filename: row.filename,
    row_count: row.row_count ?? 0,
    status: row.status,
    cases_created: Number(row.cases_created ?? 0),
    merged: Number(row.merged ?? 0),
    flagged: Number(row.flagged ?? 0),
    invalid: Number(row.invalid ?? 0),
    by_state: (row.by_state ?? {}) as Record<string, number>,
    created_at: iso(row.created_at),
    completed_at: iso(row.completed_at),
  };
}

function batchRow(row: Selectable<ApiBatchRows>) {
  const errors = Array.isArray(row.errors) ? row.errors.filter((e) => typeof e === "string") : [];
  return {
    row_number: row.row_number,
    status: row.status,
    display_name: row.display_name,
    errors: (errors as string[]).map((e) => e.slice(0, 2000)),
    flags: row.flags ?? [],
    case_id: row.case_id,
    case_state: row.case_state,
    merged_into_row: row.merged_into_row,
    returning: row.returning ?? false,
  };
}

function encodeCursor(row: Selectable<ApiBatches>): string {
  return Buffer.from(JSON.stringify([iso(row.created_at), row.batch_id])).toString("base64url");
}

function decodeCursor(cursor: string): [string, string] {
  try {
    const value: unknown = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
    if (
      Array.isArray(value) &&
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

export const batchRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/batches",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["batches"],
        summary: "Roster imports, newest first, with their progress",
        querystring: ListQuery,
        response: { 200: BatchListResponseSchema, 400: ProblemSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const q = request.query;
      const rows = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) => {
        let select = trx.selectFrom("api_batches").selectAll();
        if (q.client_id) select = select.where("client_id", "=", q.client_id);
        if (q.cursor) {
          const [at, id] = decodeCursor(q.cursor);
          select = select.where(
            sql<boolean>`(created_at, batch_id) < (${at}::timestamptz, ${id}::uuid)`,
          );
        }
        return select
          .orderBy("created_at", "desc")
          .orderBy("batch_id", "desc")
          .limit(q.limit + 1)
          .execute();
      });
      const page = rows.slice(0, q.limit);
      const last = page.at(-1);
      return BatchListResponseSchema.parse({
        items: page.map(summary),
        next_cursor: rows.length > q.limit && last ? encodeCursor(last) : null,
      });
    },
  );

  app.get(
    "/batches/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["batches"],
        summary: "One roster import and every row: the case it became, or why not",
        params: IdParams,
        response: { 200: BatchDetailSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const found = await db.transaction(
        { tenantId: auth.tenantId, userId: auth.userId },
        async (trx) => {
          const batch = await trx
            .selectFrom("api_batches")
            .selectAll()
            .where("batch_id", "=", request.params.id)
            .executeTakeFirst();
          if (!batch) return null;
          const rows = await trx
            .selectFrom("api_batch_rows")
            .selectAll()
            .where("batch_id", "=", request.params.id)
            .orderBy("row_number")
            .execute();
          return { batch, rows };
        },
      );
      if (!found) throw new HttpProblem(404, "No such batch.");
      return BatchDetailSchema.parse({ ...summary(found.batch), rows: found.rows.map(batchRow) });
    },
  );
};
