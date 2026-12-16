// Ask the case: the reviewer copilot (SPEC-35, ADR-0054).
//
//   GET  /cases/{id}/chat                                   the user's conversations on the case
//   POST /cases/{id}/chat                                   ask: 202 {conversation_id, turn_id}
//   GET  /cases/{id}/chat/{chat}                            one conversation, with steps and cards
//   POST /cases/{id}/chat/turns/{turn}/feedback             Helpful or Not helpful
//   POST /cases/{id}/chat/{chat}/actions/{action}/confirm   run a card through the page's handler
//   POST /cases/{id}/chat/{chat}/actions/{action}/apply     a decision card filled the review form
//   POST /cases/{id}/chat/{chat}/actions/{action}/cancel    the person said no
//
// The API stores the question and publishes `case.chat.requested`; the workflow's knowledge role
// answers it, writing steps, cards and the answer with `pg_notify` on `lanyard_case_chat`, which
// `/stream` turns into `case_chat.changed` frames for the asker only. Row-level security shows a
// user their own conversations and cards only; every route first reads the case through
// `api_case_detail`, so a case the user may not see is a 404 here too.
//
// A card changes nothing until Confirm. Confirm checks the card is the asker's, still proposed,
// not expired, and proposed on the case version that is current now, then runs the action through
// the same handler as the page's button (`review/actions.ts`), with the asker's role, inside one
// transaction that also marks the card. A decision card is never confirmed here: it fills one
// reason on the review form (`apply`) and the person submits the form (ASI09).
import { createHash, randomUUID } from "node:crypto";

import {
  CaseActionConfirmSchema,
  CaseActionSchema,
  CaseChatAcceptedSchema,
  CaseChatConversationSchema,
  CaseChatFeedbackSchema,
  CaseChatListSchema,
  CaseChatRequestSchema,
  ProblemSchema,
  type CaseAction,
  type CaseActionConfirm,
} from "@lanyard/ts-common/contracts";
import { sql, type Selectable } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { iso, scope } from "../admin/common.js";
import { audit } from "../audit/log.js";
import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { AuthContext } from "../auth/service.js";
import type { Database, Tx } from "../db/database.js";
import type { KnowledgeChatActions } from "../db/schema.generated.js";
import { HttpProblem } from "../http/problem.js";
import { maskValue } from "../logging/mask.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import {
  correctField,
  decideApproval,
  decideCase,
  recordRtwCheck,
  reopenCase,
  rescanCase,
  rescanDocument,
  runClientAction,
  type ActionOptions,
} from "../review/actions.js";
import type { Submitted } from "../review/decisions.js";
import { CASE_ID, visibleCase } from "../review/decisions.js";

export const CASE_CHAT_QUEUE = "case.chat.requested";
const MAX_CONVERSATIONS = 10;

const CaseParams = z.strictObject({ id: z.string().regex(CASE_ID) });
const ChatParams = z.strictObject({ id: z.string().regex(CASE_ID), chatId: z.uuid() });
const TurnParams = z.strictObject({ id: z.string().regex(CASE_ID), turnId: z.uuid() });
const ActionParams = z.strictObject({
  id: z.string().regex(CASE_ID),
  chatId: z.uuid(),
  actionId: z.uuid(),
});

type CardRow = Selectable<KnowledgeChatActions>;

const NAMESPACE = "5c2e8f1a-7b3d-4e9a-8c6f-1d2e3f4a5b6c";

/** A name-based (v5) UUID, so a card's decision always has the same review ID: a second
 * Confirm of the same card can never become a second decision. */
