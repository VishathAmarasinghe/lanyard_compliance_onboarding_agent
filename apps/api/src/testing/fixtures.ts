// Integration-test fixtures: one throwaway tenant per run, created through an admin connection
// (the API's own role may not write cases) and removed afterwards. Synthetic people only.
import { randomBytes } from "node:crypto";

import { hash } from "@node-rs/argon2";
import pg from "pg";

import { buildApp, type App, type AppDependencies } from "../app.js";
import { loadConfig, type Config } from "../config.js";
import { Database, poolConfig } from "../db/database.js";
import { ValkeyStore } from "../kv/store.js";
import { S3ObjectStore } from "../storage/object-store.js";
import { CaseChangeHub, PostgresCaseListener } from "../stream/notifications.js";

export const PASSWORD = "integration-test-password";

export interface TestTenant {
  tenantId: string;
  prefix: string;
  users: { lumio: string; northbank: string; lead: string; admin: string };
  emails: {
    lumio: string;
    northbank: string;
    lead: string;
    admin: string;
    kasun: string;
    priya: string;
  };
  placements: { kasunLumio: string; priyaNorthbank: string };
  cases: { lumio: string; northbank: string; triage: string };
  admin: pg.Pool;
  cleanup(): Promise<void>;
}

export function adminPool(): pg.Pool {
  return new pg.Pool({
    host: process.env.POSTGRES_HOST ?? "127.0.0.1",
    port: Number(process.env.POSTGRES_PORT ?? process.env.POSTGRES_HOST_PORT ?? 5433),
    database: process.env.POSTGRES_DB ?? "lanyard",
    user: process.env.POSTGRES_ADMIN_USER,
    password: process.env.POSTGRES_ADMIN_PASSWORD,
    max: 3,
  });
}

const TENANT_TABLES = [
  "rule_draft_steps",
  "rule_drafts",
  "knowledge_chat_actions",
  "knowledge_chat_steps",
  "knowledge_chat_turns",
  "knowledge_chats",
  "activity_steps",
  "activity",
  "audit_samples",
  "dataset_candidates",
  "reviews",
  "approvals",
  "signoff_tokens",
  "batch_rows",
  "batches",
  "mcp_client_tokens",
  "mcp_calls",
  "mcp_oauth_flows",
  "tool_enablement",
  "mcp_tools",
  "mcp_tool_descriptions",
  "mcp_connections",
  "requirements",
  "rule_sets",
  "outbox",
  "inbox",
  "case_events",
  "decisions",
  "documents",
  "upload_files",
  "uploads",
  "inbound_emails",
  "cases",
  "placements",
  "candidates",
  "sessions",
  "user_client_assignments",
  "audit_log",
  "mailbox_connections",
  "users",
  "mailbox_cursors",
  "client_settings_versions",
  "knowledge_documents",
  "clients",
  "case_counters",
];

