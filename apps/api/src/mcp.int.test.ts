// SPEC-32 against a real Postgres: MCP connections with sealed secrets that never come back,
// refused headers, approval (suggested, Read tick, stale contract), per-client switches and the
// Tools page groups, disconnect refused while an action uses the server, outward tokens issued
// once and revoked, and Run now on a case.
//
// The workflow is not running: the RPC answers are fakes, and tools are written as discovery
// and the AI review would leave them.
import {
  CaseClientActionListSchema,
  McpApproveResponseSchema,
  McpClientTokenCreatedSchema,
  McpClientTokenListSchema,
  McpConnectionDetailSchema,
  McpConnectionSchema,
  ToolListResponseSchema,
} from "@lanyard/ts-common/contracts";
import { createHash } from "node:crypto";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { FakeRpcClient } from "./rpc/client.js";
import {
  createTenant,
  login,
  startApp,
  type Session,
  type TestApp,
  type TestTenant,
} from "./testing/fixtures.js";

const SECRET = "specimen-synthetic-secret-token-4242";
const KEY = "bG9jYWwtZHVtbXktbWNwLXRva2VuLWtleS0zMmJ5dGU=";

let tenant: TestTenant;
let api: TestApp;
let admin: Session;
let coordinator: Session;
let rpc: FakeRpcClient;

const send = (
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  url: string,
  session: Session,
  payload?: unknown,
) =>
  api.app.inject({
    method,
    url,
    payload: payload as Record<string, unknown> | undefined,
    headers: { cookie: session.cookie, "x-csrf-token": session.csrf },
  });
const get = (url: string, session: Session) =>
  api.app.inject({ method: "GET", url, headers: { cookie: session.cookie } });

async function sql<T = Record<string, unknown>>(
  text: string,
  params: unknown[] = [],
): Promise<T[]> {
  const client = await tenant.admin.connect();
  try {
    await client.query("BEGIN");
    await client.query("SELECT set_config('app.tenant_id', $1, true)", [tenant.tenantId]);
    const result = await client.query(text, params);
    await client.query("COMMIT");
    return result.rows as T[];
  } catch (error) {
    await client.query("ROLLBACK");
    throw error;
  } finally {
    client.release();
  }
}

const sha = (n: string) => n.repeat(64);

function suggestion(kind: "read" | "write", checkThis: boolean, forSha: string) {
  return {
    summary: `A ${kind} tool.`,
    kind,
    ai_kind: kind,
    confidence: "high",
    reason: "From its name.",
    risk_flags: [],
    group: kind === "read" ? "checks" : "outcome",
    check_this: checkThis,
    guard_notes: [],
    input_mapping: {},
    trigger: kind === "write" ? "ready" : null,
    context_inputs: {},
    model: "scripted",
    reviewed_at: "2026-12-05T09:00:00Z",
    for_sha256: forSha,
  };
}

/** A tool as discovery and the AI review leave it. */
async function tool(connection: string, name: string, contract: string, review: unknown) {
  const [row] = await sql<{ id: string }>(
    `INSERT INTO mcp_tools (tenant_id, connection_id, name, description, input_schema,
       contract_sha256, state, review_status, review)
     VALUES ($1, $2, $3, 'A specimen tool.', '{"type":"object","properties":{"case_id":{"type":"string"}},"required":["case_id"]}',
       $4, 'pending', 'done', $5) RETURNING id`,
    [tenant.tenantId, connection, name, contract, JSON.stringify(review)],
  );
  return row!.id;
}