export function uuid5(name: string, namespace = NAMESPACE): string {
  const ns = Buffer.from(namespace.replace(/-/g, ""), "hex");
  const hash = createHash("sha1").update(ns).update(name, "utf8").digest();
  const bytes = Buffer.from(hash.subarray(0, 16));
  bytes[6] = (bytes[6]! & 0x0f) | 0x50;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = bytes.toString("hex");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

// ---------------------------------------------------------------------------------- reading

async function conversation(trx: Tx, caseId: string, chatId: string) {
  const chat = await trx
    .selectFrom("knowledge_chats")
    .selectAll()
    .where("id", "=", chatId)
    .where("kind", "=", "case")
    .where("case_id", "=", caseId)
    .executeTakeFirst();
  if (!chat) throw new HttpProblem(404, "No such conversation.");
  const turns = await trx
    .selectFrom("knowledge_chat_turns")
    .selectAll()
    .where("conversation_id", "=", chatId)
    .orderBy("created_at")
    .execute();
  const ids = turns.map((t) => t.id);
  const [steps, cards] = ids.length
    ? await Promise.all([
        trx
          .selectFrom("knowledge_chat_steps")
          .selectAll()
          .where("turn_id", "in", ids)
          .orderBy("seq")
          .execute(),
        trx
          .selectFrom("knowledge_chat_actions")
          .selectAll()
          .where("turn_id", "in", ids)
          .orderBy("created_at")
          .execute(),
      ])
    : [[], []];
  const now = Date.now();
  return CaseChatConversationSchema.parse({
    conversation_id: chat.id,
    case_id: caseId,
    turns: turns.map((t) => ({
      turn_id: t.id,
      question: t.question,
      status: t.status,
      // A failed turn's plain reason is shown where the answer would be.
      answer: t.status === "failed" ? (t.error ?? t.answer) : t.answer,
      citations: Array.isArray(t.citations) ? t.citations : [],
      steps: steps
        .filter((s) => s.turn_id === t.id)
        .map((s) => ({
          seq: s.seq,
          kind: s.kind,
          label: s.label,
          detail: s.detail,
          created_at: iso(s.created_at),
        })),
      actions: cards
        .filter((c) => c.turn_id === t.id)
        .map((c) => ({
          action_id: c.id,
          turn_id: c.turn_id,
          action: c.action,
          summary: c.summary,
          effects: Array.isArray(c.effects) ? c.effects : [],
          citations: Array.isArray(c.citations) ? c.citations : [],
          // A proposed card past its time is shown as stale; Confirm refuses it anyway.
          status:
            c.status === "proposed" && new Date(c.expires_at).getTime() < now ? "stale" : c.status,
          case_version: c.case_version,
          expires_at: iso(c.expires_at),
          created_at: iso(c.created_at),
          decided_at: iso(c.decided_at),
          review_id: c.review_id,
          outcome: c.outcome,
        })),
      model_calls: t.model_calls,
      cost_usd: t.cost_usd === null ? null : Number(t.cost_usd),
      feedback: t.feedback,
      feedback_note: t.feedback_note,
      created_at: iso(t.created_at),
      finished_at: iso(t.finished_at),
    })),
  });
}

// ------------------------------------------------------------------------------- the cards

/** The fields a person may change on a card before confirming: their own words and values.
 * Everything else (which document, which reason, which message, the mode) stays as proposed. */
function editable(action: CaseAction): CaseAction {
  switch (action.kind) {
    case "correct_field":
      return {
        ...action,
        correction: { ...action.correction, new_value: "", reason: "-" },
      };
    case "ask_for_more":
      return { ...action, note: null, requirement_ids: [] };
    case "withdraw":
    case "reject":
      return { ...action, note: null };
    case "decide_message":
      return {
        ...action,
        decision: { ...action.decision, edited_email: null, note: null },
      };
    case "reopen":
    case "rescan_case":
    case "rescan_document":
      return { ...action, reason: "-" };
    default:
      return action;
  }
}

const stable = (value: unknown): string =>
  JSON.stringify(value, (_key, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v as Record<string, unknown>).sort())
      : v,
  );

/** The card as the person confirmed it: the proposal with only their own fields changed. */
export function mergeEdits(
  proposed: CaseAction,
  edited: CaseAction | null | undefined,
): CaseAction {
  if (!edited) return proposed;
  if (edited.kind !== proposed.kind || stable(editable(edited)) !== stable(editable(proposed))) {
    throw new HttpProblem(422, "Only your own words and values on a card can be changed.");
  }
  if (edited.kind === "ask_for_more" && proposed.kind === "ask_for_more") {
    const allowed = new Set(proposed.requirement_ids);
    if (!edited.requirement_ids.length || edited.requirement_ids.some((r) => !allowed.has(r))) {
      throw new HttpProblem(422, "Ask only for items the card proposed.");
    }
  }
  return edited;
}

