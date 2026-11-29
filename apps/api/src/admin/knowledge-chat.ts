// The knowledge test agent (SPEC-31 build 5, ADR-0048): ask the policies a question in a context.
//
//   GET  /admin/knowledge/chat/sources          the policy versions in effect for a context
//   POST /admin/knowledge/chat                  ask: 202 {conversation_id, turn_id}
//   GET  /admin/knowledge/chat/{conversation}   the conversation, with each turn's trail
//   POST /admin/knowledge/chat/turns/{id}/feedback   Helpful or Not helpful (and an evaluation
//                                               question)
//
// The API stores the question and publishes `knowledge.chat.requested` through its outbox; the
// workflow's knowledge role answers it and writes steps and the answer, with `pg_notify` on
// `lanyard_knowledge_chat`, which `/stream` turns into `knowledge_chat.changed` frames for the
// user who asked only. Row-level security shows a user their own conversations only. Admins and
// compliance leads may ask in any scope; a coordinator only in their own clients' scopes.
import { randomUUID } from "node:crypto";

import {
  KnowledgeChatAcceptedSchema,
  KnowledgeChatConversationSchema,
  KnowledgeChatFeedbackSchema,
  KnowledgeChatRequestSchema,
  KnowledgeDocumentListSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { AuthContext } from "../auth/service.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import { CLIENT_ID, iso, scope } from "./common.js";

export const KNOWLEDGE_CHAT_QUEUE = "knowledge.chat.requested";

const SourcesQuery = z.strictObject({
  client_id: CLIENT_ID.optional(),
  as_of: z.iso.date().optional(),
});
const ConversationParams = z.strictObject({ id: z.uuid() });

const lead = (auth: AuthContext) => auth.role === "admin" || auth.role === "compliance_lead";
const today = () => new Date().toISOString().slice(0, 10);

/** A coordinator asks only in a scope of their own clients; shared-only is for leads. */
async function assertScope(trx: Tx, auth: AuthContext, clientId: string | null): Promise<void> {
  if (clientId === null) {
    if (!lead(auth)) {
      throw new HttpProblem(403, "Choose one of your clients to test its knowledge.");
    }
    return;
  }
  const visible = await trx
    .selectFrom("api_clients")
    .select("client_id")
    .where("client_id", "=", clientId)
    .executeTakeFirst();
  if (!visible) throw new HttpProblem(404, "No such client.");
}

/** The active, indexed policy versions in effect on `asOf` for the client and the shared rules:
 * for each document, the newest version effective on or before that day. */
async function sources(trx: Tx, clientId: string | null, asOf: string) {
  const scopes = clientId ? [clientId, "shared"] : ["shared"];
  const rows = await trx
    .selectFrom("knowledge_documents")
    .select(["id", "scope", "title", "version", "effective_date", "active", "status", "created_at"])
    .where("scope", "in", scopes)
    .where("active", "=", true)
    .where("status", "=", "ready")
    .where("effective_date", "<=", asOf)
    .orderBy("scope")
    .orderBy("title")
    .orderBy("effective_date", "desc")
    .execute();
  const seen = new Set<string>();
  return rows.filter((r) => {
    const key = `${r.scope}/${r.title}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

async function conversation(trx: Tx, auth: AuthContext, id: string) {
  const chat = await trx
    .selectFrom("knowledge_chats")
    .selectAll()
    .where("id", "=", id)
    .executeTakeFirst();
  if (!chat) throw new HttpProblem(404, "No such conversation.");
  const turns = await trx
    .selectFrom("knowledge_chat_turns")
    .selectAll()
    .where("conversation_id", "=", id)
    .orderBy("created_at")
    .execute();
  const ids = turns.map((t) => t.id);
  const steps = ids.length
    ? await trx
        .selectFrom("knowledge_chat_steps")
        .selectAll()
        .where("turn_id", "in", ids)
        .orderBy("seq")
        .execute()
    : [];
  return KnowledgeChatConversationSchema.parse({
    conversation_id: chat.id,
    context: {
      client_id: chat.client_id,
      country: chat.country,
      contract_type: chat.contract_type,
      as_of: String(chat.as_of).slice(0, 10),
    },
    document_ids: chat.document_ids,
    turns: turns.map((t) => ({
      turn_id: t.id,
      question: t.question,
      status: t.status,
      answer: t.answer,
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
      // The retrieval details (queries, collections, scores) are for admins only.
      retrieval: auth.role === "admin" && Array.isArray(t.retrieval) ? t.retrieval : [],
      model_calls: t.model_calls,
      cost_usd: t.cost_usd === null ? null : Number(t.cost_usd),
      feedback: t.feedback,
      feedback_note: t.feedback_note,
      created_at: iso(t.created_at),
      finished_at: iso(t.finished_at),
    })),
  });
}

const sameIds = (a: string[], b: string[]) =>
  a.length === b.length && [...a].sort().join(",") === [...b].sort().join(",");

export const knowledgeChatRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/admin/knowledge/chat/sources",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["admin"],
        summary: "The policy versions in effect for a client (or shared only) on a day",
        querystring: SourcesQuery,
        response: {
          200: KnowledgeDocumentListSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const clientId = request.query.client_id ?? null;
      return db.transaction(scope(auth), async (trx) => {
        await assertScope(trx, auth, clientId);
        const rows = await sources(trx, clientId, request.query.as_of ?? today());
        return KnowledgeDocumentListSchema.parse({
          items: rows.map((r) => ({
            document_id: r.id,
            scope: r.scope,
            title: r.title,
            version: r.version,
            effective_date: String(r.effective_date).slice(0, 10),
            active: r.active,
            status: r.status,
            uploaded_at: iso(r.created_at),
          })),
          next_cursor: null,
        });
      });
    },
  );

  app.post(
    "/admin/knowledge/chat",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["admin"],
        summary: "Ask the knowledge test agent a question; the answer streams on /stream",
        body: KnowledgeChatRequestSchema,
        response: {
          202: KnowledgeChatAcceptedSchema,
          400: ProblemSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      const context = body.context;
      const clientId = context.client_id ?? null;
      const accepted = await db.transaction(scope(auth), async (trx) => {
        await assertScope(trx, auth, clientId);
        // Only documents of this context may be searched: the client's and the shared ones.
        const allowed = new Set((await sources(trx, clientId, context.as_of)).map((r) => r.id));
        const foreign = body.document_ids.filter((id) => !allowed.has(id));
        if (foreign.length) {
          throw new HttpProblem(422, "Some selected documents are not in effect in this context.", {
            errors: [{ path: "body.document_ids", message: `${foreign.length} not allowed` }],
          });
        }
        let conversationId = body.conversation_id ?? null;
        if (conversationId) {
          const chat = await trx
            .selectFrom("knowledge_chats")
            .selectAll()
            .where("id", "=", conversationId)
            .executeTakeFirst();
          if (!chat) throw new HttpProblem(404, "No such conversation.");
          const same =
            chat.client_id === clientId &&
            (chat.country ?? null) === (context.country ?? null) &&
            (chat.contract_type ?? null) === (context.contract_type ?? null) &&
            String(chat.as_of).slice(0, 10) === context.as_of &&
            sameIds(chat.document_ids, body.document_ids);
          if (!same) {
            throw new HttpProblem(
              409,
              "The context or the selected documents changed: start a new conversation.",
            );
          }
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
              client_id: clientId,
              country: context.country ?? null,
              contract_type: context.contract_type ?? null,
              as_of: context.as_of,
              document_ids: body.document_ids,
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
            question: body.message.trim(),
          })
          .execute();
        await writeOutbox(
          trx,
          buildEnvelope(
            KNOWLEDGE_CHAT_QUEUE,
            { conversation_id: conversationId, turn_id: turnId, kind: "answer" },
            { tenantId: auth.tenantId, idempotencyKey: `knowledge.chat:${turnId}` },
          ),
        );
        return { conversation_id: conversationId, turn_id: turnId };
      });
      reply.code(202);
      return KnowledgeChatAcceptedSchema.parse(accepted);
    },
  );

  app.get(
    "/admin/knowledge/chat/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["admin"],
        summary: "A knowledge test conversation (the signed-in user's own only)",
        params: ConversationParams,
        response: { 200: KnowledgeChatConversationSchema, 401: ProblemSchema, 404: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), (trx) => conversation(trx, auth, request.params.id));
    },
  );

  app.post(
    "/admin/knowledge/chat/turns/:id/feedback",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["admin"],
        summary: "Helpful or Not helpful; Not helpful can become an evaluation question",
        params: ConversationParams,
        body: KnowledgeChatFeedbackSchema,
        response: {
          200: KnowledgeChatConversationSchema,
          401: ProblemSchema,
          404: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const body = request.body;
      if (body.save_as_eval && body.value !== "not_helpful") {
        throw new HttpProblem(
          422,
          "Only an answer marked Not helpful becomes an evaluation question.",
        );
      }
      return db.transaction(scope(auth), async (trx) => {
        const turn = await trx
          .selectFrom("knowledge_chat_turns")
          .selectAll()
          .where("id", "=", request.params.id)
          .executeTakeFirst();
        if (!turn) throw new HttpProblem(404, "No such answer.");
        const chat = await trx
          .selectFrom("knowledge_chats")
          .selectAll()
          .where("id", "=", turn.conversation_id)
          .executeTakeFirstOrThrow();
        await trx
          .updateTable("knowledge_chat_turns")
          .set({ feedback: body.value, feedback_note: body.note ?? null })
          .where("id", "=", turn.id)
          .execute();
        if (body.save_as_eval) {
          await trx
            .insertInto("dataset_candidates")
            .values({
              tenant_id: auth.tenantId,
              case_id: null,
              kind: "knowledge_question",
              original: JSON.stringify({
                question: turn.question,
                context: {
                  client_id: chat.client_id,
                  country: chat.country,
                  contract_type: chat.contract_type,
                  as_of: String(chat.as_of).slice(0, 10),
                },
                document_ids: chat.document_ids,
                answer: turn.answer,
                status: turn.status,
                citations: turn.citations,
              }),
              corrected: JSON.stringify({
                expected_source: body.expected_source ?? null,
                note: body.note ?? null,
              }),
              reason_codes: ["KNOWLEDGE_NOT_HELPFUL"],
              reviewer_id: auth.userId,
            })
            .execute();
        }
        // The workflow sends the verdict to Langfuse as a score on the turn's trace.
        await writeOutbox(
          trx,
          buildEnvelope(
            KNOWLEDGE_CHAT_QUEUE,
            { conversation_id: chat.id, turn_id: turn.id, kind: "feedback" },
            {
              tenantId: auth.tenantId,
              idempotencyKey: `knowledge.chat.feedback:${turn.id}:${body.value}:${Date.now()}`,
            },
          ),
        );
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "knowledge.chat_feedback",
          target: `knowledge_chat:${chat.id}`,
          details: { turn_id: turn.id, value: body.value, saved_as_eval: body.save_as_eval },
        });
        return conversation(trx, auth, chat.id);
      });
    },
  );
};
