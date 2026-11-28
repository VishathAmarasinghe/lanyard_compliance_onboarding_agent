// MCP connections (SPEC-20 commit 3, R20-6; architecture section 19, "Add an MCP connection").
//
//   GET  /admin/mcp                     the registered servers
//   POST /admin/mcp                     register one: URL, transport, a secret reference
//   GET  /admin/mcp/{id}                its discovered tools, each description for review
//   POST /admin/mcp/{id}/discover       ask the server for its tools (through the action runner)
//   PUT  /admin/mcp/{id}/allowlist      the tools one client may use, pinned to what was reviewed
//
// A description is untrusted text from the server: shown to the admin, never obeyed. Allow-listing
// pins each tool to the hash of the description the admin is looking at. When the server later
// changes a description, discovery (or the next call) switches the grant off; the screen shows the
// approved and the new text side by side, and allow-listing again re-pins it. Write tools default
// to "approval required". The client's settings list the same grants (`allowed_mcp_tools`), so
// the hand-off planner and the admin screen agree; each change saves a new settings version.
import {
  McpAllowlistRequestSchema,
  McpConnectionCreateSchema,
  McpConnectionDetailSchema,
  McpConnectionListSchema,
  McpConnectionSchema,
  McpDiscoverResponseSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { currentSettings, saveSettings } from "./clients.js";
import { ADMIN, conflictAs, iso, scope, UuidParams } from "./common.js";
import type { AdminRpcOptions } from "./knowledge.js";

export const DISCOVER_QUEUE = "rpc.mcp.discover";

async function connection(trx: Tx, id: string) {
  const row = await trx
    .selectFrom("mcp_connections")
    .selectAll()
    .where("id", "=", id)
    .executeTakeFirst();
  if (!row) throw new HttpProblem(404, "No such MCP connection.");
  return row;
}

function summary(row: {
  id: string;
  name: string;
  url: string;
  transport: string;
  status: string;
  created_at: unknown;
}) {
  return {
    connection_id: row.id,
    name: row.name,
    url: row.url,
    transport: row.transport,
    status: row.status,
    created_at: iso(row.created_at),
  };
}

async function detail(trx: Tx, id: string) {
  const row = await connection(trx, id);
  const descriptions = await trx
    .selectFrom("mcp_tool_descriptions")
    .selectAll()
    .where("connection_id", "=", id)
    .orderBy("tool_name")
    .orderBy("last_seen_at", "desc")
    .execute();
  const grants = await trx
    .selectFrom("mcp_tool_grants")
    .selectAll()
    .where("connection_id", "=", id)
    .orderBy("client_id")
    .execute();
  const current = descriptions.filter((d) => d.current);
  const tools = current.map((d) => {
    const toolGrants = grants.filter((g) => g.tool_name === d.tool_name);
    const stale = toolGrants.find((g) => g.description_sha256 !== d.description_sha256);
    const pinned = stale
      ? descriptions.find(
          (p) => p.tool_name === d.tool_name && p.description_sha256 === stale.description_sha256,
        )
      : undefined;
    return {
      name: d.tool_name,
      description: d.description,
      description_sha256: d.description_sha256,
      read_only: d.read_only,
      pinned_description: pinned?.description ?? null,
      pinned_sha256: stale?.description_sha256 ?? null,
      changed: Boolean(stale),
      grants: toolGrants.map((g) => ({
        client_id: g.client_id,
        approval: g.approval,
        enabled: g.enabled,
        description_sha256: g.description_sha256,
      })),
    };
  });
  return McpConnectionDetailSchema.parse({
    ...summary(row),
    credential_ref: row.credential_ref,
    discovered_at: iso(row.discovered_at),
    tools,
  });
}

export const mcpAdminRoutes: FastifyPluginAsyncZod<AdminRpcOptions> = async (app, { db, rpc }) => {
  app.get(
    "/admin/mcp",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Registered MCP servers",
        response: { 200: McpConnectionListSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction(scope(auth), (trx) =>
        trx.selectFrom("mcp_connections").selectAll().orderBy("name").execute(),
      );
      return McpConnectionListSchema.parse({ items: rows.map(summary) });
    },
  );

  app.post(
    "/admin/mcp",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Register an MCP server (its credential is a secret reference, never a secret)",
        body: McpConnectionCreateSchema,
        response: {
          201: McpConnectionSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      if (
        body.credential_ref &&
        !/^secret:\/\/[a-z0-9][a-z0-9_-]{0,62}$/.test(body.credential_ref)
      ) {
        throw new HttpProblem(422, "The credential must be a secret reference.", {
          errors: [{ path: "body.credential_ref", message: "looks like secret://<name>" }],
        });
      }
      const created = await db.transaction(scope(auth), async (trx) => {
        const row = await conflictAs(
          () =>
            trx
              .insertInto("mcp_connections")
              .values({
                tenant_id: auth.tenantId,
                name: body.name,
                url: body.url,
                transport: body.transport,
                credential_ref: body.credential_ref ?? null,
              })
              .returningAll()
              .executeTakeFirstOrThrow(),
          "An MCP connection with this name already exists.",
        );
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.registered",
          target: `mcp:${row.id}`,
          details: { name: body.name, url: body.url, credential_ref: body.credential_ref ?? null },
        });
        return row;
      });
      return reply.code(201).send(McpConnectionSchema.parse(summary(created)));
    },
  );

  app.get(
    "/admin/mcp/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The connection and every discovered tool, its description shown for review",
        params: UuidParams,
        response: { 200: McpConnectionDetailSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), (trx) => detail(trx, request.params.id));
    },
  );

  app.post(
    "/admin/mcp/:id/discover",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "List the server's tools now; a changed description disables its grants",
        params: UuidParams,
        response: {
          200: McpDiscoverResponseSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
          503: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      await db.transaction(scope(auth), (trx) => connection(trx, request.params.id));
      const found = await rpc.request(
        DISCOVER_QUEUE,
        auth.tenantId,
        { connection_id: request.params.id },
        McpDiscoverResponseSchema,
      );
      await db.transaction(scope(auth), (trx) =>
        audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.discovered",
          target: `mcp:${request.params.id}`,
          details: {
            tools: found.tools.map((t) => ({ name: t.name, sha256: t.description_sha256 })),
          },
        }),
      );
      return found;
    },
  );

  app.put(
    "/admin/mcp/:id/allowlist",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Allow-list tools for one client, pinned to the descriptions shown now",
        params: UuidParams,
        body: McpAllowlistRequestSchema,
        response: {
          200: McpConnectionDetailSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { client_id: clientId, tools } = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const row = await connection(trx, request.params.id);
        const wrongConnection = tools.filter((t) => t.connection !== row.name);
        if (wrongConnection.length) {
          throw new HttpProblem(422, `Each tool must name the connection ${row.name}.`, {
            errors: wrongConnection.map((t) => ({
              path: "body.tools",
              message: `${t.tool}: ${t.connection}`,
            })),
          });
        }
        const current = await trx
          .selectFrom("mcp_tool_descriptions")
          .select(["tool_name", "description_sha256"])
          .where("connection_id", "=", row.id)
          .where("current", "=", true)
          .execute();
        const hashes = new Map(current.map((d) => [d.tool_name, d.description_sha256]));
        const unknown = tools.filter((t) => !hashes.has(t.tool));
        if (unknown.length) {
          throw new HttpProblem(
            422,
            "Discover the server's tools, then allow-list what it offers.",
            {
              errors: unknown.map((t) => ({
                path: "body.tools",
                message: `${t.tool} was not discovered`,
              })),
            },
          );
        }
        let removed = trx
          .deleteFrom("mcp_tool_grants")
          .where("connection_id", "=", row.id)
          .where("client_id", "=", clientId);
        if (tools.length)
          removed = removed.where(
            "tool_name",
            "not in",
            tools.map((t) => t.tool),
          );
        await removed.execute();
        for (const tool of tools) {
          const pin = hashes.get(tool.tool) ?? "";
          await trx
            .insertInto("mcp_tool_grants")
            .values({
              tenant_id: auth.tenantId,
              connection_id: row.id,
              client_id: clientId,
              tool_name: tool.tool,
              description_sha256: pin,
              approval: tool.approval,
              enabled: true,
              reviewed_by: auth.userId,
            })
            .onConflict((c) =>
              c.columns(["connection_id", "client_id", "tool_name"]).doUpdateSet({
                description_sha256: pin,
                approval: tool.approval,
                enabled: true,
                reviewed_by: auth.userId,
                reviewed_at: sql`now()`,
              }),
            )
            .execute();
        }
        // The client's settings carry the same grants, for the hand-off planner.
        const settings = await currentSettings(trx, clientId);
        const others = (settings.allowed_mcp_tools ?? []).filter((g) => g.connection !== row.name);
        await saveSettings(
          trx,
          auth,
          clientId,
          { ...settings, allowed_mcp_tools: [...others, ...tools] },
          "mcp.allowlisted",
          {
            connection: row.name,
            tools: tools.map((t) => ({
              tool: t.tool,
              approval: t.approval,
              sha256: hashes.get(t.tool),
            })),
          },
        );
        return detail(trx, row.id);
      });
    },
  );
};
