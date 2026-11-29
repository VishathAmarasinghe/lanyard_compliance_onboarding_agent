// SPEC-28 against a real Postgres and Valkey: connecting the mailbox from Settings → Email.
// Google is faked (the OAuth exchange and the Gmail calls); everything else is the real app.
import type { AuthClient } from "google-auth-library";
import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";

import type { GmailApi } from "./intake/adapters/gmail/client.js";
import { TokenSealer } from "./mailbox/crypto.js";
import { SCOPE_GMAIL_READONLY, SCOPE_GMAIL_SEND, type MailboxOAuth } from "./mailbox/google.js";
import {
  createTenant,
  login,
  startApp,
  type Session,
  type TestApp,
  type TestTenant,
} from "./testing/fixtures.js";

const ADDRESS = "compliance@talentbridge.example.test";
const TOKEN = "rt-SPECIMEN-SYNTHETIC-refresh-token";
const ALL = ["openid", "email", SCOPE_GMAIL_READONLY, SCOPE_GMAIL_SEND];

/** Google's side, scripted per authorisation code. */
class FakeOAuth implements MailboxOAuth {
  readonly revoked: string[] = [];
  revokeFails = false;

  async pkce() {
    return { verifier: "v".repeat(64), challenge: "c".repeat(43) };
  }

  authorizeUrl({ state }: { state: string }) {
    return `https://accounts.google.com/o/oauth2/v2/auth?state=${state}`;
  }

  async exchange(code: string, verifier: string) {
    if (verifier !== "v".repeat(64)) throw new Error("bad verifier");
    if (code === "no-read") return { refreshToken: TOKEN, scopes: ["openid", SCOPE_GMAIL_SEND] };
    if (code === "no-send")
      return { refreshToken: TOKEN, scopes: ["openid", SCOPE_GMAIL_READONLY] };
    return { refreshToken: TOKEN, scopes: ALL };
  }

  client(refreshToken: string) {
    return { refreshToken } as unknown as AuthClient;
  }

  async revoke(token: string) {
    if (this.revokeFails) throw new Error("revoke endpoint down");
    this.revoked.push(token);
  }
}

class FakeGmail implements Partial<GmailApi> {
  static refused = false;
  static stopped = 0;

  async profile() {
    if (FakeGmail.refused) throw new Error("invalid_grant: Token has been expired or revoked.");
    return { emailAddress: ADDRESS.toUpperCase(), historyId: "1000" };
  }

  async stop() {
    FakeGmail.stopped += 1;
  }

  async watch() {
    return { historyId: "1000", expiration: new Date(Date.now() + 7 * 86_400_000) };
  }
}

let tenant: TestTenant;
let api: TestApp;
let oauth: FakeOAuth;
let admin: Session;

async function sql<T = Record<string, unknown>>(text: string, params: unknown[] = []) {
  const client = await tenant.admin.connect();
  try {
    await client.query("BEGIN");
    await client.query("SELECT set_config('app.tenant_id', $1, true)", [tenant.tenantId]);
    const result = await client.query(text, params);
    await client.query("COMMIT");
    return result.rows as T[];
  } finally {
    client.release();
  }
}

async function startConnect(session: Session): Promise<string> {
  const response = await api.app.inject({
    method: "POST",
    url: "/v1/admin/mailbox/connect",
    headers: { cookie: session.cookie, "x-csrf-token": session.csrf },
  });
  expect(response.statusCode).toBe(200);
  const url = new URL(response.json<{ authorize_url: string }>().authorize_url);
  return url.searchParams.get("state") ?? "";
}

async function callback(session: Session | null, query: Record<string, string>) {
  const response = await api.app.inject({
    method: "GET",
    url: `/v1/admin/mailbox/oauth/callback?${new URLSearchParams(query)}`,
    headers: session ? { cookie: session.cookie } : {},
  });
  expect(response.statusCode).toBe(303);
  return response.headers.location as string;
}

async function view(session: Session = admin) {
  const response = await api.app.inject({
    method: "GET",
    url: "/v1/admin/mailbox",
    headers: { cookie: session.cookie },
  });
  expect(response.statusCode).toBe(200);
  expect(response.body).not.toContain(TOKEN);
  return response.json<Record<string, unknown>>();
}

async function connect(code = "good"): Promise<string> {
  return callback(admin, { state: await startConnect(admin), code });
}