export async function createTenant(): Promise<TestTenant> {
  const admin = adminPool();
  const suffix = randomBytes(4).toString("hex");
  const tenantId = `it_${suffix}`;
  const prefix = `Z${[...randomBytes(3)].map((b) => String.fromCharCode(65 + (b % 26))).join("")}`;
  const passwordHash = await hash(PASSWORD);
  const emails = {
    lumio: `dilini.${suffix}@talentbridge.example.test`,
    northbank: `tom.${suffix}@talentbridge.example.test`,
    lead: `anjali.${suffix}@talentbridge.example.test`,
    admin: `admin.${suffix}@talentbridge.example.test`,
    kasun: `kasun.${suffix}@example.test`,
    priya: `priya.${suffix}@example.test`,
  };
  const cases = {
    lumio: `${prefix}-2026-0001`,
    northbank: `${prefix}-2026-0002`,
    triage: `${prefix}-2026-0003`,
  };

  const client = await admin.connect();
  try {
    await client.query("BEGIN");
    await client.query("SELECT set_config('app.tenant_id', $1, true)", [tenantId]);
    await client.query("INSERT INTO tenants (id, name, case_prefix) VALUES ($1, 'IT tenant', $2)", [
      tenantId,
      prefix,
    ]);
    for (const [id, name, country] of [
      ["lumio", "Lumio", "LK"],
      ["northbank", "Northbank", "GB"],
    ]) {
      await client.query(
        `INSERT INTO clients (tenant_id, id, name, country, auto_approval, automation_enabled, settings, settings_version)
         VALUES ($1, $2, $3, $4, false, true, '{}', 1)`,
        [tenantId, id, name, country],
      );
    }
    const user = async (email: string, name: string, role: string) =>
      (
        await client.query<{ id: string }>(
          `INSERT INTO users (tenant_id, email, display_name, role, password_hash) VALUES ($1, $2, $3, $4, $5) RETURNING id`,
          [tenantId, email, name, role, passwordHash],
        )
      ).rows[0]!.id;
    const users = {
      lumio: await user(emails.lumio, "Dilini Test", "coordinator"),
      northbank: await user(emails.northbank, "Tom Test", "coordinator"),
      lead: await user(emails.lead, "Anjali Test", "compliance_lead"),
      admin: await user(emails.admin, "Admin Test", "admin"),
    };
    await client.query(
      `INSERT INTO user_client_assignments (tenant_id, user_id, client_id) VALUES ($1, $2, 'lumio'), ($1, $3, 'northbank')`,
      [tenantId, users.lumio, users.northbank],
    );
    const candidate = async (ref: string, name: string, email: string) =>
      (
        await client.query<{ id: string }>(
          `INSERT INTO candidates (tenant_id, external_ref, full_name, email) VALUES ($1, $2, $3, $4) RETURNING id`,
          [tenantId, ref, name, email],
        )
      ).rows[0]!.id;
    const kasun = await candidate("CA-1", "Kasun Perera", emails.kasun);
    const priya = await candidate("CA-2", "Priya Suresh Nair", emails.priya);
    const placement = async (ref: string, candidateId: string, clientId: string, country: string) =>
      (
        await client.query<{ id: string }>(
          `INSERT INTO placements (tenant_id, external_ref, candidate_id, client_id, role, contract_type, country, start_date)
           VALUES ($1, $2, $3, $4, 'Engineer', 'contractor', $5, current_date + 14) RETURNING id`,
          [tenantId, ref, candidateId, clientId, country],
        )
      ).rows[0]!.id;
    const placements = {
      kasunLumio: await placement("PL-1", kasun, "lumio", "LK"),
      priyaNorthbank: await placement("PL-2", priya, "northbank", "GB"),
    };
    await client.query(
      `INSERT INTO cases (id, tenant_id, client_id, placement_id, candidate_id, state, version, priority, start_date)
       VALUES ($1, $2, 'lumio', $3, $4, 'needs_review', 2, 'urgent', current_date + 14),
              ($5, $2, 'northbank', $6, $7, 'waiting_on_candidate', 1, 'normal', current_date + 14)`,
      [
        cases.lumio,
        tenantId,
        placements.kasunLumio,
        kasun,
        cases.northbank,
        placements.priyaNorthbank,
        priya,
      ],
    );
    await client.query(
      `INSERT INTO cases (id, tenant_id, state, version, triage) VALUES ($1, $2, 'needs_review', 1, true)`,
      [cases.triage, tenantId],
    );
    await client.query(
      `INSERT INTO case_events (tenant_id, case_id, seq, type, payload, actor, state)
       VALUES ($1, $2, 1, 'files_received', '{"summary": "1 file received"}', 'system', 'received'),
              ($1, $2, 2, 'state_changed', '{"summary": "Needs review"}', 'system', 'needs_review')`,
      [tenantId, cases.lumio],
    );
    await client.query(
      `INSERT INTO decisions (tenant_id, case_id, case_version, proposed_route, final_route, reasons, items)
       VALUES ($1, $2, 2, 'needs_review', 'needs_review', $3, $4)`,
      [
        tenantId,
        cases.lumio,
        JSON.stringify([
          {
            code: "STUB_REVIEW",
            text: "A person must review this case.",
            citations: ["workflow.stub"],
          },
        ]),
        JSON.stringify([{ requirement_id: "agency.photo_id", status: "uncertain", evidence: [] }]),
      ],
    );
    await client.query("COMMIT");
    return {
      tenantId,
      prefix,
      users,
      emails,
      placements,
      cases,
      admin,
      cleanup: async () => {
        const c = await admin.connect();
        try {
          await c.query("BEGIN");
          // Bypass the append-only triggers and foreign keys for this test tenant only.
          await c.query("SET LOCAL session_replication_role = replica");
          for (const table of TENANT_TABLES)
            await c.query(`DELETE FROM ${table} WHERE tenant_id = $1`, [tenantId]);
          await c.query("DELETE FROM tenants WHERE id = $1", [tenantId]);
          await c.query("COMMIT");
        } finally {
          c.release();
          await admin.end();
        }
      },
    };
  } catch (error) {
    await client.query("ROLLBACK");
    await admin.end();
    throw error;
  } finally {
    client.release();
  }
}

export interface TestApp extends App {
  config: Config;
  db: Database;
  hub: CaseChangeHub;
  listener: PostgresCaseListener;
  close(): Promise<void>;
}

export async function startApp(
  tenant: TestTenant,
  env: Record<string, string> = {},
  extra: Pick<AppDependencies, "rpc" | "signer" | "signoffSecret" | "mailbox"> = {},
): Promise<TestApp> {
  const config = loadConfig({
    ...process.env,
    API_TENANT_ID: tenant.tenantId,
    COOKIE_SECURE: "false",
    EMAIL_MODE: "test",
    ...env,
  });
  const db = Database.connect(config.postgres);
  const kv = ValkeyStore.connect(config.valkey);
  const quarantine = new S3ObjectStore(config.s3);
  const hub = new CaseChangeHub();
  const built = await buildApp({
    config,
    db,
    kv,
    quarantine,
    caseChanges: hub,
    logger: false,
    ...extra,
  });
  const listener = new PostgresCaseListener(
    poolConfig(config.postgres, "lanyard-api-it"),
    hub,
    built.app.log,
  );
  await listener.start();
  return {
    ...built,
    config,
    db,
    hub,
    listener,
    close: async () => {
      await built.app.close();
      await listener.stop();
      await db.close();
      await kv.close();
      quarantine.close();
    },
  };
}

export interface Session {
  cookie: string;
  csrf: string;
}

export async function login(app: App["app"], email: string, password = PASSWORD): Promise<Session> {
  const response = await app.inject({
    method: "POST",
    url: "/v1/auth/login",
    payload: { email, password },
  });
  if (response.statusCode !== 200)
    throw new Error(`login failed: ${response.statusCode} ${response.body}`);
  const cookies = response.cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  return { cookie: cookies, csrf: (response.json() as { csrf_token: string }).csrf_token };
}
