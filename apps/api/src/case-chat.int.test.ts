// SPEC-35 against a real Postgres: the case copilot's routes, confirm-card rules and rescans.
//
// The workflow is not running here: a card is inserted as the workflow would propose it, and a
// confirmed card is checked by what the API wrote (the card, the decision in the outbox, the
// audit entry), exactly as for the page's own buttons.
import { CaseChatConversationSchema } from "@lanyard/ts-common/contracts";
import { randomUUID } from "node:crypto";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { uuid5 } from "./case-chat/routes.js";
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
let dilini: Session;
let tom: Session;

beforeAll(async () => {
  tenant = await createTenant();
  api = await startApp(tenant);
  dilini = await login(api.app, tenant.emails.lumio);
  tom = await login(api.app, tenant.emails.northbank);
});

afterAll(async () => {
  await api?.close();
  await tenant?.cleanup();
});

const post = (url: string, session: Session, payload?: unknown) =>
  api.app.inject({
    method: "POST",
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

/** A conversation with one answered turn, as the workflow would have left it. */
async function conversation(caseId: string, userId: string) {
  const chatId = randomUUID();
  const turnId = randomUUID();
  await sql(
    `INSERT INTO knowledge_chats (id, tenant_id, user_id, kind, case_id, as_of, document_ids)
     VALUES ($1, $2, $3, 'case', $4, current_date, '{}')`,
    [chatId, tenant.tenantId, userId, caseId],
  );
  await sql(
    `INSERT INTO knowledge_chat_turns (id, tenant_id, conversation_id, user_id, question, status, answer)
     VALUES ($1, $2, $3, $4, 'Check it again', 'answered', 'Here is a card.')`,
    [turnId, tenant.tenantId, chatId, userId],
  );
  return { chatId, turnId };
}

/** A proposed card, as `propose_*` would have stored it. */
async function card(
  caseId: string,
  userId: string,
  action: Record<string, unknown>,
  options: { version?: number; expired?: boolean } = {},
) {
  const { chatId, turnId } = await conversation(caseId, userId);
  const actionId = randomUUID();
  await sql(
    `INSERT INTO knowledge_chat_actions (id, tenant_id, conversation_id, turn_id, user_id, case_id,
       kind, action, summary, effects, case_version, expires_at)
     VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'A card', '["It does something."]', $9,
             now() + ($10 || ' seconds')::interval)`,
    [
      actionId,
      tenant.tenantId,
      chatId,
      turnId,
      userId,
      caseId,
      action.kind,
      JSON.stringify(action),
      options.version ?? 2,
      options.expired ? "-60" : "900",
    ],
  );
  const base = `/v1/cases/${caseId}/chat/${chatId}/actions/${actionId}`;
  return { chatId, turnId, actionId, base };
}

const cardStatus = async (actionId: string) =>
  (
    await sql<{ status: string; outcome: string | null; review_id: string | null }>(
      "SELECT status, outcome, review_id FROM knowledge_chat_actions WHERE id = $1",
      [actionId],
    )
  )[0]!;

describe("asking the case", () => {
  it("stores the question and queues it for the copilot, for the asker only", async () => {
    const asked = await post(`/v1/cases/${tenant.cases.lumio}/chat`, dilini, {
      message: "Why is this case in review?",
    });
    expect(asked.statusCode).toBe(202);
    const { conversation_id: chatId, turn_id: turnId } = asked.json() as {
      conversation_id: string;
      turn_id: string;
    };
    const queued = await sql<{ envelope: { payload: Record<string, unknown> } }>(
      "SELECT envelope FROM outbox WHERE event_type = 'case.chat.requested' AND idempotency_key = $1",
      [`case.chat:${turnId}`],
    );
    expect(queued[0]?.envelope.payload).toMatchObject({ turn_id: turnId, kind: "answer" });

    const read = await get(`/v1/cases/${tenant.cases.lumio}/chat/${chatId}`, dilini);
    expect(read.statusCode).toBe(200);
    const parsed = CaseChatConversationSchema.parse(read.json());
    expect(parsed.turns[0]?.status).toBe("queued");

    // A second question while the first is unanswered waits.
    const again = await post(`/v1/cases/${tenant.cases.lumio}/chat`, dilini, {
      conversation_id: chatId,
      message: "And then?",
    });
    expect(again.statusCode).toBe(409);
  });

  it("is a 404 on every route for someone who cannot see the case's client", async () => {
    const { base, chatId } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "rescan_case",
      mode: "recheck",
      reason: "again",
    });
    const lumio = `/v1/cases/${tenant.cases.lumio}`;
    expect((await post(`${lumio}/chat`, tom, { message: "Hello there" })).statusCode).toBe(404);
    expect((await get(`${lumio}/chat`, tom)).statusCode).toBe(404);
    expect((await get(`${lumio}/chat/${chatId}`, tom)).statusCode).toBe(404);
    expect((await post(`${base}/confirm`, tom, {})).statusCode).toBe(404);
    expect((await post(`${base}/cancel`, tom)).statusCode).toBe(404);
    expect((await post(`${lumio}/rescan`, tom, { mode: "recheck", reason: "x" })).statusCode).toBe(
      404,
    );
  });
});