beforeAll(async () => {
  tenant = await createTenant();
  oauth = new FakeOAuth();
  api = await startApp(
    tenant,
    {
      GOOGLE_OAUTH_CLIENT_ID: "test-client.apps.googleusercontent.com",
      GOOGLE_OAUTH_REDIRECT_URI: "https://lanyard.example.test/v1/admin/mailbox/oauth/callback",
    },
    {
      mailbox: {
        google: { oauth, sealer: TokenSealer.fromSecret(Buffer.alloc(32, 3).toString("base64")) },
        gmailFor: () => new FakeGmail() as unknown as GmailApi,
      },
    },
  );
  admin = await login(api.app, tenant.emails.admin);
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

beforeEach(async () => {
  FakeGmail.refused = false;
  oauth.revokeFails = false;
  await sql("DELETE FROM mailbox_connections WHERE tenant_id = $1", [tenant.tenantId]);
});

describe("Settings → Email", () => {
  it("is for admins only", async () => {
    const coordinator = await login(api.app, tenant.emails.lumio);
    const response = await api.app.inject({
      method: "POST",
      url: "/v1/admin/mailbox/connect",
      headers: { cookie: coordinator.cookie, "x-csrf-token": coordinator.csrf },
    });
    expect(response.statusCode).toBe(403);
    expect(await callback(coordinator, { state: "x".repeat(43), code: "good" })).toBe(
      "/admin/email?mailbox=invalid_state",
    );
  });

  it("starts with no mailbox and says sign-in with Google is set up", async () => {
    expect(await view()).toMatchObject({
      status: "not_connected",
      oauth_configured: true,
      intake_mode: "test",
    });
  });

  it("connects a mailbox, sealing the token, and audits it", async () => {
    expect(await connect()).toBe("/admin/email?mailbox=connected");
    expect(await view()).toMatchObject({
      status: "connected",
      email_address: ADDRESS,
      can_read: true,
      can_send: true,
      last_error: null,
    });
    const [row] = await sql<{ refresh_token_sealed: string; connected_by: string }>(
      "SELECT refresh_token_sealed, connected_by FROM mailbox_connections " +
        "WHERE tenant_id = $1 AND status = 'connected'",
      [tenant.tenantId],
    );
    expect(row?.refresh_token_sealed.startsWith("v1.")).toBe(true);
    expect(row?.refresh_token_sealed).not.toContain(TOKEN);
    expect(row?.connected_by).toBe(tenant.users.admin);
    const audit = await sql<{ action: string }>(
      "SELECT action FROM audit_log WHERE tenant_id = $1 AND action LIKE 'mailbox.%' ORDER BY id DESC LIMIT 1",
      [tenant.tenantId],
    );
    expect(audit[0]?.action).toMatch(/^mailbox\.(re)?connected$/);
    expect((await api.mailbox.current())?.address).toBe(ADDRESS);
  });

  it("uses a state once, and only from the session that started it", async () => {
    const state = await startConnect(admin);
    expect(await callback(admin, { state, code: "good" })).toBe("/admin/email?mailbox=connected");
    expect(await callback(admin, { state, code: "good" })).toBe(
      "/admin/email?mailbox=invalid_state",
    );

    const other = await login(api.app, tenant.emails.admin); // a second session, same admin
    const foreign = await startConnect(other);
    expect(await callback(admin, { state: foreign, code: "good" })).toBe(
      "/admin/email?mailbox=invalid_state",
    );
    expect(await callback(admin, { state: "made-up", code: "good" })).toBe(
      "/admin/email?mailbox=invalid_state",
    );
  });

  it("sends a signed-out browser to the login page and stores nothing", async () => {
    const state = await startConnect(admin);
    expect(await callback(null, { state, code: "good" })).toBe("/login?next=%2Fadmin%2Femail");
    expect((await view()).status).toBe("not_connected");
  });

  it("refuses a grant without read access and keeps one without send access", async () => {
    expect(await connect("no-read")).toBe("/admin/email?mailbox=missing_read_scope");
    expect((await view()).status).toBe("not_connected");
    expect(
      await callback(admin, { state: await startConnect(admin), error: "access_denied" }),
    ).toBe("/admin/email?mailbox=denied");
    expect(await connect("no-send")).toBe("/admin/email?mailbox=connected");
    expect(await view()).toMatchObject({ status: "connected", can_read: true, can_send: false });
  });

  it("flags the mailbox when Google refuses the token, and a check repairs it", async () => {
    await connect();
    FakeGmail.refused = true;
    const check = async () =>
      api.app.inject({
        method: "POST",
        url: "/v1/admin/mailbox/check",
        headers: { cookie: admin.cookie, "x-csrf-token": admin.csrf },
      });
    const flagged = await check();
    expect(flagged.statusCode).toBe(200);
    expect(flagged.json()).toMatchObject({ status: "needs_reconnect" });
    expect(flagged.json<{ last_error: string }>().last_error).toMatch(/Reconnect/);
    expect(await api.mailbox.current()).toBeNull();

    FakeGmail.refused = false;
    expect((await check()).json()).toMatchObject({ status: "connected", last_error: null });
  });

  it("reconnecting replaces the connection, leaving one live row", async () => {
    await connect();
    await connect();
    const rows = await sql<{ status: string; sealed: boolean }>(
      "SELECT status, refresh_token_sealed IS NOT NULL AS sealed FROM mailbox_connections " +
        "WHERE tenant_id = $1 ORDER BY connected_at",
      [tenant.tenantId],
    );
    expect(rows.map((r) => [r.status, r.sealed])).toEqual([
      ["disconnected", false],
      ["connected", true],
    ]);
    // Replacing never revokes: for the same account it would revoke the new grant too.
    expect(oauth.revoked).toEqual([]);
  });

  it("disconnects: stops the watch, revokes, forgets the token, even if revoking fails", async () => {
    await connect();
    const stopped = FakeGmail.stopped;
    oauth.revokeFails = true;
    const response = await api.app.inject({
      method: "DELETE",
      url: "/v1/admin/mailbox",
      headers: { cookie: admin.cookie, "x-csrf-token": admin.csrf },
    });
    expect(response.statusCode).toBe(200);
    expect(response.json()).toMatchObject({ status: "not_connected" });
    expect(FakeGmail.stopped).toBe(stopped + 1);
    const [row] = await sql<{ status: string; refresh_token_sealed: string | null }>(
      "SELECT status, refresh_token_sealed FROM mailbox_connections WHERE tenant_id = $1",
      [tenant.tenantId],
    );
    expect(row).toEqual({ status: "disconnected", refresh_token_sealed: null });
    const [entry] = await sql<{ details: { revoked: boolean } }>(
      "SELECT details FROM audit_log WHERE tenant_id = $1 AND action = 'mailbox.disconnected' ORDER BY id DESC LIMIT 1",
      [tenant.tenantId],
    );
    expect(entry?.details.revoked).toBe(false);
    expect(await api.mailbox.current()).toBeNull();
  });
});
