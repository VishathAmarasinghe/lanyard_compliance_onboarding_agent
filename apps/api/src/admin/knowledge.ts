// Knowledge and tools (SPEC-20 commits 2 and 3, R20-3, R20-4).
//
//   GET   /admin/knowledge            every policy version with its scan and ingestion status
//   PATCH /admin/knowledge/{id}       switch a version on or off (the ingestion worker does it)
//   POST  /admin/knowledge/search     a test search, exactly as the agent searches
//   GET   /admin/tools                the tool registry and the clients each tool is on for
//   PUT   /admin/tools/{name}/enablement   switch a tool on or off for one client
//
// Policy files are uploaded through `POST /intake/upload` with `purpose=policy` (R20-3), so they
// take the scan path like any file before the ingestion worker reads them (ASI06). Search and
// activation go to the ingestion worker over a request and reply queue (ADR-0040): it alone holds
// the Qdrant write key.
import {
  KnowledgeDocumentListSchema,
  KnowledgeDocumentSchema,
  KnowledgePatchSchema,
  KnowledgeSearchRequestSchema,
  KnowledgeSearchResponseSchema,
  ProblemSchema,
  ToolEnablementRequestSchema,
  ToolListResponseSchema,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import type { RpcClient } from "../rpc/client.js";
import { ADMIN, iso, LEAD_OR_ADMIN, scope, UuidParams } from "./common.js";

export const KNOWLEDGE_QUEUE = "rpc.knowledge";

const ToolParams = z.strictObject({ name: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/) });
const Activated = z.strictObject({ document_id: z.uuid(), active: z.boolean() });

export interface AdminRpcOptions {
  db: Database;
  rpc: RpcClient;
}

async function documents(trx: Tx) {
  const ingested = await trx
    .selectFrom("api_knowledge_documents")
    .selectAll()
    .orderBy("scope")
    .orderBy("title")
    .orderBy("effective_date", "desc")
    .execute();
  // Policy files not yet in the registry: still scanning, or refused by the scan.
  const pending = await trx
    .selectFrom("upload_files as f")
    .innerJoin("uploads as u", "u.id", "f.upload_id")
    .select(["f.id", "f.filename", "f.scan_status", "u.knowledge_scope", "f.created_at"])
    .where("u.purpose", "=", "policy")
    .where(({ not, exists, selectFrom }) =>
      not(
        exists(
          selectFrom("knowledge_documents as k")
            .select(sql`1`.as("one"))
            .whereRef("k.file_id", "=", "f.id"),
        ),
      ),
    )
    .where("f.created_at", ">", sql<Date>`now() - interval '30 days'`)
    .orderBy("f.created_at", "desc")
    .limit(50)
    .execute();
  return [
    ...pending.map((f) => ({
      document_id: f.id,
      scope: f.knowledge_scope ?? "shared",
      title: f.filename.slice(0, 200),
      version: f.scan_status === "failed" ? "refused by the scan" : "waiting for the scan",
      effective_date: iso(f.created_at)?.slice(0, 10),
      active: false,
      status:
        f.scan_status === "failed"
          ? "failed"
          : f.scan_status === "passed"
            ? "ingesting"
            : "scanning",
      uploaded_at: iso(f.created_at),
    })),
    ...ingested.map((d) => ({
      document_id: d.document_id,
      scope: d.scope,
      title: d.title,
      version: d.version,
      effective_date: d.effective_date,
      active: d.active ?? false,
      status: d.status,
      uploaded_at: iso(d.uploaded_at),
    })),
  ];
}