/** Run a confirmed card through the page's own handler. */
async function runCard(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  action: CaseAction,
  body: CaseActionConfirm,
  options: ActionOptions,
): Promise<Submitted> {
  if (action.kind !== "rtw_check" && body.rtw_check) {
    throw new HttpProblem(422, "Right-to-work details belong on a right-to-work card only.");
  }
  switch (action.kind) {
    case "rescan_case":
      return rescanCase(trx, auth, caseId, { mode: action.mode, reason: action.reason }, options);
    case "rescan_document":
      return rescanDocument(trx, auth, caseId, action.document_id, action.reason, options);
    case "correct_field":
      return correctField(trx, auth, caseId, action.correction, options);
    case "set_document_type":
    case "ask_for_more":
    case "withdraw":
    case "reject":
    case "assign_placement":
      return decideCase(trx, auth, caseId, action, options);
    case "decide_message":
      return decideApproval(trx, auth, action.approval_id, action.decision, {
        ...options,
        caseId,
      });
    case "rtw_check":
      if (!body.rtw_check) {
        throw new HttpProblem(422, "Type the check's method, reference and result to record it.");
      }
      return recordRtwCheck(trx, auth, caseId, body.rtw_check, options);
    case "reopen":
      return reopenCase(trx, auth, caseId, action.reason, options);
    case "run_client_action":
      return runClientAction(trx, auth, caseId, action.action_id, options);
    case "decide_reason":
      throw new HttpProblem(
        422,
        "A decision card fills its reason on the review form; submit the form to decide.",
      );
  }
}

const OUTCOME: Record<string, string> = {
  rescan_case: "Sent: the case is checked again.",
  rescan_document: "Sent: the document is read again.",
  set_document_type: "Sent: the document is named and read again.",
  correct_field: "Sent: the value is corrected and its checks run again.",
  ask_for_more: "Sent: a request to the candidate is drafted for approval.",
  withdraw: "Sent: the case closes as withdrawn.",
  reject: "Sent: the case closes as rejected.",
  assign_placement: "Sent: the placement is assigned.",
  decide_message: "Sent: your decision on the message.",
  rtw_check: "Sent: your right-to-work check is recorded.",
  reopen: "Sent: the case is reopened.",
  run_client_action: "Sent: the client action is queued (or waiting for approval).",
};

async function lockedCard(
  trx: Tx,
  params: z.infer<typeof ActionParams>,
): Promise<{ card: CardRow; action: CaseAction }> {
  const card = await trx
    .selectFrom("knowledge_chat_actions")
    .selectAll()
    .where("id", "=", params.actionId)
    .where("conversation_id", "=", params.chatId)
    .where("case_id", "=", params.id)
    .forUpdate()
    .executeTakeFirst();
  if (!card) throw new HttpProblem(404, "No such card.");
  const parsed = CaseActionSchema.safeParse(card.action);
  if (!parsed.success) throw new HttpProblem(409, "This card can no longer be used.");
  return { card, action: parsed.data };
}

async function markCard(
  trx: Tx,
  card: CardRow,
  auth: AuthContext,
  status: "confirmed" | "applied" | "cancelled" | "stale" | "failed",
  extra: { reviewId?: string | null; outcome?: string | null } = {},
): Promise<void> {
  await trx
    .updateTable("knowledge_chat_actions")
    .set({
      status,
      decided_at: sql`now()`,
      decided_by: auth.userId,
      review_id: extra.reviewId ?? null,
      outcome: extra.outcome ?? null,
    })
    .where("id", "=", card.id)
    .execute();
}

/** Tell the workflow what happened to a card, for the turn's Langfuse trace. */
async function scoreCard(trx: Tx, auth: AuthContext, card: CardRow, status: string) {
  await writeOutbox(
    trx,
    buildEnvelope(
      CASE_CHAT_QUEUE,
      {
        conversation_id: card.conversation_id,
        turn_id: card.turn_id,
        kind: "action",
        action_id: card.id,
      },
      {
        tenantId: auth.tenantId,
        caseId: card.case_id,
        idempotencyKey: `case.chat.action:${card.id}:${status}`,
      },
    ),
  );
}

function requireProposed(card: CardRow): void {
  if (card.status !== "proposed") {
    throw new HttpProblem(409, `This card was already ${card.status}.`);
  }
}

// ---------------------------------------------------------------------------------- routes

