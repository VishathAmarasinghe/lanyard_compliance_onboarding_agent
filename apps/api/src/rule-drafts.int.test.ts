// SPEC-36 against a real Postgres: rule draft routes, the save that records its draft, and the
// stricter-only check on every client save.
//
// The workflow is not running here: a draft is finished as the workflow would leave it, and the
// API is checked by what it wrote (the draft, the rule set version, the outbox and the audit).
import { RuleDraftListSchema, RuleDraftViewSchema } from "@lanyard/ts-common/contracts";
import { randomUUID } from "node:crypto";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import {
  createTenant,
  login,
  startApp,
  type Session,
  type TestApp,
  type TestTenant,
} from "./testing/fixtures.js";

let tenant: TestTenant;
let api: TestApp;
let lead: Session;
let coordinator: Session;
let policy: string;

const send = (method: "POST" | "PUT", url: string, session: Session, payload?: unknown) =>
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
  } finally {
    client.release();
  }
}

const POLICE = {
  requirement_id: "lumio.police_clearance",
  title: "Police clearance issued within 3 months",
  document_type: "police_clearance",
  contract_types: [],
  conditions: { max_age_days: 90, accepted_types: [], pending_allowed_until_day: null },
  required_checks: ["check_dates"],
  coordinator_verification: false,
};

/** Finish a draft as the workflow would: ready, with one cited requirement. */
async function finish(draftId: string) {
  const draft = {
    client_id: "lumio",
    country: "LK",
    base_version: null,
    requirements: [
      {
        requirement: POLICE,
        citations: [
          {
            chunk_id: "chunk:1",
            document_id: policy,
            document_title: "Lumio onboarding policy",
            document_version: "2.0",
            section_path: ["2. Requirements"],
            clause: "2.1",
            page: 1,
            chunk_index: 1,
            quotes: ["issued within 3 months"],
            text: "A police clearance issued within 3 months of the start date.",
          },
        ],
        conversions: [{ field: "max_age_days", phrase: "3 months", days: 90 }],
        tightens: null,
        rationale: null,
      },
    ],
    policy_points: [],
    conflicts: [],
    summary: "Lumio adds a recent police clearance.",
  };
  const diff = [
    {
      requirement_id: POLICE.requirement_id,
      title: POLICE.title,
      change: "added",
      layer: null,
      fields: [],
      note: null,
    },
  ];
  const backtest = { boundary: [], boundary_passed: true, failing_requirements: [], replay: null };
  await sql(
    `UPDATE rule_drafts SET status = 'ready', draft = $2, diff = $3, backtest = $4,
       finished_at = now() WHERE id = $1`,
    [draftId, JSON.stringify(draft), JSON.stringify(diff), JSON.stringify(backtest)],
  );
}

async function start(): Promise<string> {
  const res = await send("POST", "/v1/admin/clients/lumio/rule-drafts", lead, {});
  expect(res.statusCode, res.body).toBe(202);
  return (res.json() as { draft_id: string }).draft_id;
}

