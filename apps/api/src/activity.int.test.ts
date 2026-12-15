// SPEC-29 against the local stack (Postgres, Valkey, SeaweedFS): intake opens and refuses
// activity cards, `GET /v1/activity` shows each card only to whom it should, changes are
// announced on the stream, and the inbox sorts newest first or triage first.
import { randomUUID } from "node:crypto";

import { afterAll, beforeAll, describe, expect, it } from "vitest";

import type { StreamSignal } from "./stream/notifications.js";
import { sign } from "./intake/adapters/test-adapter.js";
import {
  createTenant,
  login,
  startApp,
  type Session,
  type TestApp,
  type TestTenant,
} from "./testing/fixtures.js";
import { buildEmail, fakePdf } from "./testing/mime.js";

let tenant: TestTenant;
let api: TestApp;
let lead: Session;
let coordinator: Session;
const signals: StreamSignal[] = [];

beforeAll(async () => {
  tenant = await createTenant();
  api = await startApp(tenant);
  api.hub.subscribe((signal) => signals.push(signal));
  lead = await login(api.app, tenant.emails.lead);
  coordinator = await login(api.app, tenant.emails.lumio);
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

function webhook(app: TestApp, raw: Buffer) {
  const body = JSON.stringify({ raw: raw.toString("base64") });
  const timestamp = Math.floor(Date.now() / 1000);
  return app.app.inject({
    method: "POST",
    url: "/v1/webhooks/email",
    headers: {
      "content-type": "application/json",
      "x-lanyard-timestamp": String(timestamp),
      "x-lanyard-signature": sign(app.config.email.hmacSecret!, timestamp, body),
    },
    payload: body,
  });
}

interface Card {
  id: string;
  kind: string;
  status: string;
  title: string;
  sender: string | null;
  subject: string | null;
  outcome: string | null;
  file_count: number | null;
  steps: Array<{
    seq: number;
    stage: string;
    status: string;
    label: string;
    detail: string | null;
  }>;
}

async function board(session: Session) {
  const response = await api.app.inject({
    method: "GET",
    url: "/v1/activity",
    headers: { cookie: session.cookie },
  });
  expect(response.statusCode).toBe(200);
  return response.json<{ in_progress: Card[]; done: Card[]; retention_hours: number }>();
}

const all = (list: { in_progress: Card[]; done: Card[] }) => [...list.in_progress, ...list.done];

async function storedCards(): Promise<Array<Record<string, unknown>>> {
  const { rows } = await tenant.admin.query(
    `SELECT a.*, coalesce(json_agg(s.* ORDER BY s.started_at) FILTER (WHERE s.id IS NOT NULL), '[]') AS steps
       FROM activity a LEFT JOIN activity_steps s ON s.activity_id = a.id
      WHERE a.tenant_id = $1 GROUP BY a.id`,
    [tenant.tenantId],
  );
  return rows as Array<Record<string, unknown>>;
}

describe("activity board: intake", () => {
  const subject = `Documents ${randomUUID().slice(0, 8)} N1234567 born 17/04/1991`;
  const messageId = `<${randomUUID()}@example.test>`;

  it("opens a card for an accepted email: received, then the scan running", async () => {
    const raw = buildEmail({
      messageId,
      subject,
      text: "My passport is N1234567 and I was born on 17/04/1991.",
      parts: [{ filename: "passport.pdf", contentType: "application/pdf", data: fakePdf() }],
    });
    expect((await webhook(api, raw)).statusCode).toBe(202);

    const card = all(await board(lead)).find((item) => item.subject?.startsWith("Documents"));
    expect(card).toMatchObject({ kind: "email", status: "running", file_count: 1 });
    expect(card?.sender).toBe("kasun.perera@example.test");
    expect(card?.steps.map((step) => [step.stage, step.status])).toEqual([
      ["received", "done"],
      ["scanned", "running"],
    ]);
    // SPEC-30: the received step also says whether SPF or DKIM verified the sender.
    expect(card?.steps[0]?.detail).toBe("1 file attached · Sender verified");
  });

  it("masks the subject and never stores the body, a passport number or a date of birth", async () => {
    const stored = JSON.stringify(await storedCards());
    expect(stored).toContain("[PASSPORT]");
    expect(stored).toContain("[DOB]");
    expect(stored).not.toContain("N1234567");
    expect(stored).not.toContain("17/04/1991");
    expect(stored).not.toContain("My passport is");
  });

  it("shows the same email sent again as not accepted, already received", async () => {
    const raw = buildEmail({
      messageId,
      subject,
      parts: [{ filename: "passport.pdf", contentType: "application/pdf", data: fakePdf() }],
    });
    await webhook(api, raw);
    const refused = (await board(lead)).done.find(
      (item) => item.status === "not_accepted" && item.outcome?.startsWith("Already received"),
    );
    expect(refused).toBeDefined();
    expect(refused?.steps).toHaveLength(1);
    expect(refused?.steps[0]).toMatchObject({ stage: "received", status: "warning" });
  });

  it("refuses a sender over the rate limit, with the reason", async () => {
    const limited = await startApp(tenant, { INTAKE_SENDER_RATE_LIMIT: "1" });
    try {
      const from = `Flood ${randomUUID().slice(0, 6)} <flood-${randomUUID().slice(0, 8)}@example.test>`;
      await webhook(limited, buildEmail({ from, subject: "first" }));
      await webhook(limited, buildEmail({ from, subject: "second" }));
    } finally {
      await limited.close();
    }
    const refused = (await board(lead)).done.find((item) => item.title === "second");
    expect(refused).toMatchObject({ status: "not_accepted" });
    expect(refused?.outcome).toMatch(/Too many emails from this sender/);
  });

  it("shows cards with no case to leads and admins only", async () => {
    const coordinatorCards = all(await board(coordinator));
    expect(coordinatorCards.some((item) => item.status === "not_accepted")).toBe(false);
    const leadCards = all(await board(lead));
    expect(leadCards.some((item) => item.status === "not_accepted")).toBe(true);
  });

  it("announces each change on the stream, with IDs only", async () => {
    const changes = signals.filter((signal) => signal.kind === "activity_changed");
    expect(changes.length).toBeGreaterThan(0);
    for (const change of changes) {
      if (change.kind !== "activity_changed") continue;
      expect(change.event.tenant_id).toBe(tenant.tenantId);
      expect(Object.keys(change.event).sort()).toEqual(
        ["activity_id", "changed_at", "client_id", "has_case", "tenant_id"].sort(),
      );
    }
  });

  it("returns one card by ID, and 404 for one the user may not see", async () => {
    const refused = (await board(lead)).done.find((item) => item.status === "not_accepted");
    const asLead = await api.app.inject({
      method: "GET",
      url: `/v1/activity/${refused!.id}`,
      headers: { cookie: lead.cookie },
    });
    expect(asLead.statusCode).toBe(200);
    const asCoordinator = await api.app.inject({
      method: "GET",
      url: `/v1/activity/${refused!.id}`,
      headers: { cookie: coordinator.cookie },
    });
    expect(asCoordinator.statusCode).toBe(404);
  });

  it("shows a coordinator the cards of their own clients", async () => {
    await tenant.admin.query(
      `INSERT INTO activity (tenant_id, kind, title, case_id, client_id)
       VALUES ($1, 'timer', 'Lumio reminder', $2, 'lumio'), ($1, 'timer', 'Northbank reminder', $3, 'northbank')`,
      [tenant.tenantId, tenant.cases.lumio, tenant.cases.northbank],
    );
    const titles = all(await board(coordinator)).map((item) => item.title);
    expect(titles).toContain("Lumio reminder");
    expect(titles).not.toContain("Northbank reminder");
  });

  it("needs a session", async () => {
    const response = await api.app.inject({ method: "GET", url: "/v1/activity" });
    expect(response.statusCode).toBe(401);
  });
});

describe("inbox order (ADR-0046)", () => {
  async function inbox(query = "") {
    const response = await api.app.inject({
      method: "GET",
      url: `/v1/cases${query}`,
      headers: { cookie: lead.cookie },
    });
    expect(response.statusCode).toBe(200);
    return response.json<{ items: Array<{ case_id: string }>; next_cursor: string | null }>();
  }

  it("puts triage cases first in the default urgency order", async () => {
    const { items } = await inbox();
    expect(items[0]?.case_id).toBe(tenant.cases.triage);
  });

  it("lists the newest case first and pages without gaps or repeats", async () => {
    await tenant.admin.query(
      `UPDATE cases SET created_at = now() - make_interval(days => $2) WHERE id = $1`,
      [tenant.cases.lumio, 3],
    );
    await tenant.admin.query(
      `UPDATE cases SET created_at = now() - make_interval(days => $2) WHERE id = $1`,
      [tenant.cases.northbank, 2],
    );
    await tenant.admin.query(
      `UPDATE cases SET created_at = now() - make_interval(days => $2) WHERE id = $1`,
      [tenant.cases.triage, 1],
    );
    const full = await inbox("?sort=newest");
    expect(full.items.map((item) => item.case_id)).toEqual([
      tenant.cases.triage,
      tenant.cases.northbank,
      tenant.cases.lumio,
    ]);
    const seen: string[] = [];
    let cursor: string | null = null;
    do {
      const page = await inbox(
        `?sort=newest&limit=1${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`,
      );
      seen.push(...page.items.map((item) => item.case_id));
      cursor = page.next_cursor;
    } while (cursor);
    expect(seen).toEqual(full.items.map((item) => item.case_id));
  });

  it("refuses a cursor from the other order", async () => {
    const first = await inbox("?limit=1");
    const response = await api.app.inject({
      method: "GET",
      url: `/v1/cases?sort=newest&cursor=${encodeURIComponent(first.next_cursor!)}`,
      headers: { cookie: lead.cookie },
    });
    expect(response.statusCode).toBe(400);
  });
});