export const caseChatRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/cases/:id/chat",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "Your copilot conversations on this case, newest first",
        params: CaseParams,
        response: { 200: CaseChatListSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        await visibleCase(trx, request.params.id);
        const chats = await trx
          .selectFrom("knowledge_chats")
          .select("id")
          .where("kind", "=", "case")
          .where("case_id", "=", request.params.id)
          .orderBy("updated_at", "desc")
          .limit(MAX_CONVERSATIONS)
          .execute();
        const items = [];
        for (const chat of chats) items.push(await conversation(trx, request.params.id, chat.id));
        return CaseChatListSchema.parse({ items });
      });
    },
  );

  app.post(
    "/cases/:id/chat",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "Ask the case copilot a question; the answer streams on /stream",
        params: CaseParams,
        body: CaseChatRequestSchema,
        response: {
          202: CaseChatAcceptedSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const caseId = request.params.id;
      const accepted = await db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, caseId);
        let conversationId = request.body.conversation_id ?? null;
        if (conversationId) {
          const chat = await trx
            .selectFrom("knowledge_chats")
            .select(["id"])
            .where("id", "=", conversationId)
            .where("kind", "=", "case")
            .where("case_id", "=", caseId)
            .executeTakeFirst();
          if (!chat) throw new HttpProblem(404, "No such conversation.");
          const busy = await trx
            .selectFrom("knowledge_chat_turns")
            .select("id")
            .where("conversation_id", "=", conversationId)
            .where("status", "in", ["queued", "running"])
            .executeTakeFirst();
          if (busy) throw new HttpProblem(409, "The copilot is still answering; wait a moment.");
          await trx
            .updateTable("knowledge_chats")
            .set({ updated_at: sql`now()` })
            .where("id", "=", conversationId)
            .execute();
        } else {
          conversationId = randomUUID();
          await trx
            .insertInto("knowledge_chats")
            .values({
              id: conversationId,
              tenant_id: auth.tenantId,
              user_id: auth.userId,
              kind: "case",
              case_id: caseId,
              client_id: row.client_id ?? null,
              country: row.country ?? null,
              contract_type: row.contract_type ?? null,
              as_of: new Date().toISOString().slice(0, 10),
              document_ids: [],
            })
            .execute();
        }
        const turnId = randomUUID();
        await trx
          .insertInto("knowledge_chat_turns")
          .values({
            id: turnId,
            tenant_id: auth.tenantId,
            conversation_id: conversationId,
            user_id: auth.userId,
            question: request.body.message.trim(),
          })
          .execute();
        await writeOutbox(
          trx,
          buildEnvelope(
            CASE_CHAT_QUEUE,
            { conversation_id: conversationId, turn_id: turnId, kind: "answer", action_id: null },
            { tenantId: auth.tenantId, caseId, idempotencyKey: `case.chat:${turnId}` },
          ),
        );
        return { conversation_id: conversationId, turn_id: turnId };
      });
      reply.code(202);
      return CaseChatAcceptedSchema.parse(accepted);
    },
  );

  app.get(
    "/cases/:id/chat/:chatId",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "One copilot conversation (the signed-in user's own only)",
        params: ChatParams,
        response: { 200: CaseChatConversationSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        await visibleCase(trx, request.params.id);
        return conversation(trx, request.params.id, request.params.chatId);
      });
    },
  );

  app.post(
    "/cases/:id/chat/turns/:turnId/feedback",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "Helpful or Not helpful on a copilot answer",
        params: TurnParams,
        body: CaseChatFeedbackSchema,
        response: { 200: CaseChatConversationSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), async (trx) => {
        await visibleCase(trx, request.params.id);
        const turn = await trx
          .selectFrom("knowledge_chat_turns")
          .innerJoin(
            "knowledge_chats",
            "knowledge_chats.id",
            "knowledge_chat_turns.conversation_id",
          )
          .select(["knowledge_chat_turns.id", "knowledge_chat_turns.conversation_id"])
          .where("knowledge_chat_turns.id", "=", request.params.turnId)
          .where("knowledge_chats.case_id", "=", request.params.id)
          .executeTakeFirst();
        if (!turn) throw new HttpProblem(404, "No such answer.");
        await trx
          .updateTable("knowledge_chat_turns")
          .set({ feedback: request.body.value, feedback_note: request.body.note ?? null })
          .where("id", "=", turn.id)
          .execute();
        await writeOutbox(
          trx,
          buildEnvelope(
            CASE_CHAT_QUEUE,
            {
              conversation_id: turn.conversation_id,
              turn_id: turn.id,
              kind: "feedback",
              action_id: null,
            },
            {
              tenantId: auth.tenantId,
              caseId: request.params.id,
              idempotencyKey: `case.chat.feedback:${turn.id}:${request.body.value}:${Date.now()}`,
            },
          ),
        );
        return conversation(trx, request.params.id, turn.conversation_id);
      });
    },
  );

  app.post(
    "/cases/:id/chat/:chatId/actions/:actionId/confirm",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary:
          "Confirm a copilot card: it runs through the page's own handler, with your role and access",
        params: ActionParams,
        body: CaseActionConfirmSchema,
        response: {
          200: CaseChatConversationSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const params = request.params;
      // Only what the action itself refused (or a stale card) is kept on the card; a request
      // the person can fix (a decision card, an edit out of bounds, missing check details)
      // leaves the card proposed.
      let outcome: "stale" | "failed" | null = null;
      try {
        return await db.transaction(scope(auth), async (trx) => {
          const caseRow = await visibleCase(trx, params.id);
          const { card, action: proposed } = await lockedCard(trx, params);
          requireProposed(card);
          if (proposed.kind === "decide_reason") {
            throw new HttpProblem(
              422,
              "A decision card fills its reason on the review form; submit the form to decide.",
            );
          }
          if (proposed.kind === "rtw_check" && !request.body.rtw_check) {
            throw new HttpProblem(
              422,
              "Type the check's method, reference and result to record it.",
            );
          }
          if (new Date(card.expires_at).getTime() < Date.now()) {
            outcome = "stale";
            throw new HttpProblem(409, "This card timed out. Ask again.");
          }
          if ((caseRow.version ?? 0) !== card.case_version) {
            outcome = "stale";
            throw new HttpProblem(409, "The case changed since this was suggested. Ask again.");
          }
          const action = mergeEdits(proposed, request.body.action);
          outcome = "failed";
          const submitted = await runCard(trx, auth, params.id, action, request.body, {
            reviewId: uuid5(`case-chat-action:${card.id}`),
            auditDetails: { via: "copilot", action_id: card.id },
          });
          outcome = null;
          await markCard(trx, card, auth, "confirmed", {
            reviewId: submitted.reviewId,
            outcome: OUTCOME[action.kind] ?? "Sent.",
          });
          await scoreCard(trx, auth, card, "confirmed");
          return conversation(trx, params.id, params.chatId);
        });
      } catch (error) {
        const marked = outcome as "stale" | "failed" | null;
        if (marked && error instanceof HttpProblem && error.status !== 404) {
          await db.transaction(scope(auth), async (trx) => {
            const card = await trx
              .selectFrom("knowledge_chat_actions")
              .selectAll()
              .where("id", "=", params.actionId)
              .where("case_id", "=", params.id)
              .where("status", "=", "proposed")
              .forUpdate()
              .executeTakeFirst();
            if (!card) return;
            await markCard(trx, card, auth, marked, { outcome: error.detail ?? "Not done." });
            await scoreCard(trx, auth, card, marked);
          });
        }
        throw error;
      }
    },
  );

  app.post(
    "/cases/:id/chat/:chatId/actions/:actionId/apply",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "A decision card filled its reason on the review form (no decision is sent)",
        params: ActionParams,
        response: {
          200: CaseChatConversationSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const params = request.params;
      return db.transaction(scope(auth), async (trx) => {
        await visibleCase(trx, params.id);
        const { card, action } = await lockedCard(trx, params);
        if (action.kind !== "decide_reason") {
          throw new HttpProblem(422, "Only a decision card fills the review form.");
        }
        requireProposed(card);
        await markCard(trx, card, auth, "applied", {
          outcome: "Filled on the review form. Submit the form to decide.",
        });
        await scoreCard(trx, auth, card, "applied");
        return conversation(trx, params.id, params.chatId);
      });
    },
  );

  app.post(
    "/cases/:id/chat/:chatId/actions/:actionId/cancel",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["copilot"],
        summary: "Cancel a copilot card; nothing happens",
        params: ActionParams,
        response: {
          200: CaseChatConversationSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const params = request.params;
      return db.transaction(scope(auth), async (trx) => {
        await visibleCase(trx, params.id);
        const { card, action } = await lockedCard(trx, params);
        requireProposed(card);
        await markCard(trx, card, auth, "cancelled", { outcome: "Cancelled: nothing was done." });
        // A card a person said no to is a useful evaluation case (SPEC-23).
        await trx
          .insertInto("dataset_candidates")
          .values({
            tenant_id: auth.tenantId,
            case_id: params.id,
            kind: "copilot_action_cancelled",
            original: JSON.stringify(
              maskValue({ action, summary: card.summary, effects: card.effects }),
            ),
            corrected: JSON.stringify({ cancelled: true }),
            reason_codes: [],
            reviewer_id: auth.userId,
          })
          .execute();
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "copilot.card_cancelled",
          target: `case:${params.id}`,
          details: { action_id: card.id, kind: card.kind },
        });
        await scoreCard(trx, auth, card, "cancelled");
        return conversation(trx, params.id, params.chatId);
      });
    },
  );
};
