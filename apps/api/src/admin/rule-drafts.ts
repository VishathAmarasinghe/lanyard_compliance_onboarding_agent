// Draft a client's rules from its policy, with a backtest (SPEC-36, ADR-0055).
//
//   POST /admin/clients/{id}/rule-drafts      start a draft: 202 {draft_id}
//   GET  /admin/clients/{id}/rule-drafts      the client's drafts, newest first
//   GET  /admin/rule-drafts/{id}              one draft: requirements, diff, backtests, trail
//   POST /admin/rule-drafts/{id}/discard      keep it for the record, marked discarded
//
// The API stores the request and publishes `rules.draft.requested` through its outbox; the
// workflow's knowledge role drafts, checks, diffs and backtests, writing steps with `pg_notify`
// on `lanyard_rule_draft`, which `/stream` turns into `rule_draft.changed` frames for the person
// who asked. Nothing here changes rules: a person opens the draft in the rules form and saves it
// through `PUT /admin/clients/{id}/rules` with `source_draft_id` (clients.ts), the only approval.
// Admins and compliance leads, the roles that edit rules, may start, read and discard drafts.
import { randomUUID } from "node:crypto";

import {
  ProblemSchema,
  RuleDraftAcceptedSchema,
  RuleDraftListSchema,
  RuleDraftRequestSchema,
  RuleDraftViewSchema,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import { ClientParams, iso, LEAD_OR_ADMIN, scope, UuidParams } from "./common.js";

export const RULE_DRAFT_QUEUE = "rules.draft.requested";
/** A draft still `drafting` after this long no longer blocks a new one (a lost worker). */
const STALE_MINUTES = 15;
const MAX_DOCUMENTS = 20;

/** The policy versions to draft from: the ones named, or every active one of the client. */
async function policyVersions(trx: Tx, clientId: string, ids: string[] | null) {
  let query = trx
    .selectFrom("knowledge_documents")
    .select(["id", "title", "version", "effective_date", "active", "status"])
    .where("scope", "=", clientId);
  if (ids) query = query.where("id", "in", ids);
  const rows = await query.orderBy("title").orderBy("effective_date", "desc").execute();
  if (ids) {
    const found = new Map(rows.map((r) => [r.id, r]));
    const errors = ids
      .map((id, index) => {
        const row = found.get(id);
        if (!row) return { path: `body.document_ids.${index}`, message: "not this client's" };
        if (!row.active || row.status !== "ready") {
          return { path: `body.document_ids.${index}`, message: "switched off or not indexed" };
        }
        return null;
      })
      .filter((e): e is { path: string; message: string } => e !== null);
    if (errors.length) {
      throw new HttpProblem(422, "Draft only from this client's active policy versions.", {
        errors,
      });
    }
    return ids.map((id) => found.get(id)!);
  }
  // Every active, indexed policy of the client: the newest active version of each document.
  const seen = new Set<string>();
  const chosen = rows.filter((r) => {
    if (!r.active || r.status !== "ready" || seen.has(r.title)) return false;
    seen.add(r.title);
    return true;
  });
  if (!chosen.length) {
    throw new HttpProblem(
      422,
      "This client has no active policy to draft from. Upload one on the Knowledge page first.",
    );
  }
  return chosen.slice(0, MAX_DOCUMENTS);
}

async function names(trx: Tx, ids: (string | null)[]) {
  const wanted = [...new Set(ids.filter((id): id is string => id !== null))];
  if (!wanted.length) return new Map<string, string>();
  const rows = await trx
    .selectFrom("users")
    .select(["id", "display_name"])
    .where("id", "in", wanted)
    .execute();
  return new Map(rows.map((r) => [r.id, r.display_name]));
}

const DRAFT_COLUMNS = [
  "id",
  "client_id",
  "status",
  "documents",
  "requested_by",
  "draft",
  "diff",
  "backtest",
  "error",
  "model_calls",
  "cost_usd",
  "saved_version",
  "saved_by",
  "created_at",
  "finished_at",
] as const;

const drafts = (trx: Tx) => trx.selectFrom("rule_drafts").select(DRAFT_COLUMNS);

type DraftRow = NonNullable<Awaited<ReturnType<ReturnType<typeof drafts>["executeTakeFirst"]>>>;

function summary(row: DraftRow, people: Map<string, string>) {
  const draft = (row.draft ?? null) as {
    requirements?: unknown[];
    conflicts?: unknown[];
  } | null;
  const backtest = (row.backtest ?? null) as { boundary_passed?: boolean } | null;
  return {
    draft_id: row.id,
    client_id: row.client_id,
    status: row.status,
    documents: Array.isArray(row.documents) ? row.documents : [],
    requested_by: row.requested_by,
    requested_by_name: row.requested_by ? (people.get(row.requested_by) ?? null) : null,
    requirements: draft?.requirements?.length ?? 0,
    conflicts: draft?.conflicts?.length ?? 0,
    boundary_passed: backtest?.boundary_passed ?? null,
    saved_version: row.saved_version,
    saved_by_name: row.saved_by ? (people.get(row.saved_by) ?? null) : null,
    error: row.error,
    created_at: iso(row.created_at),
    finished_at: iso(row.finished_at),
  };
}

async function oneDraft(trx: Tx, id: string): Promise<DraftRow> {
  const row = await drafts(trx).where("id", "=", id).executeTakeFirst();
  if (!row) throw new HttpProblem(404, "No such rule draft.");
  return row;
}

async function view(trx: Tx, row: DraftRow) {
  const steps = await trx
    .selectFrom("rule_draft_steps")
    .select(["seq", "kind", "label", "detail", "created_at"])
    .where("draft_id", "=", row.id)
    .orderBy("seq")
    .execute();
  const people = await names(trx, [row.requested_by, row.saved_by]);
  return RuleDraftViewSchema.parse({
    summary: summary(row, people),
    draft: row.draft ?? null,
    diff: Array.isArray(row.diff) ? row.diff : [],
    backtest: row.backtest ?? null,
    steps: steps.map((s) => ({ ...s, created_at: iso(s.created_at) })),
    model_calls: row.model_calls,
    cost_usd: row.cost_usd === null ? null : Number(row.cost_usd),
  });
}

export const ruleDraftRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.post(
    "/admin/clients/:id/rule-drafts",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Draft the client's rules from its policy; the draft streams on /stream",
        params: ClientParams,
        body: RuleDraftRequestSchema,
        response: {
          202: RuleDraftAcceptedSchema,
          400: ProblemSchema,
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
      const clientId = request.params.id;
      const draftId = await db.transaction(scope(auth), async (trx) => {
        const client = await trx
          .selectFrom("clients")
          .select(["id"])
          .where("id", "=", clientId)
          .forUpdate()
          .executeTakeFirst();
        if (!client) throw new HttpProblem(404, "No such client.");
        const busy = await trx
          .selectFrom("rule_drafts")
          .select(["id"])
          .where("client_id", "=", clientId)
          .where("status", "=", "drafting")
          .where("updated_at", ">", sql<Date>`now() - make_interval(mins => ${STALE_MINUTES})`)
          .executeTakeFirst();
        if (busy) {
          throw new HttpProblem(
            409,
            "A draft for this client is being made; open it from the Drafts panel.",
          );
        }
        const documents = await policyVersions(trx, clientId, request.body.document_ids ?? null);
        const id = randomUUID();
        await trx
          .insertInto("rule_drafts")
          .values({
            id,
            tenant_id: auth.tenantId,
            client_id: clientId,
            document_ids: documents.map((d) => d.id),
            documents: JSON.stringify(
              documents.map((d) => ({ document_id: d.id, title: d.title, version: d.version })),
            ),
            requested_by: auth.userId,
          })
          .execute();
        await writeOutbox(
          trx,
          buildEnvelope(
            RULE_DRAFT_QUEUE,
            { draft_id: id, kind: "draft" },
            { tenantId: auth.tenantId, idempotencyKey: `rules.draft:${id}` },
          ),
        );
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "rules.draft_requested",
          target: `client:${clientId}`,
          details: { draft_id: id, document_ids: documents.map((d) => d.id) },
        });
        return id;
      });
      reply.code(202);
      return RuleDraftAcceptedSchema.parse({ draft_id: draftId });
    },
  );

  app.get(
    "/admin/clients/:id/rule-drafts",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The client's rule drafts, newest first",
        params: ClientParams,
        response: { 200: RuleDraftListSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const rows = await drafts(trx)
          .where("client_id", "=", request.params.id)
          .orderBy("created_at", "desc")
          .limit(50)
          .execute();
        const people = await names(
          trx,
          rows.flatMap((r) => [r.requested_by, r.saved_by]),
        );
        return RuleDraftListSchema.parse({ items: rows.map((r) => summary(r, people)) });
      });
    },
  );

  app.get(
    "/admin/rule-drafts/:id",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "One rule draft: requirements with citations, diff, backtests and its trail",
        params: UuidParams,
        response: { 200: RuleDraftViewSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) =>
        view(trx, await oneDraft(trx, request.params.id)),
      );
    },
  );

  app.post(
    "/admin/rule-drafts/:id/discard",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Discard a rule draft; it stays on record (audited)",
        params: UuidParams,
        response: {
          200: RuleDraftViewSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const row = await oneDraft(trx, request.params.id);
        if (row.status === "saved") {
          throw new HttpProblem(409, `This draft was saved as version ${row.saved_version}.`);
        }
        if (row.status === "discarded") return view(trx, row);
        await trx
          .updateTable("rule_drafts")
          .set({
            status: "discarded",
            discarded_by: auth.userId,
            discarded_at: sql`now()`,
            updated_at: sql`now()`,
          })
          .where("id", "=", row.id)
          .where("status", "<>", "saved")
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "rules.draft_discarded",
          target: `client:${row.client_id}`,
          details: { draft_id: row.id, status_was: row.status },
        });
        return view(trx, await oneDraft(trx, row.id));
      });
    },
  );
};