export const knowledgeAdminRoutes: FastifyPluginAsyncZod<AdminRpcOptions> = async (
  app,
  { db, rpc },
) => {
  app.get(
    "/admin/knowledge",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Policy versions with their scan and ingestion status and active flag",
        response: { 200: KnowledgeDocumentListSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const items = await db.transaction(scope(auth), documents);
      return KnowledgeDocumentListSchema.parse({ items, next_cursor: null });
    },
  );

  app.patch(
    "/admin/knowledge/:id",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Switch a policy version on or off for retrieval",
        params: UuidParams,
        body: KnowledgePatchSchema,
        response: {
          200: KnowledgeDocumentSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const visible = await db.transaction(scope(auth), (trx) =>
        trx
          .selectFrom("api_knowledge_documents")
          .select(["document_id"])
          .where("document_id", "=", request.params.id)
          .executeTakeFirst(),
      );
      if (!visible) throw new HttpProblem(404, "No such policy version.");
      await rpc.request(
        KNOWLEDGE_QUEUE,
        auth.tenantId,
        { op: "activate", document_id: request.params.id, active: request.body.active },
        Activated,
      );
      return db.transaction(scope(auth), async (trx) => {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: request.body.active ? "knowledge.activated" : "knowledge.deactivated",
          target: `knowledge:${request.params.id}`,
        });
        const row = await trx
          .selectFrom("api_knowledge_documents")
          .selectAll()
          .where("document_id", "=", request.params.id)
          .executeTakeFirstOrThrow();
        return KnowledgeDocumentSchema.parse({
          document_id: row.document_id,
          scope: row.scope,
          title: row.title,
          version: row.version,
          effective_date: row.effective_date,
          active: row.active ?? false,
          status: row.status,
          uploaded_at: iso(row.uploaded_at),
        });
      });
    },
  );

  app.post(
    "/admin/knowledge/search",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Try a retrieval query exactly as the agent would: ranked chunks with scores",
        body: KnowledgeSearchRequestSchema,
        response: {
          200: KnowledgeSearchResponseSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      if (request.body.scope !== "shared") {
        const client = await db.transaction(scope(auth), (trx) =>
          trx
            .selectFrom("clients")
            .select("id")
            .where("id", "=", request.body.scope)
            .executeTakeFirst(),
        );
        if (!client) throw new HttpProblem(422, "No such client to search.");
      }
      return rpc.request(
        KNOWLEDGE_QUEUE,
        auth.tenantId,
        { op: "search", request: request.body },
        KnowledgeSearchResponseSchema,
      );
    },
  );

  app.get(
    "/admin/tools",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The tool registry: risk, approval, version and per-client enablement",
        response: { 200: ToolListResponseSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction(scope(auth), (trx) =>
        trx.selectFrom("api_tools").selectAll().orderBy("name").execute(),
      );
      return ToolListResponseSchema.parse({
        items: rows.map((t) => ({
          name: t.name,
          description: (t.description ?? "").slice(0, 2000) || "No description.",
          version: t.version,
          risk: t.risk,
          approval: t.approval,
          timeout_s: Number(t.timeout_s ?? 1),
          enabled_for: t.enabled_for ?? [],
        })),
      });
    },
  );

  app.put(
    "/admin/tools/:name/enablement",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Switch a tool on or off for one client (no prompt changes needed)",
        params: ToolParams,
        body: ToolEnablementRequestSchema,
        response: {
          200: ToolListResponseSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { client_id: clientId, enabled } = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const tool = await trx
          .selectFrom("tools")
          .select(["name"])
          .where("name", "=", request.params.name)
          .executeTakeFirst();
        if (!tool) throw new HttpProblem(404, "No such tool.");
        const client = await trx
          .selectFrom("clients")
          .select("id")
          .where("id", "=", clientId)
          .executeTakeFirst();
        if (!client) throw new HttpProblem(404, "No such client.");
        await trx
          .insertInto("tool_enablement")
          .values({
            tenant_id: auth.tenantId,
            client_id: clientId,
            tool_name: request.params.name,
            enabled,
            updated_by: auth.userId,
          })
          .onConflict((c) =>
            c.columns(["tenant_id", "client_id", "tool_name"]).doUpdateSet({
              enabled,
              updated_by: auth.userId,
              updated_at: sql`now()`,
            }),
          )
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: enabled ? "tool.enabled" : "tool.disabled",
          target: `tool:${request.params.name}`,
          details: { client_id: clientId },
        });
        const rows = await trx.selectFrom("api_tools").selectAll().orderBy("name").execute();
        return ToolListResponseSchema.parse({
          items: rows.map((t) => ({
            name: t.name,
            description: (t.description ?? "").slice(0, 2000) || "No description.",
            version: t.version,
            risk: t.risk,
            approval: t.approval,
            timeout_s: Number(t.timeout_s ?? 1),
            enabled_for: t.enabled_for ?? [],
          })),
        });
      });
    },
  );
};
