// Knowledge and tools (SPEC-20 commits 2 and 3, R20-3, R20-4).
//
//   GET   /admin/knowledge            every policy version with its scan and ingestion status
//   PATCH /admin/knowledge/{id}       switch a version on or off (the ingestion worker does it)
//   DELETE /admin/knowledge/{id}      delete a switched-off version no case decision relied on
//                                     (the ingestion worker does it; migration 0015)
//   POST  /admin/knowledge/search     a test search, exactly as the agent searches
//   GET   /admin/knowledge/{id}/content   a version's original file (signed link) and its
//                                     indexed text, chunk by chunk (the ingestion worker reads it)
//   GET   /admin/tools                the tool registry and each tool's effective state per client
//   PUT   /admin/tools/{name}/enablement   switch a tool on or off for one client (an explicit
//                                     override, true or false; a locked tool has no switch)
//
// Policy files are uploaded through `POST /intake/upload` with `purpose=policy` (R20-3), so they
// take the scan path like any file before the ingestion worker reads them (ASI06). Search and
// activation go to the ingestion worker over a request and reply queue (ADR-0040): it alone holds
// the Qdrant write key.
import {
  KnowledgeChunkViewSchema,
  KnowledgeDocumentContentSchema,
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
import type { CleanUrlSigner } from "../storage/signer.js";
import { ADMIN, iso, LEAD_OR_ADMIN, scope, UuidParams } from "./common.js";
import { mcpServers } from "./mcp.js";
import { effectiveState } from "./tool-state.js";

export const KNOWLEDGE_QUEUE = "rpc.knowledge";

const ToolParams = z.strictObject({ name: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/) });
const Activated = z.strictObject({ document_id: z.uuid(), active: z.boolean() });
const DeleteReply = z.union([
  z.strictObject({
    document_id: z.uuid(),
    deleted: z.literal(true),
    collections: z.array(z.string()),
  }),
  z.strictObject({
    document_id: z.uuid(),
    deleted: z.literal(false),
    reason: z.enum(["not_found", "not_allowed", "in_use"]),
    message: z.string(),
  }),
]);

/** Every tool with its effective state for each client (SPEC-30 build 3, `tool-state.ts`). */
async function toolList(trx: Tx) {
  // One transaction holds one connection, so the reads run one after another.
  const tools = await trx.selectFrom("tools").selectAll().orderBy("name").execute();
  const clients = await trx
    .selectFrom("clients")
    .select(["id", "settings"])
    .orderBy("id")
    .execute();
  const overrides = await trx
    .selectFrom("tool_enablement")
    .select(["client_id", "tool_name", "enabled"])
    .where("tool_name", "is not", null)
    .execute();
  const byClient = new Map<string, Map<string, boolean>>();
  for (const o of overrides) {
    if (o.tool_name === null) continue;
    const map = byClient.get(o.client_id) ?? new Map<string, boolean>();
    map.set(o.tool_name, o.enabled);
    byClient.set(o.client_id, map);
  }
  const switched = new Map(
    clients.map((c) => {
      const raw = (c.settings as { enabled_tools?: unknown } | null)?.enabled_tools;
      const names = Array.isArray(raw) ? raw.filter((n): n is string => typeof n === "string") : [];
      return [c.id, new Set(names)] as const;
    }),
  );
  return ToolListResponseSchema.parse({
    items: tools.map((t) => {
      const rule = {
        name: t.name,
        always_on: t.always_on,
        locked: t.locked || t.terminal,
        enabled_for: t.enabled_for ?? null,
      };
      const states = clients.map((c) => ({
        client_id: c.id,
        ...effectiveState(
          rule,
          c.id,
          switched.get(c.id) ?? new Set<string>(),
          byClient.get(c.id) ?? new Map<string, boolean>(),
        ),
      }));
      return {
        name: t.name,
        description: (t.description ?? "").slice(0, 2000) || "No description.",
        version: t.version,
        risk: t.risk,
        approval: t.approval,
        timeout_s: Number(t.timeout_s ?? 1),
        locked: rule.locked,
        enabled_for: states.filter((s) => s.effective).map((s) => s.client_id),
        clients: states,
      };
    }),
    // Each connected MCP server is its own group (SPEC-32): the same switch table.
    servers: await mcpServers(trx),
  });
}

/** The API's answer to a delete the worker refused, in plain words. */
export function refusalProblem(reason: "not_found" | "not_allowed" | "in_use", message: string) {
  if (reason === "not_found") return new HttpProblem(404, "No such policy version.");
  if (reason === "in_use") {
    return new HttpProblem(
      409,
      `This version cannot be deleted: ${message}. Decisions must stay explainable, so it is kept; switch it off instead.`,
    );
  }
  const sentence = message.charAt(0).toUpperCase() + message.slice(1);
  return new HttpProblem(409, `${sentence}.`);
}

export interface AdminRpcOptions {
  db: Database;
  rpc: RpcClient;
}

export interface KnowledgeAdminOptions extends AdminRpcOptions {
  signer: CleanUrlSigner;
}

const ContentReply = z.strictObject({ chunks: z.array(KnowledgeChunkViewSchema) });

const MEDIA_TYPES: Record<string, string> = {
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  md: "text/markdown",
  txt: "text/plain",
};

/** The media type a policy file is served as, from its name. */
export function mediaTypeOf(filename: string): string {
  const extension = filename.split(".").pop()?.toLowerCase() ?? "";
  return MEDIA_TYPES[extension] ?? "application/octet-stream";
}