beforeAll(async () => {
  tenant = await createTenant();
  api = await startApp(tenant);
  lead = await login(api.app, tenant.emails.lead);
  coordinator = await login(api.app, tenant.emails.lumio);
  await sql(
    `INSERT INTO rule_sets (tenant_id, scope, layer, version, effective_date, content_sha256)
     VALUES ($1, 'shared', 'agency', 1, '2026-01-01', 'sha') `,
    [tenant.tenantId],
  );
  await sql(
    `INSERT INTO requirements (tenant_id, rule_set_id, requirement_id, title, document_type)
     SELECT $1, id, 'agency.bank_details', 'Bank details', 'bank_details' FROM rule_sets
      WHERE tenant_id = $1 AND layer = 'agency'`,
    [tenant.tenantId],
  );
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

describe("starting a draft", () => {
  it("is refused to a coordinator, who cannot edit rules", async () => {
    const res = await send("POST", "/v1/admin/clients/lumio/rule-drafts", coordinator, {});
    expect(res.statusCode).toBe(403);
  });

  it("needs an active policy of the client", async () => {
    const res = await send("POST", "/v1/admin/clients/lumio/rule-drafts", lead, {});
    expect(res.statusCode).toBe(422);
    policy = randomUUID();
    await sql(
      `INSERT INTO knowledge_documents (id, tenant_id, scope, title, version, effective_date,
         status, active, collection)
       VALUES ($1, $2, 'lumio', 'Lumio onboarding policy', '2.0', '2026-01-01', 'ready', true,
               'policy_lumio_v1'),
              ($3, $2, 'northbank', 'Northbank policy', '1.0', '2026-01-01', 'ready', true,
               'policy_northbank_v1')`,
      [policy, tenant.tenantId, randomUUID()],
    );
    const foreign = (
      await sql<{ id: string }>(
        "SELECT id FROM knowledge_documents WHERE tenant_id = $1 AND scope = 'northbank'",
        [tenant.tenantId],
      )
    )[0]!.id;
    const refused = await send("POST", "/v1/admin/clients/lumio/rule-drafts", lead, {
      document_ids: [foreign],
    });
    expect(refused.statusCode).toBe(422);
  });

  it("queues the draft, audits it, and refuses a second one while it runs", async () => {
    const draftId = await start();
    const [row] = await sql<{ status: string; document_ids: string[]; documents: unknown }>(
      "SELECT status, document_ids, documents FROM rule_drafts WHERE id = $1",
      [draftId],
    );
    expect(row!.status).toBe("drafting");
    expect(row!.document_ids).toEqual([policy]);
    const outbox = await sql<{ envelope: { payload: unknown } }>(
      "SELECT envelope FROM outbox WHERE tenant_id = $1 AND idempotency_key = $2",
      [tenant.tenantId, `rules.draft:${draftId}`],
    );
    expect(outbox[0]!.envelope.payload).toEqual({ draft_id: draftId, kind: "draft" });
    const audited = await sql("SELECT 1 FROM audit_log WHERE action = 'rules.draft_requested'");
    expect(audited.length).toBeGreaterThan(0);
    const again = await send("POST", "/v1/admin/clients/lumio/rule-drafts", lead, {});
    expect(again.statusCode).toBe(409);
    const list = RuleDraftListSchema.parse(
      (await get("/v1/admin/clients/lumio/rule-drafts", lead)).json(),
    );
    expect(list.items[0]!.requested_by_name).toBe("Anjali Test");
    await sql("UPDATE rule_drafts SET status = 'failed', finished_at = now() WHERE id = $1", [
      draftId,
    ]);
  });
});

describe("saving a draft through the rules form", () => {
  it("creates a version that records its draft, marks the draft saved and leaves cases alone", async () => {
    const draftId = await start();
    await finish(draftId);
    const view = RuleDraftViewSchema.parse(
      (await get(`/v1/admin/rule-drafts/${draftId}`, lead)).json(),
    );
    expect(view.summary.status).toBe("ready");
    expect(view.draft?.requirements?.[0]?.citations[0]?.clause).toBe("2.1");
    const [before] = await sql<{ rule_set_version: number | null; version: number }>(
      "SELECT rule_set_version, version FROM cases WHERE id = $1",
      [tenant.cases.lumio],
    );
    const saved = await send("PUT", "/v1/admin/clients/lumio/rules", lead, {
      effective_date: "2026-12-10",
      requirements: [POLICE],
      source_draft_id: draftId,
    });
    expect(saved.statusCode, saved.body).toBe(200);
    const body = saved.json() as {
      provenance: { version: number; draft_id: string; saved_by_name: string }[];
    };
    expect(body.provenance[0]).toMatchObject({ draft_id: draftId, saved_by_name: "Anjali Test" });
    const [set] = await sql<{ version: number; source_draft_id: string }>(
      "SELECT version, source_draft_id FROM rule_sets WHERE tenant_id = $1 AND scope = 'lumio'",
      [tenant.tenantId],
    );
    expect(set!.source_draft_id).toBe(draftId);
    const [draft] = await sql<{ status: string; saved_version: number }>(
      "SELECT status, saved_version FROM rule_drafts WHERE id = $1",
      [draftId],
    );
    expect(draft).toEqual({ status: "saved", saved_version: set!.version });
    const score = await sql<{ envelope: { payload: unknown } }>(
      "SELECT envelope FROM outbox WHERE tenant_id = $1 AND idempotency_key = $2",
      [tenant.tenantId, `rules.draft.score:${draftId}`],
    );
    expect(score[0]!.envelope.payload).toEqual({ draft_id: draftId, kind: "score" });
    const [after] = await sql("SELECT rule_set_version, version FROM cases WHERE id = $1", [
      tenant.cases.lumio,
    ]);
    expect(after).toEqual(before);
    const twice = await send("PUT", "/v1/admin/clients/lumio/rules", lead, {
      effective_date: "2026-12-11",
      requirements: [POLICE],
      source_draft_id: draftId,
    });
    expect(twice.statusCode).toBe(409);
    const discard = await send("POST", `/v1/admin/rule-drafts/${draftId}/discard`, lead);
    expect(discard.statusCode).toBe(409);
  });

  it("refuses a draft of another client or one that is not ready", async () => {
    const draftId = await start();
    const notReady = await send("PUT", "/v1/admin/clients/lumio/rules", lead, {
      effective_date: "2026-12-12",
      requirements: [POLICE],
      source_draft_id: draftId,
    });
    expect(notReady.statusCode).toBe(409);
    const wrongClient = await send("PUT", "/v1/admin/clients/northbank/rules", lead, {
      effective_date: "2026-12-12",
      requirements: [{ ...POLICE, requirement_id: "northbank.police_clearance" }],
      source_draft_id: draftId,
    });
    expect(wrongClient.statusCode).toBe(422);
    const discarded = await send("POST", `/v1/admin/rule-drafts/${draftId}/discard`, lead);
    expect(discarded.statusCode).toBe(200);
    expect(RuleDraftViewSchema.parse(discarded.json()).summary.status).toBe("discarded");
  });

  it("refuses a hand-typed client rule that loosens an inherited one, naming the field", async () => {
    const res = await send("PUT", "/v1/admin/clients/lumio/rules", lead, {
      effective_date: "2026-12-12",
      requirements: [
        {
          requirement_id: "agency.bank_details",
          title: "Bank details",
          document_type: "bank_details",
          conditions: { pending_allowed_until_day: 30 },
        },
      ],
    });
    expect(res.statusCode).toBe(422);
    const errors = (res.json() as { errors: { path: string; message: string }[] }).errors;
    expect(errors).toEqual([
      {
        path: "body.requirements.0.conditions.pending_allowed_until_day",
        message: "the agency layer needs the item before the start",
      },
    ]);
  });
});
