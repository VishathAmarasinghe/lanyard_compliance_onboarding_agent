// SPEC-05 acceptance against a real Postgres (and Valkey): login and its rate limit, problem
// responses, client separation on reads and on the stream, the case record, and SSE.
import {
  CaseDetailSchema,
  CaseListResponseSchema,
  CaseRecordSchema,
} from "@lanyard/ts-common/contracts";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import {
  createTenant,
  login,
  PASSWORD,
  startApp,
  type TestApp,
  type TestTenant,
} from "./testing/fixtures.js";

let tenant: TestTenant;
let api: TestApp;

beforeAll(async () => {
  tenant = await createTenant();
  api = await startApp(tenant, { LOGIN_MAX_FAILURES: "3" });
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

const get = (url: string, cookie: string) =>
  api.app.inject({ method: "GET", url, headers: { cookie } });

describe("login, sessions and roles", () => {
  it("signs the seeded-style coordinator in and out", async () => {
    const session = await login(api.app, tenant.emails.lumio);
    const me = await get("/v1/auth/me", session.cookie);
    expect(me.statusCode).toBe(200);
    expect(me.json()).toMatchObject({ role: "coordinator", client_ids: ["lumio"] });

    const noCsrf = await api.app.inject({
      method: "POST",
      url: "/v1/auth/logout",
      headers: { cookie: session.cookie },
    });
    expect(noCsrf.statusCode).toBe(403);
    const out = await api.app.inject({
      method: "POST",
      url: "/v1/auth/logout",
      headers: { cookie: session.cookie, "x-csrf-token": session.csrf },
    });
    expect(out.statusCode).toBe(204);
    expect((await get("/v1/auth/me", session.cookie)).statusCode).toBe(401);
  });

  it("rate-limits a wrong password after repeated tries", async () => {
    const attempt = (password: string) =>
      api.app.inject({
        method: "POST",
        url: "/v1/auth/login",
        payload: { email: tenant.emails.admin, password },
      });
    const statuses = [];
    for (let i = 0; i < 4; i += 1) statuses.push((await attempt("wrong-password-123")).statusCode);
    expect(statuses).toEqual([401, 401, 401, 429]);
    const limited = await attempt(PASSWORD);
    expect(limited.statusCode).toBe(429);
    expect(limited.headers["content-type"]).toContain("application/problem+json");
    expect(limited.headers["retry-after"]).toBeDefined();
  });

  it("answers an invalid body with a 400 problem naming the field", async () => {
    const response = await api.app.inject({
      method: "POST",
      url: "/v1/auth/login",
      payload: { email: "nope" },
    });
    expect(response.statusCode).toBe(400);
    expect(response.headers["content-type"]).toContain("application/problem+json");
    const body = response.json() as { status: number; errors: Array<{ path: string }> };
    expect(body.status).toBe(400);
    expect(body.errors.map((e) => e.path)).toEqual(
      expect.arrayContaining(["body.email", "body.password"]),
    );
  });

  it("refuses case reads without a session", async () => {
    expect((await api.app.inject({ method: "GET", url: "/v1/cases" })).statusCode).toBe(401);
  });
});

describe("cases", () => {
  it("shows a coordinator only their clients' cases (and triage), in urgency order", async () => {
    const lumio = await login(api.app, tenant.emails.lumio);
    const list = CaseListResponseSchema.parse((await get("/v1/cases", lumio.cookie)).json());
    expect(list.items.map((c) => c.case_id).sort()).toEqual(
      [tenant.cases.lumio, tenant.cases.triage].sort(),
    );
    // Triage first (a person must choose the placement), then urgent before normal (ADR-0046).
    expect(list.items.map((c) => c.case_id)).toEqual([tenant.cases.triage, tenant.cases.lumio]);

    const northbank = await login(api.app, tenant.emails.northbank);
    const theirs = CaseListResponseSchema.parse((await get("/v1/cases", northbank.cookie)).json());
    expect(theirs.items.map((c) => c.case_id)).not.toContain(tenant.cases.lumio);
    expect((await get(`/v1/cases/${tenant.cases.lumio}`, northbank.cookie)).statusCode).toBe(404);
  });

  it("pages with a cursor and filters by attention", async () => {
    const lead = await login(api.app, tenant.emails.lead);
    const first = CaseListResponseSchema.parse(
      (await get("/v1/cases?limit=1", lead.cookie)).json(),
    );
    expect(first.items).toHaveLength(1);
    expect(first.next_cursor).not.toBeNull();
    const second = CaseListResponseSchema.parse(
      (await get(`/v1/cases?limit=1&cursor=${first.next_cursor}`, lead.cookie)).json(),
    );
    expect(second.items[0]?.case_id).not.toBe(first.items[0]?.case_id);
    const attention = CaseListResponseSchema.parse(
      (await get("/v1/cases?attention=true", lead.cookie)).json(),
    );
    expect(attention.items.map((c) => c.case_id)).not.toContain(tenant.cases.northbank);
    expect((await get("/v1/cases?cursor=garbage", lead.cookie)).statusCode).toBe(400);
  });

  it("returns the case detail and the case record as their contracts", async () => {
    const lumio = await login(api.app, tenant.emails.lumio);
    const detail = CaseDetailSchema.parse(
      (await get(`/v1/cases/${tenant.cases.lumio}`, lumio.cookie)).json(),
    );
    expect(detail.timeline?.map((e) => e.type)).toEqual(["files_received", "state_changed"]);
    expect(detail.placement?.client_id).toBe("lumio");

    const record = await get(`/v1/cases/${tenant.cases.lumio}/record`, lumio.cookie);
    expect(record.statusCode).toBe(200);
    const parsed = CaseRecordSchema.parse(record.json());
    expect(parsed).toMatchObject({
      case_id: tenant.cases.lumio,
      client: "lumio",
      route: "needs_review",
    });

    const triage = await get(`/v1/cases/${tenant.cases.triage}/record`, lumio.cookie);
    expect(triage.statusCode).toBe(409);
  });
});

describe("live updates", () => {
  async function stream(cookie: string, port: number) {
    const controller = new AbortController();
    const response = await fetch(`http://127.0.0.1:${port}/v1/stream`, {
      headers: { cookie },
      signal: controller.signal,
    });
    expect(response.status).toBe(200);
    const reader = response.body!.getReader();
    let text = "";
    void (async () => {
      try {
        for (;;) {
          const chunk = await reader.read();
          if (chunk.done) break;
          text += new TextDecoder().decode(chunk.value);
        }
      } catch {
        // aborted
      }
    })();
    return { text: () => text, close: () => controller.abort() };
  }

  it("delivers a NOTIFY to a connected client, filtered by client", async () => {
    const address = await api.app.listen({ port: 0, host: "127.0.0.1" });
    const port = Number(new URL(address).port);
    const lumio = await stream((await login(api.app, tenant.emails.lumio)).cookie, port);
    const northbank = await stream((await login(api.app, tenant.emails.northbank)).cookie, port);
    await new Promise((resolve) => setTimeout(resolve, 300));

    const notify = (caseId: string, clientId: string) =>
      tenant.admin.query("SELECT pg_notify('lanyard_case_changed', $1)", [
        JSON.stringify({
          tenant_id: tenant.tenantId,
          case_id: caseId,
          client_id: clientId,
          state: "needs_review",
          version: 3,
          changed_at: new Date().toISOString(),
        }),
      ]);
    await notify(tenant.cases.lumio, "lumio");
    await notify(tenant.cases.northbank, "northbank");
    await new Promise((resolve) => setTimeout(resolve, 700));
    lumio.close();
    northbank.close();

    expect(lumio.text()).toContain(`"case_id":"${tenant.cases.lumio}"`);
    expect(lumio.text()).not.toContain(tenant.cases.northbank);
    expect(northbank.text()).toContain(`"case_id":"${tenant.cases.northbank}"`);
    expect(northbank.text()).not.toContain(tenant.cases.lumio);
  });
});