beforeAll(async () => {
  tenant = await createTenant();
  rpc = new FakeRpcClient((queue, body) => {
    if (queue === "rpc.mcp.discover") {
      const request = body as { connection_id: string };
      return {
        connection_id: request.connection_id,
        state: "connected",
        tools_found: 2,
        new: 2,
        changed: 0,
        removed: 0,
        review_requested: true,
        error: null,
      };
    }
    return { ok: false, error: "not in this test" };
  });
  api = await startApp(tenant, { LANYARD_SECRET_MCP_TOKEN_KEY: KEY }, { rpc });
  admin = await login(api.app, tenant.emails.admin);
  coordinator = await login(api.app, tenant.emails.lumio);
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

describe("connections", () => {
  it("seals a pasted token and never returns it", async () => {
    const created = await send("POST", "/v1/admin/mcp", admin, {
      name: "specimen-desk",
      url: "https://mcp.desk.example.test/mcp",
      transport: "streamable_http",
      auth: { kind: "bearer", token: SECRET },
    });
    expect(created.statusCode, created.body).toBe(201);
    expect(created.body).not.toContain(SECRET);
    const connection = McpConnectionSchema.parse(created.json());
    expect(connection.auth.kind).toBe("bearer");
    expect(connection.auth.secret_set_at).toBeTruthy();
    const [stored] = await sql<{ secret_sealed: string }>(
      "SELECT secret_sealed FROM mcp_connections WHERE id = $1",
      [connection.connection_id],
    );
    expect(stored!.secret_sealed.startsWith("v1.")).toBe(true);
    expect(stored!.secret_sealed).not.toContain(SECRET);
    for (const url of ["/v1/admin/mcp", `/v1/admin/mcp/${connection.connection_id}`]) {
      const read = await get(url, admin);
      expect(read.statusCode).toBe(200);
      expect(read.body).not.toContain(SECRET);
    }
    const audits = await sql<{ details: unknown }>(
      "SELECT details FROM audit_log WHERE action LIKE 'mcp.%'",
    );
    expect(JSON.stringify(audits)).not.toContain(SECRET);
    // An edit without the token keeps it; the discovery request goes to the action runner.
    const edited = await send("PATCH", `/v1/admin/mcp/${connection.connection_id}`, admin, {
      url: null,
      transport: "sse",
      auth: { kind: "bearer", token: null },
      enabled: null,
    });
    expect(edited.statusCode, edited.body).toBe(200);
    const [after] = await sql<{ secret_sealed: string }>(
      "SELECT secret_sealed FROM mcp_connections WHERE id = $1",
      [connection.connection_id],
    );
    expect(after!.secret_sealed).toBeTruthy();
    const discovered = await send(
      "POST",
      `/v1/admin/mcp/${connection.connection_id}/discover`,
      admin,
    );
    expect(discovered.statusCode).toBe(200);
    expect(rpc.calls.at(-1)?.queue).toBe("rpc.mcp.discover");
  });

  it("refuses headers the transport owns, and coordinators", async () => {
    const refused = await send("POST", "/v1/admin/mcp", admin, {
      name: "bad-headers",
      url: "https://mcp.example.test/mcp",
      auth: { kind: "headers", headers: [{ name: "Cookie", value: "x" }] },
    });
    expect(refused.statusCode).toBe(422);
    const forbidden = await get("/v1/admin/mcp", coordinator);
    expect(forbidden.statusCode).toBe(403);
  });
});

describe("approval and switches", () => {
  it("approves suggestions, asks for the tick on Read, refuses a stale contract", async () => {
    const created = McpConnectionSchema.parse(
      (
        await send("POST", "/v1/admin/mcp", admin, {
          name: "specimen-register",
          url: "https://mcp.register.example.test/mcp",
          auth: { kind: "none" },
        })
      ).json(),
    );
    const id = created.connection_id;
    const lookup = await tool(id, "lookup_licence", sha("a"), suggestion("read", false, sha("a")));
    const flagged = await tool(id, "send_reminder", sha("b"), suggestion("write", true, sha("b")));
    const ticket = await tool(id, "create_ticket", sha("c"), suggestion("write", false, sha("c")));

    const suggested = McpApproveResponseSchema.parse(
      (await send("POST", `/v1/admin/mcp/${id}/tools/approve-suggested`, admin)).json(),
    );
    expect(new Set(suggested.approved)).toEqual(new Set([lookup, ticket]));
    expect(suggested.skipped?.map((s) => s.tool_id)).toEqual([flagged]);

    const item = {
      tool_id: flagged,
      kind: "read",
      group: "checks",
      timeout_s: 15,
      rate_per_minute: 30,
    };
    const noTick = McpApproveResponseSchema.parse(
      (
        await send("POST", `/v1/admin/mcp/${id}/tools/approve`, admin, {
          tools: [{ ...item, description_read: false, sha256: sha("b") }],
        })
      ).json(),
    );
    expect(noTick.skipped?.[0]?.reason).toMatch(/read the full description/);
    const stale = McpApproveResponseSchema.parse(
      (
        await send("POST", `/v1/admin/mcp/${id}/tools/approve`, admin, {
          tools: [{ ...item, description_read: true, sha256: sha("e") }],
        })
      ).json(),
    );
    expect(stale.skipped?.[0]?.reason).toMatch(/changed this tool since you looked/);
    const ticked = McpApproveResponseSchema.parse(
      (
        await send("POST", `/v1/admin/mcp/${id}/tools/approve`, admin, {
          tools: [{ ...item, description_read: true, sha256: sha("b") }],
        })
      ).json(),
    );
    expect(ticked.approved).toEqual([flagged]);

    // Switching on: a pending tool cannot; an approved one can, and shows on the Tools page.
    const [pending] = await sql<{ id: string }>(
      `INSERT INTO mcp_tools (tenant_id, connection_id, name, description, contract_sha256)
       VALUES ($1, $2, 'not_yet', 'x', $3) RETURNING id`,
      [tenant.tenantId, id, sha("d")],
    );
    const early = await send("PUT", `/v1/admin/mcp/tools/${pending!.id}/enablement`, admin, {
      client_id: "lumio",
      enabled: true,
    });
    expect(early.statusCode).toBe(422);
    const on = await send("PUT", `/v1/admin/mcp/tools/${lookup}/enablement`, admin, {
      client_id: "lumio",
      enabled: true,
    });
    expect(on.statusCode, on.body).toBe(200);
    const all = await send("PUT", `/v1/admin/mcp/${id}/enablement`, admin, {
      client_id: "northbank",
      enabled: true,
    });
    const detail = McpConnectionDetailSchema.parse(all.json());
    const switched = detail.tools?.filter((t) =>
      t.clients?.some((c) => c.client_id === "northbank" && c.enabled),
    );
    expect(switched?.map((t) => t.name).sort()).toEqual([
      "create_ticket",
      "lookup_licence",
      "send_reminder",
    ]);

    const tools = ToolListResponseSchema.parse((await get("/v1/admin/tools", admin)).json());
    const server = tools.servers?.find((s) => s.name === "specimen-register");
    const row = server?.tools?.find((t) => t.name === "lookup_licence");
    expect(row?.kind).toBe("read");
    expect(row?.clients).toEqual(
      expect.arrayContaining([
        { client_id: "lumio", enabled: true },
        { client_id: "northbank", enabled: true },
      ]),
    );
    expect(server?.needs_review).toBe(1);
  });

  it("refuses to disconnect a server a client's action uses", async () => {
    const created = McpConnectionSchema.parse(
      (
        await send("POST", "/v1/admin/mcp", admin, {
          name: "used-desk",
          url: "https://mcp.used.example.test/mcp",
          auth: { kind: "none" },
        })
      ).json(),
    );
    await sql(
      `UPDATE clients SET settings = jsonb_set(COALESCE(settings, '{}'::jsonb), '{mcp_actions}',
         $1::jsonb) WHERE id = 'lumio'`,
      [
        JSON.stringify([
          {
            action_id: "starter-ticket",
            label: "Open a ticket",
            connection: "used-desk",
            tool: "create_ticket",
            trigger: "manual",
            approval: "approval_required",
            inputs: {},
          },
        ]),
      ],
    );
    const refused = await send("DELETE", `/v1/admin/mcp/${created.connection_id}`, admin);
    expect(refused.statusCode).toBe(409);
  });
});

describe("Run now", () => {
  it("lists the client's actions and sends a run as a decision", async () => {
    const listed = CaseClientActionListSchema.parse(
      (await get(`/v1/cases/${tenant.cases.lumio}/client-actions`, coordinator)).json(),
    );
    expect(listed.items?.map((a) => a.action_id)).toEqual(["starter-ticket"]);
    const run = await send(
      "POST",
      `/v1/cases/${tenant.cases.lumio}/client-actions/starter-ticket/run`,
      coordinator,
    );
    expect(run.statusCode, run.body).toBe(202);
    const [sent] = await sql<{ envelope: { payload: { decision: unknown } } }>(
      `SELECT envelope FROM outbox WHERE event_type = 'case.review_decided' AND case_id = $1
        ORDER BY id DESC LIMIT 1`,
      [tenant.cases.lumio],
    );
    expect(sent!.envelope.payload.decision).toEqual({
      kind: "run_client_action",
      action_id: "starter-ticket",
    });
    const unknown = await send(
      "POST",
      `/v1/cases/${tenant.cases.lumio}/client-actions/nothing-here/run`,
      coordinator,
    );
    expect(unknown.statusCode).toBe(404);
  });
});

describe("tokens for Lanyard's own MCP server", () => {
  it("shows a token once, stores its hash, and revokes it", async () => {
    const issued = await send("POST", "/v1/admin/mcp/client-tokens", admin, {
      client_id: "lumio",
      label: "Lumio HR assistant",
    });
    expect(issued.statusCode, issued.body).toBe(201);
    const token = McpClientTokenCreatedSchema.parse(issued.json());
    expect(token.token.startsWith("lny_")).toBe(true);
    const [row] = await sql<{ token_sha256: string }>(
      "SELECT token_sha256 FROM mcp_client_tokens WHERE id = $1",
      [token.token_id],
    );
    expect(row!.token_sha256).toBe(createHash("sha256").update(token.token).digest("hex"));
    const list = await get("/v1/admin/mcp/client-tokens", admin);
    expect(list.body).not.toContain(token.token);
    expect(McpClientTokenListSchema.parse(list.json()).items).toHaveLength(1);
    const revoked = await send("DELETE", `/v1/admin/mcp/client-tokens/${token.token_id}`, admin);
    expect(revoked.statusCode).toBe(200);
    const [after] = await sql<{ revoked_at: Date | null }>(
      "SELECT revoked_at FROM mcp_client_tokens WHERE id = $1",
      [token.token_id],
    );
    expect(after!.revoked_at).toBeTruthy();
  });
});
