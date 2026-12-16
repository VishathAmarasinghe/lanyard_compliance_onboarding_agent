// Open MCP: connect any server, review its tools, approve, switch on per client (SPEC-32,
// ADR-0050, ADR-0051). Admins only.
//
//   GET    /admin/mcp                              the connections
//   POST   /admin/mcp                              add one: URL, transport, sign-in (secrets sealed)
//   GET    /admin/mcp/{id}                         the connection and every tool, for review
//   PATCH  /admin/mcp/{id}                         change the URL, transport or sign-in; disable
//   DELETE /admin/mcp/{id}                         disconnect (refused while an action uses it)
//   POST   /admin/mcp/{id}/discover                list the tools now (through the action runner)
//   POST   /admin/mcp/{id}/review                  ask the AI review again for pending tools
//   POST   /admin/mcp/{id}/tools/approve           approve tools: kind, group, limits, pinned
//   POST   /admin/mcp/{id}/tools/approve-suggested approve every unflagged suggestion
//   POST   /admin/mcp/{id}/tools/decline           decline tools
//   PUT    /admin/mcp/{id}/enablement              every approved tool on or off for one client
//   PUT    /admin/mcp/tools/{toolId}/enablement    one tool on or off for one client
//   POST   /admin/mcp/{id}/oauth/start             start an OAuth sign-in: the URL to open
//   GET    /admin/mcp/oauth/callback               the authorization server's redirect
//   GET    /admin/mcp/client-tokens                tokens for Lanyard's own MCP server
//   POST   /admin/mcp/client-tokens                issue one (shown once)
//   DELETE /admin/mcp/client-tokens/{id}           revoke one
//
// Secrets an admin pastes are sealed here with MCP_TOKEN_KEY (bound to the tenant, the
// connection and their purpose) and never returned: the screen shows only when one was set.
// Server text (descriptions, schemas) is untrusted data: returned as plain text, never obeyed.
// The AI review only suggests; approval is an admin's, pinned to the contract hash the admin
// looked at (`sha256`). A changed tool is off until approved again.
import { createHash, randomBytes } from "node:crypto";

