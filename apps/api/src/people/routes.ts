// People: candidates and their placements (SPEC-31 build 3, R31-2).
//
//   GET   /people                     search by name, email or case ID; filter by client, status
//   POST  /people                     a candidate with a first placement
//   GET   /people/{id}                details (identity numbers masked), placements, cases
//   PATCH /people/{id}                name, email, phone
//   POST  /people/{id}/placements     another placement for the same person
//   PATCH /placements/{id}            dates, role, contract type, status, site, pay
//   POST  /people/import              a CSV or XLSX file, read as a roster for one client
//
// Coordinators see and change only their clients' people (the api_people* views apply the client
// rule); leads and admins see everyone. Reads come from the views; every write goes to the
// workflow over `rpc.people` (ADR-0040, ADR-0048), which holds the identity keys and writes the
// same rows as the roster importer: there is no second identity path here. Adding a placement
// never opens a case; the case starts when documents arrive. A CSV import is an upload like any
// other: scanned first, then imported by the roster importer onto the Batches page.
import { createHash } from "node:crypto";

import multipart from "@fastify/multipart";
import {
  PeopleImportResponseSchema,
  PeopleRpcResultSchema,
  PersonCreateSchema,
  PersonDetailSchema,
  PersonListResponseSchema,
  PersonUpdateSchema,
  PlacementCreateSchema,
  PlacementUpdateSchema,
  ProblemSchema,
  type PeopleRpcRequest,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { AuthContext } from "../auth/service.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import type { IntakeService } from "../intake/service.js";
import type { IncomingFile } from "../intake/types.js";
import type { RpcClient } from "../rpc/client.js";

export const PEOPLE_QUEUE = "rpc.people";
/** The roster importer's namespace (`roster/importer.py` NAMESPACE): the batch ID of an upload
 * file is uuid5(NAMESPACE, "batch:<upload>:<file>"), so the API knows it before the import. */
const ROSTER_NAMESPACE = "5f0c8a52-3e7b-4d1a-9c2f-8b6e4a1d7c35";
const IMPORT_WAIT_MS = 15_000;
const CASE_ID = /^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/;

const ListQuery = z.strictObject({
  q: z.string().trim().max(200).optional(),
  client_id: z
    .string()
    .regex(/^[a-z][a-z0-9_-]{0,62}$/)
    .optional(),
  status: z.enum(["active", "ready", "started", "completed", "withdrawn"]).optional(),
  limit: z.coerce.number().int().gte(1).lte(500).default(200),
});
const IdParams = z.strictObject({ id: z.uuid() });

const scope = (auth: AuthContext) => ({ tenantId: auth.tenantId, userId: auth.userId });
const iso = (value: unknown): string | null =>
  value == null ? null : new Date(value as string | Date).toISOString();
const day = (value: unknown): string | null =>
  value == null
    ? null
    : typeof value === "string"
      ? value.slice(0, 10)
      : new Date(value as Date).toISOString().slice(0, 10);

/** RFC 4122 version 5 (SHA-1, name-based) UUID. */
export function uuid5(namespace: string, name: string): string {
  const ns = Buffer.from(namespace.replace(/-/g, ""), "hex");
  const hash = createHash("sha1").update(ns).update(name, "utf8").digest();
  hash[6] = ((hash[6] ?? 0) & 0x0f) | 0x50;
  hash[8] = ((hash[8] ?? 0) & 0x3f) | 0x80;
  const hex = hash.subarray(0, 16).toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

async function assertClientVisible(trx: Tx, clientId: string): Promise<void> {
  const found = await trx
    .selectFrom("api_clients")
    .select("client_id")
    .where("client_id", "=", clientId)
    .executeTakeFirst();
  if (!found) throw new HttpProblem(404, "No such client.");
}

async function assertPersonVisible(trx: Tx, personId: string): Promise<void> {
  const found = await trx
    .selectFrom("api_people")
    .select("person_id")
    .where("person_id", "=", personId)
    .executeTakeFirst();
  if (!found) throw new HttpProblem(404, "No such person.");
}

async function placementsOf(trx: Tx, ids: string[]) {
  if (!ids.length) return [];
  return trx
    .selectFrom("api_people_placements")
    .selectAll()
    .where("candidate_id", "in", ids)
    .orderBy("start_date", "desc")
    .execute();
}

async function casesOf(trx: Tx, ids: string[]) {
  if (!ids.length) return [];
  return trx
    .selectFrom("api_people_cases")
    .selectAll()
    .where("candidate_id", "in", ids)
    .orderBy("updated_at", "desc")
    .execute();
}

function placementInfo(p: Awaited<ReturnType<typeof placementsOf>>[number]) {
  return {
    placement_id: p.placement_id,
    external_ref: p.external_ref,
    client_id: p.client_id,
    client_name: p.client_name,
    role: p.role,
    contract_type: p.contract_type,
    country: p.country,
    start_date: day(p.start_date),
    end_date: day(p.end_date),
    status: p.status,
    previous_placement_id: p.previous_placement_id,
    location: p.location,
    // Pay is sensitive (PRD F24): shown to staff here, never sent to Slack or logged.
    pay:
      p.pay_amount !== null && p.pay_currency !== null && p.pay_period !== null
        ? { amount: String(p.pay_amount), currency: p.pay_currency, period: p.pay_period }
        : null,
  };
}

async function detail(
  trx: Tx,
  personId: string,
  masked: { nic: string | null; passport: string | null },
) {
  const person = await trx
    .selectFrom("api_people")
    .selectAll()
    .where("person_id", "=", personId)
    .executeTakeFirst();
  if (!person?.person_id) throw new HttpProblem(404, "No such person.");
  const placements = await placementsOf(trx, [personId]);
  const cases = await casesOf(trx, [personId]);
  return PersonDetailSchema.parse({
    person_id: person.person_id,
    external_ref: person.external_ref,
    full_name: person.full_name,
    email: person.email,
    phone: person.phone,
    nic_masked: person.has_nic ? (masked.nic ?? "on file") : null,
    passport_masked: person.has_passport ? (masked.passport ?? "on file") : null,
    placements: placements.map(placementInfo),
    cases: cases.map((k) => ({
      case_id: k.case_id,
      state: k.state,
      client_id: k.client_id,
      placement_id: k.placement_id,
      updated_at: iso(k.updated_at),
    })),
    created_at: iso(person.created_at),
  });
}

export interface PeopleRouteOptions {
  db: Database;
  rpc: RpcClient;
  intake: IntakeService;
  maxFileBytes: number;
}

export const peopleRoutes: FastifyPluginAsyncZod<PeopleRouteOptions> = async (app, options) => {
  const { db, rpc, intake } = options;

  const write = (auth: AuthContext, body: PeopleRpcRequest) =>
    rpc.request(PEOPLE_QUEUE, auth.tenantId, body, PeopleRpcResultSchema);

  async function masked(auth: AuthContext, personId: string) {
    try {
      const result = await write(auth, { op: "masked", person_id: personId } as PeopleRpcRequest);
      return { nic: result.nic_masked ?? null, passport: result.passport_masked ?? null };
    } catch {
      // The view still says a number is on file; only its last characters are unavailable.
      return { nic: null, passport: null };
    }
  }

  app.get(
    "/people",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "People and their latest placement: search by name, email or case ID",
        querystring: ListQuery,
        response: { 200: PersonListResponseSchema, 401: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { q, client_id: clientId, status, limit } = request.query;
      return db.transaction(scope(auth), async (trx) => {
        let query = trx.selectFrom("api_people").selectAll();
        if (q && CASE_ID.test(q.toUpperCase())) {
          const owners = await trx
            .selectFrom("api_people_cases")
            .select("candidate_id")
            .where("case_id", "=", q.toUpperCase())
            .execute();
          const ids = owners.map((o) => o.candidate_id).filter((id): id is string => !!id);
          if (!ids.length) return PersonListResponseSchema.parse({ items: [] });
          query = query.where("person_id", "in", ids);
        } else if (q) {
          const like = `%${q.replace(/[\\%_]/g, (c) => `\\${c}`)}%`;
          query = query.where((eb) =>
            eb.or([eb("full_name", "ilike", like), eb("email", "ilike", like)]),
          );
        }
        if (clientId || status) {
          query = query.where("person_id", "in", (eb) => {
            let inner = eb.selectFrom("api_people_placements").select("candidate_id");
            if (clientId) inner = inner.where("client_id", "=", clientId);
            if (status) inner = inner.where("status", "=", status);
            return inner;
          });
        }
        const people = await query.orderBy("updated_at", "desc").limit(limit).execute();
        const ids = people.map((p) => p.person_id).filter((id): id is string => !!id);
        const placements = await placementsOf(trx, ids);
        const cases = await casesOf(trx, ids);
        return PersonListResponseSchema.parse({
          items: people.map((p) => {
            const own = placements.filter(
              (x) => x.candidate_id === p.person_id && (!clientId || x.client_id === clientId),
            );
            const latest = own[0];
            const theirs = cases.filter((k) => k.candidate_id === p.person_id);
            const kase =
              (latest && theirs.find((k) => k.placement_id === latest.placement_id)) ?? theirs[0];
            return {
              person_id: p.person_id,
              full_name: p.full_name,
              email: p.email,
              client_id: latest?.client_id ?? null,
              client_name: latest?.client_name ?? null,
              role: latest?.role ?? null,
              start_date: day(latest?.start_date),
              placement_status: latest?.status ?? null,
              case_id: kase?.case_id ?? null,
              case_state: kase?.state ?? null,
              placements: own.length,
            };
          }),
        });
      });
    },
  );

  app.post(
    "/people",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "Add a person with a first placement (no case until documents arrive)",
        body: PersonCreateSchema,
        response: {
          201: PersonDetailSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      if (body.identity_number && !body.identity_kind) {
        throw new HttpProblem(422, "Say whether the identity number is a NIC or a passport.", {
          errors: [{ path: "body.identity_kind", message: "is required with an identity number" }],
        });
      }
      await db.transaction(scope(auth), (trx) =>
        assertClientVisible(trx, body.placement.client_id),
      );
      const result = await write(auth, { op: "create", person: body } as PeopleRpcRequest);
      const view = await db.transaction(scope(auth), async (trx) => {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "person.created",
          target: `person:${result.person_id}`,
          details: {
            client_id: body.placement.client_id,
            placement_id: result.placement_id ?? null,
            returning: result.returning,
          },
        });
        return detail(trx, result.person_id, { nic: null, passport: null });
      });
      reply.code(201);
      return view;
    },
  );

  app.get(
    "/people/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "A person: details (identity numbers masked), placements and cases",
        params: IdParams,
        response: { 200: PersonDetailSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      await db.transaction(scope(auth), (trx) => assertPersonVisible(trx, request.params.id));
      const hidden = await masked(auth, request.params.id);
      return db.transaction(scope(auth), (trx) => detail(trx, request.params.id, hidden));
    },
  );

  app.patch(
    "/people/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "Change a person's name, email or phone",
        params: IdParams,
        body: PersonUpdateSchema,
        response: {
          200: PersonDetailSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const id = request.params.id;
      await db.transaction(scope(auth), (trx) => assertPersonVisible(trx, id));
      const fields = Object.fromEntries(
        Object.entries(request.body).filter(([, value]) => value !== null && value !== undefined),
      );
      await write(auth, {
        op: "update_person",
        person_id: id,
        person_update: fields,
      } as PeopleRpcRequest);
      return db.transaction(scope(auth), async (trx) => {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "person.updated",
          target: `person:${id}`,
          details: { fields: Object.keys(fields) },
        });
        return detail(trx, id, { nic: null, passport: null });
      });
    },
  );

  app.post(
    "/people/:id/placements",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "Add another placement for a person",
        params: IdParams,
        body: PlacementCreateSchema,
        response: {
          201: PersonDetailSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const id = request.params.id;
      await db.transaction(scope(auth), async (trx) => {
        await assertPersonVisible(trx, id);
        await assertClientVisible(trx, request.body.client_id);
      });
      const result = await write(auth, {
        op: "add_placement",
        person_id: id,
        placement: request.body,
      } as PeopleRpcRequest);
      const view = await db.transaction(scope(auth), async (trx) => {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "placement.created",
          target: `person:${id}`,
          details: { client_id: request.body.client_id, placement_id: result.placement_id },
        });
        return detail(trx, id, { nic: null, passport: null });
      });
      reply.code(201);
      return view;
    },
  );

  app.patch(
    "/placements/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["people"],
        summary: "Change a placement's dates, role, contract type, status, site or pay",
        params: IdParams,
        body: PlacementUpdateSchema,
        response: {
          200: PersonDetailSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const id = request.params.id;
      const placement = await db.transaction(scope(auth), (trx) =>
        trx
          .selectFrom("api_people_placements")
          .select(["candidate_id", "client_id"])
          .where("placement_id", "=", id)
          .executeTakeFirst(),
      );
      if (!placement?.candidate_id) throw new HttpProblem(404, "No such placement.");
      // Only the fields given change: a missing or null field keeps its value.
      const fields = Object.fromEntries(
        Object.entries(request.body).filter(([, value]) => value !== null && value !== undefined),
      );
      await write(auth, {
        op: "update_placement",
        placement_id: id,
        placement_update: fields,
      } as PeopleRpcRequest);
      return db.transaction(scope(auth), async (trx) => {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "placement.updated",
          target: `placement:${id}`,
          details: { fields: Object.keys(fields), status: request.body.status ?? null },
        });
        return detail(trx, placement.candidate_id!, { nic: null, passport: null });
      });
    },
  );

  // ------------------------------------------------------------------- POST /people/import
  await app.register(async (upload) => {
    await upload.register(multipart, {
      throwFileSizeLimit: false,
      limits: { fileSize: options.maxFileBytes, files: 1, fields: 4, fieldSize: 200, parts: 6 },
    });

    upload.post(
      "/people/import",
      {
        preValidation: requireRole(...STAFF),
        schema: {
          tags: ["people"],
          summary:
            "Import placements from a CSV or XLSX file (roster columns), scanned first; lands on Batches",
          consumes: ["multipart/form-data"],
          response: {
            200: PeopleImportResponseSchema,
            202: PeopleImportResponseSchema,
            400: ProblemSchema,
            401: ProblemSchema,
            404: ProblemSchema,
            413: ProblemSchema,
            415: ProblemSchema,
            422: ProblemSchema,
          },
        },
      },
      async (request, reply) => {
        const auth = authOf(request);
        if (!request.isMultipart())
          throw new HttpProblem(415, "Send the file as multipart/form-data.");
        let clientId = "";
        let file: IncomingFile | null = null;
        for await (const part of request.parts()) {
          if (part.type === "field") {
            if (part.fieldname === "client_id") clientId = String(part.value).trim();
            continue;
          }
          const data = await part.toBuffer();
          file = {
            filename: part.filename,
            contentType: part.mimetype,
            data,
            source: "manual_upload",
            inline: false,
            truncated: part.file.truncated,
          };
        }
        if (!/^[a-z][a-z0-9_-]{0,62}$/.test(clientId)) {
          throw new HttpProblem(400, "Choose the client the file is for.", {
            errors: [{ path: "body.client_id", message: "is required" }],
          });
        }
        if (!file) throw new HttpProblem(400, "The import has no file.");
        if (file.truncated) throw new HttpProblem(413, "The file is too large.");
        if (!/\.(csv|xlsx)$/i.test(file.filename)) {
          throw new HttpProblem(422, "Import a .csv or .xlsx file with the roster columns.", {
            errors: [{ path: "body.file", message: "must be a .csv or .xlsx file" }],
          });
        }
        await db.transaction(scope(auth), (trx) => assertClientVisible(trx, clientId));
        const outcome = await intake.ingestUpload({
          purpose: "case",
          files: [file],
          uploadedBy: auth.userId,
          placementId: null,
          caseId: null,
          scope: null,
          rosterClientId: clientId,
        });
        const accepted = outcome.files.find((f) => f.status === "queued_for_scan");
        if (!accepted) {
          throw new HttpProblem(
            422,
            `The file was refused: ${outcome.files[0]?.reason?.replaceAll("_", " ") ?? "not accepted"}.`,
          );
        }
        const batchId = uuid5(ROSTER_NAMESPACE, `batch:${outcome.uploadId}:${accepted.file_id}`);
        await db.transaction(scope(auth), (trx) =>
          audit(trx, {
            tenantId: auth.tenantId,
            actor: auth.userId,
            action: "people.imported",
            target: `batch:${batchId}`,
            details: { client_id: clientId, upload_id: outcome.uploadId },
          }),
        );
        // The scan and the import usually take a few seconds: wait a little for the counts.
        const deadline = Date.now() + IMPORT_WAIT_MS;
        while (Date.now() < deadline) {
          const batch = await db.transaction(scope(auth), (trx) =>
            trx
              .selectFrom("api_batches")
              .selectAll()
              .where("batch_id", "=", batchId)
              .executeTakeFirst(),
          );
          if (batch && (batch.status === "completed" || batch.status === "failed")) {
            const rows = await db.transaction(scope(auth), (trx) =>
              trx
                .selectFrom("api_batch_rows")
                .select(["status", sql<number>`count(*)`.as("n")])
                .where("batch_id", "=", batchId)
                .groupBy("status")
                .execute(),
            );
            const count = (status: string) => Number(rows.find((r) => r.status === status)?.n ?? 0);
            return PeopleImportResponseSchema.parse({
              batch_id: batchId,
              status: batch.status,
              rows: batch.row_count ?? 0,
              placements: count("case_created") + count("flagged"),
              merged: count("merged_duplicate"),
              flagged: count("flagged"),
              invalid: count("invalid"),
            });
          }
          await new Promise((resolve) => setTimeout(resolve, 500));
        }
        reply.code(202);
        return PeopleImportResponseSchema.parse({
          batch_id: batchId,
          status: "scanning",
          rows: 0,
          placements: 0,
          merged: 0,
          flagged: 0,
          invalid: 0,
        });
      },
    );
  });
};