describe("confirming a card", () => {
  it("runs it through the page's own handler once, with the asker's identity", async () => {
    const { base, actionId } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "rescan_case",
      mode: "recheck",
      reason: "The rules changed.",
    });
    const confirmed = await post(`${base}/confirm`, dilini, {});
    expect(confirmed.statusCode).toBe(200);
    const after = await cardStatus(actionId);
    expect(after.status).toBe("confirmed");
    expect(after.review_id).toBe(uuid5(`case-chat-action:${actionId}`));

    const decision = await sql<{
      envelope: { payload: { decision: unknown; reviewer_id: string } };
    }>(
      "SELECT envelope FROM outbox WHERE event_type = 'case.review_decided' AND idempotency_key = $1",
      [`${tenant.cases.lumio}:review:${after.review_id}`],
    );
    expect(decision[0]?.envelope.payload.decision).toEqual({
      kind: "rescan_case",
      mode: "recheck",
      reason: "The rules changed.",
    });
    expect(decision[0]?.envelope.payload.reviewer_id).toBe(tenant.users.lumio);
    const audit = await sql<{ details: Record<string, unknown> }>(
      "SELECT details FROM audit_log WHERE action = 'review.rescan_case' AND details->>'action_id' = $1",
      [actionId],
    );
    expect(audit[0]?.details).toMatchObject({ via: "copilot" });

    // A double click acts once.
    expect((await post(`${base}/confirm`, dilini, {})).statusCode).toBe(409);
  });

  it("refuses a card proposed on an older case version, and marks it stale", async () => {
    const { base, actionId } = await card(
      tenant.cases.lumio,
      tenant.users.lumio,
      { kind: "rescan_case", mode: "reread", reason: "again" },
      { version: 1 },
    );
    const refused = await post(`${base}/confirm`, dilini, {});
    expect(refused.statusCode).toBe(409);
    expect((await cardStatus(actionId)).status).toBe("stale");
  });

  it("refuses a card past its time", async () => {
    const { base, actionId } = await card(
      tenant.cases.lumio,
      tenant.users.lumio,
      { kind: "rescan_case", mode: "recheck", reason: "again" },
      { expired: true },
    );
    expect((await post(`${base}/confirm`, dilini, {})).statusCode).toBe(409);
    expect((await cardStatus(actionId)).status).toBe("stale");
  });

  it("checks the role at confirm time and keeps the refusal on the card", async () => {
    const { base, actionId } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "reopen",
      reason: "The client asked.",
    });
    expect((await post(`${base}/confirm`, dilini, {})).statusCode).toBe(403);
    expect(await cardStatus(actionId)).toMatchObject({ status: "failed" });
  });

  it("lets the person change only their own words on a card", async () => {
    const { base } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "rescan_case",
      mode: "recheck",
      reason: "again",
    });
    const sneaky = await post(`${base}/confirm`, dilini, {
      action: { kind: "rescan_case", mode: "reread", reason: "again" },
    });
    expect(sneaky.statusCode).toBe(422);
  });

  it("never submits a review from a decision card: it fills the form", async () => {
    const decision = {
      kind: "decide_reason",
      reason_code: "STUB_REVIEW",
      reason_index: 0,
      decision: "approve",
      reject_reason_code: null,
      note: null,
    };
    const { base, actionId } = await card(tenant.cases.lumio, tenant.users.lumio, decision);
    expect((await post(`${base}/confirm`, dilini, {})).statusCode).toBe(422);
    const before = await sql("SELECT 1 FROM outbox WHERE event_type = 'case.review_decided'");
    expect((await post(`${base}/apply`, dilini)).statusCode).toBe(200);
    expect((await cardStatus(actionId)).status).toBe("applied");
    const after = await sql("SELECT 1 FROM outbox WHERE event_type = 'case.review_decided'");
    expect(after.length).toBe(before.length);

    // The review records the suggestion it saw; a mismatched one is refused.
    const mismatch = await post(`/v1/cases/${tenant.cases.lumio}/review`, dilini, {
      kind: "decide_reasons",
      decisions: [
        {
          reason_code: "STUB_REVIEW",
          decision: "approve",
          copilot: { action_id: actionId, suggestion: "reject", followed: false },
        },
      ],
    });
    expect(mismatch.statusCode).toBe(422);
  });

  it("records a cancelled card as an evaluation candidate", async () => {
    const { base, actionId } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "withdraw",
      note: null,
    });
    expect((await post(`${base}/cancel`, dilini)).statusCode).toBe(200);
    expect((await cardStatus(actionId)).status).toBe("cancelled");
    const candidates = await sql(
      "SELECT 1 FROM dataset_candidates WHERE case_id = $1 AND kind = 'copilot_action_cancelled'",
      [tenant.cases.lumio],
    );
    expect(candidates.length).toBeGreaterThanOrEqual(1);
  });

  it("acts only on a message of this case", async () => {
    const { base } = await card(tenant.cases.lumio, tenant.users.lumio, {
      kind: "decide_message",
      approval_id: randomUUID(),
      decision: { decision: "approve", edited_email: null, reject_reason_code: null, note: null },
    });
    expect((await post(`${base}/confirm`, dilini, {})).statusCode).toBe(404);
  });
});

describe("rescans from the page", () => {
  it("checks a case in review again", async () => {
    const sent = await post(`/v1/cases/${tenant.cases.lumio}/rescan`, dilini, {
      mode: "recheck",
      reason: "Check it with the new rules.",
    });
    expect(sent.statusCode).toBe(202);
  });

  it("refuses a triage case and a document not on the case", async () => {
    const lead = await login(api.app, tenant.emails.lead);
    const triage = await post(`/v1/cases/${tenant.cases.triage}/rescan`, lead, {
      mode: "recheck",
      reason: "again",
    });
    expect(triage.statusCode).toBe(409);
    const missing = await post(
      `/v1/cases/${tenant.cases.lumio}/documents/${randomUUID()}/rescan`,
      dilini,
      { reason: "again" },
    );
    expect(missing.statusCode).toBe(422);
  });
});