import {
  McpApproveRequestSchema,
  McpApproveResponseSchema,
  McpClientTokenCreateSchema,
  McpClientTokenCreatedSchema,
  McpClientTokenListSchema,
  McpClientTokenSchema,
  McpConnectionCreateSchema,
  McpConnectionDetailSchema,
  McpConnectionListSchema,
  McpConnectionSchema,
  McpConnectionUpdateSchema,
  McpDeclineRequestSchema,
  McpDiscoverResponseSchema,
  McpEnablementRequestSchema,
  McpInputMappingSchema,
  McpOAuthResultSchema,
  McpOAuthStartResponseSchema,
  McpToolSuggestionSchema,
  ProblemSchema,
  type McpAuthInput,
  type McpInputField,
  type McpInputMapping,
  type McpTool,
  type McpToolContract,
  type McpToolGroup,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import type { AuthContext } from "../auth/service.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Config } from "../config.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { TokenKeyError, TokenSealer } from "../mailbox/crypto.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import type { RpcClient } from "../rpc/client.js";
import { resolveSecret, SecretNotFoundError } from "../secrets.js";
import { ADMIN, conflictAs, iso, scope, UuidParams } from "./common.js";

export const DISCOVER_QUEUE = "rpc.mcp.discover";
export const OAUTH_QUEUE = "rpc.mcp.oauth";
export const MCP_PAGE = "/admin/mcp";

/** Headers a connection may never set (mirrors `REFUSED_HEADERS` in the contracts). */
const REFUSED_HEADERS = new Set([
  "host",
  "cookie",
  "set-cookie",
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "proxy-connection",
  "te",
  "trailer",
  "trailers",
  "transfer-encoding",
  "upgrade",
  "content-length",
  "content-type",
  "accept",
  "mcp-session-id",
  "mcp-protocol-version",
  "last-event-id",
]);

const INPUT_NAME = /^[A-Za-z_][A-Za-z0-9_.-]{0,99}$/;
const MAX_SCHEMA_TEXT = 200_000;

type McpOptions = Config["mcp"] & { secretsDir: string; production: boolean };

/** The public example key in `.env.example`: never accepted in production. */
const EXAMPLE_KEY = "bG9jYWwtZHVtbXktbWNwLXRva2VuLWtleS0zMmJ5dGU=";
type Row = Record<string, unknown>;

// ------------------------------------------------------------------------------ sealing

class Sealer {
  #sealer: TokenSealer | null = null;

  constructor(private readonly options: McpOptions) {}

  async get(): Promise<TokenSealer> {
    if (!this.#sealer) {
      try {
        const key = await resolveSecret(this.options.tokenKeyRef, this.options.secretsDir);
        if (this.options.production && key.trim() === EXAMPLE_KEY)
          throw new TokenKeyError("example key");
        this.#sealer = TokenSealer.fromSecret(key, "mcp");
      } catch (error) {
        if (error instanceof SecretNotFoundError || error instanceof TokenKeyError) {
          throw new HttpProblem(
            503,
            "Secrets for MCP connections cannot be stored: MCP_TOKEN_KEY is not set on the server.",
          );
        }
        throw error;
      }
    }
    return this.#sealer;
  }
}

interface SignIn {
  kind: McpAuthInput["kind"];
  config: Record<string, unknown>;
  secret: Record<string, unknown> | null;
  credentialRef: string | null;
}

function refuse(path: string, message: string): never {
  throw new HttpProblem(422, "The sign-in settings are not valid.", {
    errors: [{ path, message }],
  });
}

/** What a sign-in input stores: non-secret settings, and the secret to seal. A secret left out
 * on an edit keeps the stored one (`previous`). */
function signIn(input: McpAuthInput, previous: Record<string, unknown>): SignIn {
  switch (input.kind) {
    case "none":
      return { kind: "none", config: {}, secret: null, credentialRef: null };
    case "secret_ref":
      return { kind: "secret_ref", config: {}, secret: null, credentialRef: input.reference };
    case "bearer": {
      const token = input.token ?? (previous.token as string | undefined);
      if (!token) refuse("body.auth.token", "paste the token");
      return { kind: "bearer", config: {}, secret: { token }, credentialRef: null };
    }
    case "api_key": {
      const header = input.header ?? "X-API-Key";
      if (REFUSED_HEADERS.has(header.toLowerCase())) {
        refuse("body.auth.header", `${header} cannot carry an API key`);
      }
      const value = input.value ?? (previous.value as string | undefined);
      if (!value) refuse("body.auth.value", "paste the key");
      return {
        kind: "api_key",
        config: { header, prefix: input.prefix ?? null },
        secret: { value },
        credentialRef: null,
      };
    }
    case "headers": {
      const old = (previous.headers ?? {}) as Record<string, string>;
      const values: Record<string, string> = {};
      input.headers.forEach((header, index) => {
        if (REFUSED_HEADERS.has(header.name.toLowerCase())) {
          refuse(`body.auth.headers.${index}.name`, `${header.name} cannot be set`);
        }
        const value = header.value ?? old[header.name];
        if (!value) refuse(`body.auth.headers.${index}.value`, "paste the value");
        values[header.name] = value;
      });
      return {
        kind: "headers",
        config: { header_names: input.headers.map((h) => h.name) },
        secret: { headers: values },
        credentialRef: null,
      };
    }
    case "oauth": {
      const clientSecret = input.client_secret ?? (previous.client_secret as string | undefined);
      if (clientSecret && !input.client_id) {
        refuse("body.auth.client_id", "a client secret needs its client ID");
      }
      return {
        kind: "oauth",
        config: { client_id: input.client_id ?? null, scopes: input.scopes ?? null },
        secret: clientSecret ? { client_secret: clientSecret } : null,
        credentialRef: null,
      };
    }
  }
}

// ------------------------------------------------------------------------------ views

function fieldsOf(schema: unknown): McpInputField[] {
  const object = (schema ?? {}) as { properties?: Record<string, unknown>; required?: unknown };
  const properties =
    object.properties && typeof object.properties === "object" ? object.properties : {};
  const required = new Set(Array.isArray(object.required) ? object.required.map(String) : []);
  return Object.entries(properties)
    .filter(([name]) => INPUT_NAME.test(name))
    .slice(0, 200)
    .map(([name, raw]) => {
      const prop = (raw ?? {}) as {
        type?: unknown;
        description?: unknown;
        enum?: unknown;
        anyOf?: { type?: unknown }[];
        format?: unknown;
      };
      const types = Array.isArray(prop.type)
        ? prop.type.map(String)
        : prop.type
          ? [String(prop.type)]
          : (prop.anyOf ?? []).map((o) => String(o.type ?? "any"));
      const type =
        (types.filter((t) => t !== "null").join(" or ") || "any") +
        (prop.format ? ` (${String(prop.format)})` : "");
      return {
        name,
        type: type.slice(0, 100),
        required: required.has(name),
        description: typeof prop.description === "string" ? prop.description.slice(0, 1000) : null,
        choices: Array.isArray(prop.enum)
          ? prop.enum.slice(0, 50).map((v) => String(v).slice(0, 200))
          : [],
      };
    });
}

function hintsOf(annotations: unknown) {
  const a = (annotations ?? {}) as Record<string, unknown>;
  const bool = (v: unknown) => (typeof v === "boolean" ? v : null);
  return {
    title: typeof a.title === "string" ? a.title : null,
    read_only_hint: bool(a.read_only_hint),
    destructive_hint: bool(a.destructive_hint),
    idempotent_hint: bool(a.idempotent_hint),
    open_world_hint: bool(a.open_world_hint),
  };
}

const schemaText = (value: unknown) =>
  JSON.stringify(value ?? {}, null, 2).slice(0, MAX_SCHEMA_TEXT);

function contractOf(source: {
  title?: unknown;
  description?: unknown;
  input_schema?: unknown;
  output_schema?: unknown;
  annotations?: unknown;
}): McpToolContract {
  return {
    title: typeof source.title === "string" ? source.title : null,
    description: String(source.description ?? "").slice(0, 10_000),
    input_schema_json: schemaText(source.input_schema),
    output_schema_json: source.output_schema ? schemaText(source.output_schema) : null,
    inputs: fieldsOf(source.input_schema),
    hints: hintsOf(source.annotations),
  };
}

function authSummary(row: Row) {
  const config = (row.auth_config ?? {}) as Record<string, unknown>;
  const kind = String(row.auth_kind) as McpAuthInput["kind"];
  return {
    kind,
    header: kind === "api_key" ? ((config.header as string) ?? null) : null,
    prefix: kind === "api_key" ? ((config.prefix as string | null) ?? null) : null,
    header_names: kind === "headers" ? ((config.header_names as string[]) ?? []) : [],
    reference: kind === "secret_ref" ? (row.credential_ref as string | null) : null,
    secret_set_at: iso(row.secret_set_at),
    oauth:
      kind === "oauth"
        ? {
            client_id:
              (config.client_id as string | null) ?? (config.registered ? "registered" : null),
            registered: Boolean(config.registered),
            scopes:
              (config.granted_scopes as string | null) ?? (config.scopes as string | null) ?? null,
            authorization_server: (config.authorization_server as string | null) ?? null,
            signed_in_at: iso(row.oauth_signed_in_at),
            expires_at: iso(row.oauth_expires_at),
          }
        : null,
  };
}

type ConnectionView = z.output<typeof McpConnectionSchema>;

async function summaries(trx: Tx, ids?: string[]): Promise<ConnectionView[]> {
  let query = trx.selectFrom("mcp_connections").selectAll().orderBy("name");
  if (ids)
    query = query.where("id", "in", ids.length ? ids : ["00000000-0000-0000-0000-000000000000"]);
  const rows = await query.execute();
  if (!rows.length) return [];
  const counts = await trx
    .selectFrom("mcp_tools")
    .select([
      "connection_id",
      sql<number>`count(*) FILTER (WHERE state <> 'removed')`.as("total"),
      sql<number>`count(*) FILTER (WHERE state = 'pending')`.as("pending"),
      sql<number>`count(*) FILTER (WHERE state = 'approved')`.as("approved"),
      sql<number>`count(*) FILTER (WHERE state = 'changed')`.as("changed"),
    ])
    .where(
      "connection_id",
      "in",
      rows.map((r) => r.id),
    )
    .groupBy("connection_id")
    .execute();
  const clients = await trx
    .selectFrom("tool_enablement as e")
    .innerJoin("mcp_tools as t", "t.id", "e.mcp_tool_id")
    .select(["t.connection_id", "e.client_id"])
    .where("e.enabled", "=", true)
    .where(
      "t.connection_id",
      "in",
      rows.map((r) => r.id),
    )
    .distinct()
    .execute();
  return rows.map((row) => {
    const c = counts.find((x) => x.connection_id === row.id);
    return McpConnectionSchema.parse({
      connection_id: row.id,
      name: row.name,
      url: row.url,
      transport: row.transport,
      state: row.status,
      last_error: row.last_error,
      last_checked_at: iso(row.last_checked_at),
      discovered_at: iso(row.discovered_at),
      server_name: row.server_name,
      server_version: row.server_version,
      protocol_version: row.protocol_version,
      auth: authSummary(row as unknown as Row),
      tools_total: Number(c?.total ?? 0),
      tools_pending: Number(c?.pending ?? 0),
      tools_approved: Number(c?.approved ?? 0),
      tools_changed: Number(c?.changed ?? 0),
      clients: [
        ...new Set(clients.filter((x) => x.connection_id === row.id).map((x) => x.client_id)),
      ].sort(),
      created_at: iso(row.created_at),
    });
  });
}

async function one(trx: Tx, id: string): Promise<ConnectionView> {
  const [summary] = await summaries(trx, [id]);
  if (!summary) throw new HttpProblem(404, "No such MCP connection.");
  return summary;
}

async function connectionRow(trx: Tx, id: string) {
  const row = await trx
    .selectFrom("mcp_connections")
    .selectAll()
    .where("id", "=", id)
    .executeTakeFirst();
  if (!row) throw new HttpProblem(404, "No such MCP connection.");
  return row;
}

function suggestionOf(raw: unknown) {
  const parsed = McpToolSuggestionSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

async function detail(trx: Tx, id: string) {
  const [summary] = await summaries(trx, [id]);
  if (!summary) throw new HttpProblem(404, "No such MCP connection.");
  const tools = await trx
    .selectFrom("mcp_tools as t")
    .leftJoin("users as u", "u.id", "t.approved_by")
    .selectAll("t")
    .select("u.display_name as approver")
    .where("t.connection_id", "=", id)
    .orderBy("t.name")
    .execute();
  const switches = await trx
    .selectFrom("tool_enablement")
    .select(["mcp_tool_id", "client_id", "enabled"])
    .where(
      "mcp_tool_id",
      "in",
      tools.length ? tools.map((t) => t.id) : ["00000000-0000-0000-0000-000000000000"],
    )
    .orderBy("client_id")
    .execute();
  const items: McpTool[] = tools.map((t) => ({
    tool_id: t.id,
    connection_id: t.connection_id,
    name: t.name,
    contract: contractOf(t),
    contract_sha256: t.contract_sha256,
    state: t.state as McpTool["state"],
    review_status: t.review_status as McpTool["review_status"],
    review_error: t.review_error,
    suggestion: suggestionOf(t.review),
    approval:
      t.approved_kind && t.approved_sha256 && t.approved_group && t.approved_at
        ? {
            kind: t.approved_kind as "read" | "write",
            group: t.approved_group as McpToolGroup,
            timeout_s: Number(t.timeout_s),
            rate_per_minute: Number(t.rate_per_minute),
            context_inputs: (t.context_inputs ?? {}) as unknown as Record<string, McpInputMapping>,
            approved_sha256: t.approved_sha256,
            approved_by: t.approver ?? null,
            approved_at: iso(t.approved_at) as string,
          }
        : null,
    approved_contract:
      t.state === "changed" && t.approved_contract
        ? contractOf(t.approved_contract as Record<string, unknown>)
        : null,
    clients: switches
      .filter((s) => s.mcp_tool_id === t.id)
      .map((s) => ({ client_id: s.client_id, enabled: s.enabled })),
    first_seen_at: iso(t.first_seen_at) as string,
    last_seen_at: iso(t.last_seen_at) as string,
  }));
  return McpConnectionDetailSchema.parse({ ...summary, tools: items });
}

/** Each MCP server as a group on the Tools page (SPEC-32 section 5). */
export async function mcpServers(trx: Tx) {
  const connections = await trx
    .selectFrom("mcp_connections")
    .select(["id", "name", "status"])
    .orderBy("name")
    .execute();
  if (!connections.length) return [];
  const tools = await trx
    .selectFrom("mcp_tools")
    .select([
      "id",
      "connection_id",
      "name",
      "title",
      "review",
      "state",
      "approved_kind",
      "approved_group",
      "timeout_s",
      "rate_per_minute",
    ])
    .where("state", "<>", "removed")
    .orderBy("name")
    .execute();
  const switches = await trx
    .selectFrom("tool_enablement")
    .select(["mcp_tool_id", "client_id", "enabled"])
    .where("mcp_tool_id", "is not", null)
    .orderBy("client_id")
    .execute();
  return connections.map((c) => {
    const own = tools.filter((t) => t.connection_id === c.id);
    return {
      connection_id: c.id,
      name: c.name,
      state: c.status,
      needs_review: own.filter((t) => t.state === "pending" || t.state === "changed").length,
      tools: own.map((t) => {
        const suggestion = suggestionOf(t.review);
        const approved = t.state === "approved";
        return {
          tool_id: t.id,
          name: t.name,
          title: t.title,
          summary: suggestion?.summary ?? null,
          kind: (approved ? t.approved_kind : suggestion?.kind) ?? null,
          group: (approved ? t.approved_group : suggestion?.group) ?? null,
          state: t.state,
          timeout_s: approved ? Number(t.timeout_s) : null,
          rate_per_minute: approved ? Number(t.rate_per_minute) : null,
          clients: switches
            .filter((s) => s.mcp_tool_id === t.id)
            .map((s) => ({ client_id: s.client_id, enabled: s.enabled })),
        };
      }),
    };
  });
}

// ------------------------------------------------------------------------------ approval

interface Approval {
  toolId: string;
  kind: "read" | "write";
  group: string;
  timeoutS: number;
  ratePerMinute: number;
  contextInputs: Record<string, unknown>;
}

async function approve(trx: Tx, auth: AuthContext, connectionId: string, approval: Approval) {
  const tool = await trx
    .selectFrom("mcp_tools")
    .selectAll()
    .where("id", "=", approval.toolId)
    .where("connection_id", "=", connectionId)
    .forUpdate()
    .executeTakeFirstOrThrow();
  const properties = new Set(fieldsOf(tool.input_schema).map((f) => f.name));
  const context: Record<string, unknown> = {};
  if (approval.kind === "read") {
    for (const [name, mapping] of Object.entries(approval.contextInputs)) {
      if (!properties.has(name)) continue;
      const parsed = McpInputMappingSchema.safeParse(mapping);
      if (parsed.success && ["case_field", "document_field"].includes(parsed.data.source)) {
        context[name] = parsed.data;
      }
    }
  }
  await trx
    .updateTable("mcp_tools")
    .set({
      state: "approved",
      approved_kind: approval.kind,
      approved_group: approval.group,
      approved_sha256: tool.contract_sha256,
      approved_contract: JSON.stringify({
        title: tool.title,
        description: tool.description,
        input_schema: tool.input_schema,
        output_schema: tool.output_schema,
        annotations: tool.annotations,
      }),
      context_inputs: JSON.stringify(context),
      timeout_s: String(approval.timeoutS),
      rate_per_minute: approval.ratePerMinute,
      approved_by: auth.userId,
      approved_at: sql`now()`,
      updated_at: sql`now()`,
    })
    .where("id", "=", tool.id)
    .execute();
  return tool;
}

// ------------------------------------------------------------------------------ routes

const ToolParams = z.strictObject({ toolId: z.uuid() });
const CallbackQuerySchema = z.object({
  state: z.string().max(200).optional(),
  code: z.string().max(4000).optional(),
  error: z.string().max(200).optional(),
  error_description: z.string().max(500).optional(),
  iss: z.string().max(2000).optional(),
});

export const mcpAdminRoutes: FastifyPluginAsyncZod<{
  db: Database;
  rpc: RpcClient;
  mcp: McpOptions;
}> = async (app, { db, rpc, mcp }) => {
  const sealer = new Sealer(mcp);
  const timeoutMs = mcp.rpcTimeoutMs;
  const refusals = {
    401: ProblemSchema,
    403: ProblemSchema,
    404: ProblemSchema,
    409: ProblemSchema,
    422: ProblemSchema,
    503: ProblemSchema,
  };

  async function seal(auth: AuthContext, connectionId: string, secret: Record<string, unknown>) {
    return (await sealer.get()).seal(JSON.stringify(secret), {
      tenantId: auth.tenantId,
      connectionId,
      purpose: "secret",
    });
  }

  async function opened(auth: AuthContext, row: Row): Promise<Record<string, unknown>> {
    if (!row.secret_sealed) return {};
    try {
      const plain = (await sealer.get()).open(String(row.secret_sealed), {
        tenantId: auth.tenantId,
        connectionId: String(row.id),
        purpose: "secret",
      });
      return JSON.parse(plain) as Record<string, unknown>;
    } catch {
      return {};
    }
  }

  app.get(
    "/admin/mcp",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "MCP connections",
        response: { 200: McpConnectionListSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) =>
      McpConnectionListSchema.parse({
        items: await db.transaction(scope(authOf(request)), (trx) => summaries(trx)),
      }),
  );

  app.post(
    "/admin/mcp",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Add an MCP server: its URL, transport and sign-in (secrets are sealed)",
        body: McpConnectionCreateSchema,
        response: { 201: McpConnectionSchema, ...refusals },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      const chosen = signIn(body.auth ?? { kind: "none" }, {});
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
                auth_kind: chosen.kind,
                auth_config: JSON.stringify(chosen.config),
                credential_ref: chosen.credentialRef,
                created_by: auth.userId,
              })
              .returning(["id"])
              .executeTakeFirstOrThrow(),
          "An MCP connection with this name already exists.",
        );
        if (chosen.secret) {
          await trx
            .updateTable("mcp_connections")
            .set({
              secret_sealed: await seal(auth, row.id, chosen.secret),
              secret_set_at: sql`now()`,
            })
            .where("id", "=", row.id)
            .execute();
        }
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.connection_added",
          target: `mcp:${row.id}`,
          details: { name: body.name, url: body.url, transport: body.transport, auth: chosen.kind },
        });
        return one(trx, row.id);
      });
      return reply.code(201).send(created);
    },
  );

  app.get(
    "/admin/mcp/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "The connection and every tool, as an admin reviews it",
        params: UuidParams,
        response: { 200: McpConnectionDetailSchema, ...refusals },
      },
    },
    async (request) =>
      db.transaction(scope(authOf(request)), (trx) => detail(trx, request.params.id)),
  );

  app.patch(
    "/admin/mcp/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Change the URL, transport or sign-in, or disable the connection",
        params: UuidParams,
        body: McpConnectionUpdateSchema,
        response: { 200: McpConnectionSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const body = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const changes: Record<string, unknown> = { updated_at: sql`now()` };
        const changed: string[] = [];
        if (body.url && body.url !== row.url) {
          changes.url = body.url;
          changed.push("url");
        }
        if (body.transport && body.transport !== row.transport) {
          changes.transport = body.transport;
          changed.push("transport");
        }
        if (body.auth) {
          const previous =
            body.auth.kind === row.auth_kind ? await opened(auth, row as unknown as Row) : {};
          const chosen = signIn(body.auth, previous);
          const oldConfig = (row.auth_config ?? {}) as Record<string, unknown>;
          const sameClient =
            chosen.kind === "oauth" &&
            row.auth_kind === "oauth" &&
            (oldConfig.client_id ?? null) === (chosen.config.client_id ?? null);
          changes.auth_kind = chosen.kind;
          // An OAuth connection keeps what discovery learned when its client stays the same.
          changes.auth_config = JSON.stringify(
            sameClient ? { ...oldConfig, ...chosen.config } : chosen.config,
          );
          changes.credential_ref = chosen.credentialRef;
          changes.secret_sealed = chosen.secret ? await seal(auth, row.id, chosen.secret) : null;
          changes.secret_set_at = chosen.secret ? sql`now()` : null;
          if (!sameClient) {
            changes.oauth_tokens_sealed = null;
            changes.oauth_expires_at = null;
            changes.oauth_signed_in_at = null;
          }
          changed.push("sign-in");
        }
        if (body.enabled === false && row.status !== "disabled") {
          changes.status = "disabled";
          changed.push("disabled");
        } else if (body.enabled === true && row.status === "disabled") {
          changes.status = "registered";
          changed.push("enabled");
        } else if (
          changed.some((c) => ["url", "transport", "sign-in"].includes(c)) &&
          row.status !== "disabled"
        ) {
          changes.status = "registered";
          changes.last_error = null;
        }
        await trx.updateTable("mcp_connections").set(changes).where("id", "=", row.id).execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.connection_changed",
          target: `mcp:${row.id}`,
          details: { name: row.name, changed },
        });
        return one(trx, row.id);
      });
    },
  );

  app.delete(
    "/admin/mcp/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Disconnect: forget the connection, its secrets, tools and switches",
        params: UuidParams,
        response: { 204: z.null(), ...refusals },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      await db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const using = await trx
          .selectFrom("clients")
          .select(["id", "name"])
          .where(
            sql<boolean>`settings -> 'mcp_actions' @> ${JSON.stringify([{ connection: row.name }])}::jsonb`,
          )
          .execute();
        if (using.length) {
          throw new HttpProblem(
            409,
            `Hand-off actions still use this server (${using.map((c) => c.name).join(", ")}). Remove them from those clients first.`,
          );
        }
        await trx.deleteFrom("mcp_connections").where("id", "=", row.id).execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.connection_removed",
          target: `mcp:${row.id}`,
          details: { name: row.name, url: row.url },
        });
      });
      return reply.code(204).send(null);
    },
  );

  app.post(
    "/admin/mcp/:id/discover",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "List the server's tools now; new and changed tools go to the AI review",
        params: UuidParams,
        response: {
          200: McpDiscoverResponseSchema,
          ...refusals,
          502: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      await db.transaction(scope(auth), (trx) => connectionRow(trx, request.params.id));
      const found = await rpc.request(
        DISCOVER_QUEUE,
        auth.tenantId,
        { connection_id: request.params.id },
        McpDiscoverResponseSchema,
        { timeoutMs },
      );
      await db.transaction(scope(auth), (trx) =>
        audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.discovered",
          target: `mcp:${request.params.id}`,
          details: {
            state: found.state,
            tools: found.tools_found,
            new: found.new,
            changed: found.changed,
            removed: found.removed,
          },
        }),
      );
      return found;
    },
  );

  app.post(
    "/admin/mcp/:id/review",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Ask the AI review again for every tool still waiting for it",
        params: UuidParams,
        response: { 202: z.object({ requested: z.number().int() }), ...refusals },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const requested = await db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const waiting = await trx
          .updateTable("mcp_tools")
          .set({ review_status: "pending", review_error: null, updated_at: sql`now()` })
          .where("connection_id", "=", row.id)
          .where("state", "<>", "removed")
          .where("review_status", "in", ["pending", "failed"])
          .returning("id")
          .execute();
        if (waiting.length) {
          await writeOutbox(
            trx,
            buildEnvelope(
              "mcp.review.requested",
              { connection_id: row.id, tool_ids: waiting.map((w) => w.id).slice(0, 200) },
              { tenantId: auth.tenantId, idempotencyKey: `mcp.review:${row.id}:${Date.now()}` },
            ),
          );
        }
        return waiting.length;
      });
      return reply.code(202).send({ requested });
    },
  );

  app.post(
    "/admin/mcp/:id/tools/approve",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Approve tools as read or write, pinned to the contract the admin looked at",
        params: UuidParams,
        body: McpApproveRequestSchema,
        response: { 200: McpApproveResponseSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const approved: string[] = [];
        const skipped: { tool_id: string; reason: string }[] = [];
        for (const item of request.body.tools) {
          const tool = await trx
            .selectFrom("mcp_tools")
            .select(["id", "name", "state", "contract_sha256", "review"])
            .where("id", "=", item.tool_id)
            .where("connection_id", "=", row.id)
            .executeTakeFirst();
          if (!tool) {
            skipped.push({ tool_id: item.tool_id, reason: "That tool is not on this server." });
            continue;
          }
          if (tool.state === "removed") {
            skipped.push({ tool_id: tool.id, reason: "The server no longer offers it." });
            continue;
          }
          if (tool.contract_sha256 !== item.sha256) {
            skipped.push({
              tool_id: tool.id,
              reason: "The server changed this tool since you looked; look again.",
            });
            continue;
          }
          const suggestion = suggestionOf(tool.review);
          // Read lets the agent call it by itself: an admin confirms they read every word.
          if (item.kind === "read" && suggestion?.kind !== "read" && !item.description_read) {
            skipped.push({
              tool_id: tool.id,
              reason: "Tick 'I have read the full description' to approve it as Read.",
            });
            continue;
          }
          await approve(trx, auth, row.id, {
            toolId: tool.id,
            kind: item.kind,
            group: item.group,
            timeoutS: item.timeout_s,
            ratePerMinute: item.rate_per_minute,
            contextInputs:
              item.context_inputs ?? (suggestion?.context_inputs as Record<string, unknown>) ?? {},
          });
          approved.push(tool.id);
          await audit(trx, {
            tenantId: auth.tenantId,
            actor: auth.userId,
            action: "mcp.tool_approved",
            target: `mcp_tool:${tool.id}`,
            details: {
              connection: row.name,
              tool: tool.name,
              kind: item.kind,
              suggested: suggestion?.kind ?? null,
              description_read: item.description_read,
              sha256: tool.contract_sha256,
            },
          });
        }
        return McpApproveResponseSchema.parse({ approved, skipped });
      });
    },
  );

  app.post(
    "/admin/mcp/:id/tools/approve-suggested",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Approve every tool whose AI suggestion is not flagged 'Check this'",
        params: UuidParams,
        response: { 200: McpApproveResponseSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const tools = await trx
          .selectFrom("mcp_tools")
          .select(["id", "name", "contract_sha256", "review", "state"])
          .where("connection_id", "=", row.id)
          .where("state", "in", ["pending", "changed"])
          .execute();
        const approved: string[] = [];
        const skipped: { tool_id: string; reason: string }[] = [];
        for (const tool of tools) {
          const suggestion = suggestionOf(tool.review);
          if (!suggestion || suggestion.for_sha256 !== tool.contract_sha256) {
            skipped.push({ tool_id: tool.id, reason: "No AI suggestion for this version yet." });
            continue;
          }
          if (suggestion.check_this) {
            skipped.push({
              tool_id: tool.id,
              reason: "Flagged 'Check this': approve it on its own.",
            });
            continue;
          }
          await approve(trx, auth, row.id, {
            toolId: tool.id,
            kind: suggestion.kind,
            group: suggestion.group,
            timeoutS: 15,
            ratePerMinute: 30,
            contextInputs: suggestion.context_inputs as Record<string, unknown>,
          });
          approved.push(tool.id);
        }
        if (approved.length) {
          await audit(trx, {
            tenantId: auth.tenantId,
            actor: auth.userId,
            action: "mcp.tools_approved_as_suggested",
            target: `mcp:${row.id}`,
            details: { connection: row.name, tools: approved.length, skipped: skipped.length },
          });
        }
        return McpApproveResponseSchema.parse({ approved, skipped });
      });
    },
  );

  app.post(
    "/admin/mcp/:id/tools/decline",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Decline tools: they stay listed and are never offered",
        params: UuidParams,
        body: McpDeclineRequestSchema,
        response: { 200: McpApproveResponseSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const declined = await trx
          .updateTable("mcp_tools")
          .set({ state: "declined", updated_at: sql`now()` })
          .where("connection_id", "=", row.id)
          .where("id", "in", request.body.tool_ids)
          .where("state", "in", ["pending", "changed", "approved"])
          .returning(["id", "name"])
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.tools_declined",
          target: `mcp:${row.id}`,
          details: { connection: row.name, tools: declined.map((d) => d.name) },
        });
        return McpApproveResponseSchema.parse({ approved: [], skipped: [] });
      });
    },
  );

  async function setSwitch(
    trx: Tx,
    auth: AuthContext,
    toolIds: string[],
    clientId: string,
    enabled: boolean,
  ) {
    const client = await trx
      .selectFrom("clients")
      .select("id")
      .where("id", "=", clientId)
      .executeTakeFirst();
    if (!client) throw new HttpProblem(404, "No such client.");
    for (const toolId of toolIds) {
      await trx
        .insertInto("tool_enablement")
        .values({
          tenant_id: auth.tenantId,
          client_id: clientId,
          mcp_tool_id: toolId,
          tool_name: null,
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
    }
  }

  app.put(
    "/admin/mcp/tools/:toolId/enablement",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Switch one MCP tool on or off for one client",
        params: ToolParams,
        body: McpEnablementRequestSchema,
        response: { 200: McpConnectionDetailSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { client_id: clientId, enabled } = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const tool = await trx
          .selectFrom("mcp_tools")
          .select(["id", "name", "state", "connection_id"])
          .where("id", "=", request.params.toolId)
          .executeTakeFirst();
        if (!tool) throw new HttpProblem(404, "No such MCP tool.");
        if (enabled && tool.state !== "approved") {
          throw new HttpProblem(422, "Approve the tool before switching it on for a client.");
        }
        await setSwitch(trx, auth, [tool.id], clientId, enabled);
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.tool_switched",
          target: `mcp_tool:${tool.id}`,
          details: { tool: tool.name, client_id: clientId, enabled },
        });
        return detail(trx, tool.connection_id);
      });
    },
  );

  app.put(
    "/admin/mcp/:id/enablement",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Switch every approved tool of a server on or off for one client",
        params: UuidParams,
        body: McpEnablementRequestSchema,
        response: { 200: McpConnectionDetailSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const { client_id: clientId, enabled } = request.body;
      return db.transaction(scope(auth), async (trx) => {
        const row = await connectionRow(trx, request.params.id);
        const tools = await trx
          .selectFrom("mcp_tools")
          .select("id")
          .where("connection_id", "=", row.id)
          .where("state", enabled ? "=" : "<>", enabled ? "approved" : "removed")
          .execute();
        await setSwitch(
          trx,
          auth,
          tools.map((t) => t.id),
          clientId,
          enabled,
        );
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.server_switched",
          target: `mcp:${row.id}`,
          details: { connection: row.name, client_id: clientId, enabled, tools: tools.length },
        });
        return detail(trx, row.id);
      });
    },
  );

  app.post(
    "/admin/mcp/:id/oauth/start",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Start the server's OAuth sign-in: open the returned URL",
        params: UuidParams,
        response: {
          200: McpOAuthStartResponseSchema,
          ...refusals,
          502: ProblemSchema,
          504: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const row = await db.transaction(scope(auth), (trx) => connectionRow(trx, request.params.id));
      if (row.auth_kind !== "oauth")
        throw new HttpProblem(422, "This connection does not sign in with OAuth.");
      const result = await rpc.request(
        OAUTH_QUEUE,
        auth.tenantId,
        {
          op: "start",
          connection_id: row.id,
          redirect_uri: mcp.oauthRedirectUri,
          user_id: auth.userId,
        },
        McpOAuthResultSchema,
        { timeoutMs },
      );
      if (!result.ok || !result.authorization_url) {
        throw new HttpProblem(422, result.error ?? "The sign-in could not start.");
      }
      await db.transaction(scope(auth), (trx) =>
        audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.sign_in_started",
          target: `mcp:${row.id}`,
          details: { name: row.name },
        }),
      );
      return { authorization_url: result.authorization_url };
    },
  );

  app.get(
    "/admin/mcp/oauth/callback",
    {
      schema: {
        tags: ["admin"],
        summary:
          "The authorization server's redirect after the admin signs in (a browser redirect)",
        querystring: CallbackQuerySchema,
        response: { 303: z.null() },
      },
    },
    async (request, reply) => {
      const auth = request.auth;
      if (!auth) return reply.redirect(`/login?next=${encodeURIComponent(MCP_PAGE)}`, 303);
      const query = request.query;
      if (auth.role !== "admin" || !query.state) {
        return reply.redirect(`${MCP_PAGE}?signin=failed`, 303);
      }
      let target = `${MCP_PAGE}?signin=failed`;
      try {
        const result = await rpc.request(
          OAUTH_QUEUE,
          auth.tenantId,
          {
            op: "finish",
            state: query.state,
            code: query.code ?? null,
            error: query.error
              ? `${query.error}${query.error_description ? `: ${query.error_description}` : ""}`.slice(
                  0,
                  500,
                )
              : null,
            iss: query.iss ?? null,
            user_id: auth.userId,
          },
          McpOAuthResultSchema,
          { timeoutMs },
        );
        const params = new URLSearchParams({ signin: result.ok ? "ok" : "failed" });
        if (result.connection_id) params.set("connection", result.connection_id);
        if (result.error) params.set("reason", result.error.slice(0, 200));
        target = `${MCP_PAGE}?${params.toString()}`;
        await db.transaction(scope(auth), (trx) =>
          audit(trx, {
            tenantId: auth.tenantId,
            actor: auth.userId,
            action: result.ok ? "mcp.signed_in" : "mcp.sign_in_failed",
            target: `mcp:${result.connection_id ?? "unknown"}`,
            details: { error: result.error ?? null },
          }),
        );
      } catch (error) {
        request.log.warn({ error: (error as Error).message }, "mcp oauth callback failed");
      }
      return reply.redirect(target, 303);
    },
  );

  // ------------------------------------------------------ Lanyard's own MCP server's tokens

  app.get(
    "/admin/mcp/client-tokens",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Tokens outside assistants use for Lanyard's read-only MCP server",
        response: { 200: McpClientTokenListSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const rows = await db.transaction(scope(authOf(request)), (trx) =>
        trx
          .selectFrom("mcp_client_tokens as t")
          .leftJoin("users as u", "u.id", "t.created_by")
          .selectAll("t")
          .select("u.display_name as creator")
          .orderBy("t.created_at", "desc")
          .execute(),
      );
      return McpClientTokenListSchema.parse({
        items: rows.map((r) => ({
          token_id: r.id,
          client_id: r.client_id,
          label: r.label,
          created_by: r.creator ?? null,
          created_at: iso(r.created_at),
          last_used_at: iso(r.last_used_at),
          revoked_at: iso(r.revoked_at),
        })),
      });
    },
  );

  app.post(
    "/admin/mcp/client-tokens",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Issue a token for one client: shown once, stored as a hash",
        body: McpClientTokenCreateSchema,
        response: { 201: McpClientTokenCreatedSchema, ...refusals },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const token = `lny_${randomBytes(32).toString("base64url")}`;
      const hash = createHash("sha256").update(token, "utf8").digest("hex");
      const row = await db.transaction(scope(auth), async (trx) => {
        const client = await trx
          .selectFrom("clients")
          .select("id")
          .where("id", "=", request.body.client_id)
          .executeTakeFirst();
        if (!client) throw new HttpProblem(404, "No such client.");
        const created = await trx
          .insertInto("mcp_client_tokens")
          .values({
            tenant_id: auth.tenantId,
            client_id: request.body.client_id,
            label: request.body.label,
            token_sha256: hash,
            created_by: auth.userId,
          })
          .returningAll()
          .executeTakeFirstOrThrow();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.client_token_issued",
          target: `mcp_token:${created.id}`,
          details: { client_id: created.client_id, label: created.label },
        });
        return created;
      });
      return reply.code(201).send(
        McpClientTokenCreatedSchema.parse({
          token_id: row.id,
          client_id: row.client_id,
          label: row.label,
          created_by: null,
          created_at: iso(row.created_at),
          last_used_at: null,
          revoked_at: null,
          token,
          endpoint: mcp.serverUrl,
        }),
      );
    },
  );

  app.delete(
    "/admin/mcp/client-tokens/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Revoke a token: it stops working at once",
        params: UuidParams,
        response: { 200: McpClientTokenSchema, ...refusals },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const row = await db.transaction(scope(auth), async (trx) => {
        const revoked = await trx
          .updateTable("mcp_client_tokens")
          .set({ revoked_at: sql`COALESCE(revoked_at, now())`, revoked_by: auth.userId })
          .where("id", "=", request.params.id)
          .returningAll()
          .executeTakeFirst();
        if (!revoked) throw new HttpProblem(404, "No such token.");
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mcp.client_token_revoked",
          target: `mcp_token:${revoked.id}`,
          details: { client_id: revoked.client_id, label: revoked.label },
        });
        return revoked;
      });
      return McpClientTokenSchema.parse({
        token_id: row.id,
        client_id: row.client_id,
        label: row.label,
        created_by: null,
        created_at: iso(row.created_at),
        last_used_at: iso(row.last_used_at),
        revoked_at: iso(row.revoked_at),
      });
    },
  );
};