/** What the version column says for a policy file that has no version yet. */
function pendingNote(f: {
  scan_status: string;
  scan_failure_reason: string | null;
  ingest_failure_reason: string | null;
}): string {
  if (f.scan_status === "failed") {
    return `refused by the scan: ${(f.scan_failure_reason ?? "refused").replaceAll("_", " ")}`;
  }
  if (f.ingest_failure_reason) return `could not be read: ${f.ingest_failure_reason}`;
  return f.scan_status === "passed" ? "being indexed" : "waiting for the scan";
}

async function documents(trx: Tx) {
  const ingested = await trx
    .selectFrom("api_knowledge_documents")
    .selectAll()
    .orderBy("scope")
    .orderBy("title")
    .orderBy("effective_date", "desc")
    .execute();
  // Policy files not yet in the registry: still scanning or ingesting, refused by the scan, or
  // refused by ingestion before a version existed (no control block, unreadable).
  const pending = await trx
    .selectFrom("upload_files as f")
    .innerJoin("uploads as u", "u.id", "f.upload_id")
    .select([
      "f.id",
      "f.filename",
      "f.scan_status",
      "f.scan_failure_reason",
      "f.ingest_failure_reason",
      "u.knowledge_scope",
      "f.created_at",
    ])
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
      version: pendingNote(f).slice(0, 200),
      effective_date: iso(f.created_at)?.slice(0, 10),
      active: false,
      status:
        f.scan_status === "failed" || f.ingest_failure_reason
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

export const knowledgeAdminRoutes: FastifyPluginAsyncZod<KnowledgeAdminOptions> = async (
  app,
  { db, rpc, signer },
) => {
  app.get(
    "/admin/knowledge/:id/content",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary: "A policy version's original file (short-lived link) and its indexed text",
        params: UuidParams,
        response: {
          200: KnowledgeDocumentContentSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const doc = await db.transaction(scope(auth), (trx) =>
        trx
          .selectFrom("knowledge_documents as k")
          .leftJoin("upload_files as f", "f.id", "k.file_id")
          .select([
            "k.id",
            "k.scope",
            "k.title",
            "k.version",
            "k.status",
            "k.clean_key",
            "f.filename",
          ])
          .where("k.id", "=", request.params.id)
          .executeTakeFirst(),
      );
      if (!doc) throw new HttpProblem(404, "No such policy version.");
      let file = null;
      if (doc.clean_key) {
        const filename = (doc.filename ?? doc.clean_key.split("/").pop() ?? "policy").slice(0, 200);
        const link = await signer.sign(doc.clean_key, filename);
        file = {
          url: link.url,
          filename,
          media_type: mediaTypeOf(filename),
          expires_at: link.expiresAt.toISOString(),
        };
      }
      const { chunks } =
        doc.status === "ready"
          ? await rpc.request(
              KNOWLEDGE_QUEUE,
              auth.tenantId,
              { op: "content", document_id: doc.id },
              ContentReply,
            )
          : { chunks: [] };
      return KnowledgeDocumentContentSchema.parse({
        document_id: doc.id,
        scope: doc.scope,
        title: doc.title,
        version: doc.version,
        file,
        chunks,
      });
    },
  );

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

  app.delete(
    "/admin/knowledge/:id",
    {
      preValidation: requireRole(...LEAD_OR_ADMIN),
      schema: {
        tags: ["admin"],
        summary:
          "Delete a switched-off policy version that no case decision relied on (its chunks and original file go too)",
        params: UuidParams,
        response: {
          204: z.null(),
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const id = request.params.id;
      const doc = await db.transaction(scope(auth), (trx) =>
        trx
          .selectFrom("api_knowledge_documents")
          .select("document_id")
          .where("document_id", "=", id)
          .executeTakeFirst(),
      );
      if (!doc) {
        // The list also shows policy uploads not yet in the registry (scanning, or refused by
        // the scan). Their upload record is intake's, kept as the record of the scan.
        const upload = await db.transaction(scope(auth), (trx) =>
          trx
            .selectFrom("upload_files as f")
            .innerJoin("uploads as u", "u.id", "f.upload_id")
            .select("f.id")
            .where("f.id", "=", id)
            .where("u.purpose", "=", "policy")
            .executeTakeFirst(),
        );
        if (upload) {
          throw new HttpProblem(
            409,
            "This upload is not a policy version yet: it is still being scanned, or the scan refused it. A refused upload is kept as the record of the scan and leaves this list after 30 days.",
          );
        }
        throw new HttpProblem(404, "No such policy version.");
      }
      const result = await rpc.request(
        KNOWLEDGE_QUEUE,
        auth.tenantId,
        { op: "delete", document_id: id, actor: auth.userId },
        DeleteReply,
      );
      if (!result.deleted) throw refusalProblem(result.reason, result.message);
      // The worker's transaction wrote the `knowledge.deleted` audit entry with the delete
      // itself, so it is there even if this request timed out while the worker finished.
      return reply.code(204).send(null);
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
      return db.transaction(scope(auth), (trx) => toolList(trx));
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
          409: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { client_id: clientId, enabled } = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const tool = await trx
          .selectFrom("tools")
          .select(["name", "locked", "terminal"])
          .where("name", "=", request.params.name)
          .executeTakeFirst();
        if (!tool) throw new HttpProblem(404, "No such tool.");
        if (tool.locked || tool.terminal) {
          throw new HttpProblem(409, "The agent cannot work without this tool; it stays on.");
        }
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
            c.columns(["tenant_id", "client_id", "tool_ref"]).doUpdateSet({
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
        return toolList(trx);
      });
    },
  );
};
