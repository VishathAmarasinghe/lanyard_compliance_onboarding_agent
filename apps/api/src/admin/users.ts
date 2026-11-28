// Accounts, roles and client assignments (SPEC-20 commit 1, R20-2), and reopening a closed case
// (R20-5).
//
//   GET /admin/users, POST /admin/users, PUT /admin/users/{id}    admin only
//   POST /cases/{id}/reopen                                        admin only
//
// A coordinator sees only the clients assigned to them; the api_* views read the assignments on
// every request, so removing one takes effect on the user's next request. Deactivating a user ends
// their sessions at once. An admin cannot demote or deactivate themselves (no lock-out).
import {
  DecisionAcceptedSchema,
  ProblemSchema,
  ReopenRequestSchema,
  UserCreateSchema,
  UserListResponseSchema,
  UserUpdateSchema,
} from "@lanyard/ts-common/contracts";
import { hash } from "@node-rs/argon2";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { audit } from "../audit/log.js";
import { authOf, requireRole } from "../auth/plugin.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { CASE_ID, requireState, submitDecision, visibleCase } from "../review/decisions.js";
import { ADMIN, conflictAs, iso, scope, UuidParams } from "./common.js";

const CaseParams = z.strictObject({ id: z.string().regex(CASE_ID) });

async function listUsers(trx: Tx) {
  const rows = await trx.selectFrom("api_users").selectAll().orderBy("display_name").execute();
  return UserListResponseSchema.parse({
    items: rows.map((r) => ({
      user_id: r.user_id,
      email: r.email,
      display_name: r.display_name,
      role: r.role,
      active: r.active,
      client_ids: r.role === "coordinator" ? (r.client_ids ?? []) : [],
      last_login_at: iso(r.last_login_at),
    })),
  });
}

async function checkClients(trx: Tx, clientIds: string[]): Promise<void> {
  if (clientIds.length === 0) return;
  const found = await trx.selectFrom("clients").select("id").where("id", "in", clientIds).execute();
  const known = new Set(found.map((c) => c.id));
  const missing = clientIds.filter((c) => !known.has(c));
  if (missing.length) {
    throw new HttpProblem(422, "Assign only clients that exist.", {
      errors: missing.map((c) => ({ path: "body.client_ids", message: `no client ${c}` })),
    });
  }
}

async function assign(trx: Tx, tenantId: string, userId: string, clientIds: string[]) {
  await trx.deleteFrom("user_client_assignments").where("user_id", "=", userId).execute();
  const unique = [...new Set(clientIds)];
  if (unique.length) {
    await trx
      .insertInto("user_client_assignments")
      .values(unique.map((client_id) => ({ tenant_id: tenantId, user_id: userId, client_id })))
      .execute();
  }
}

export const userAdminRoutes: FastifyPluginAsyncZod<{ db: Database }> = async (app, { db }) => {
  app.get(
    "/admin/users",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Every account, its role and (for coordinators) its clients",
        response: { 200: UserListResponseSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      return db.transaction(scope(auth), listUsers);
    },
  );

  app.post(
    "/admin/users",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Create an account",
        body: UserCreateSchema,
        response: {
          201: UserListResponseSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          409: ProblemSchema,
          422: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const body = request.body;
      const passwordHash = await hash(body.password);
      const result = await db.transaction(scope(auth), async (trx) => {
        const clientIds = body.role === "coordinator" ? (body.client_ids ?? []) : [];
        await checkClients(trx, clientIds);
        const created = await conflictAs(
          () =>
            trx
              .insertInto("users")
              .values({
                tenant_id: auth.tenantId,
                email: body.email.toLowerCase(),
                display_name: body.display_name,
                role: body.role,
                password_hash: passwordHash,
              })
              .returning(["id"])
              .executeTakeFirstOrThrow(),
          "An account with this email already exists.",
        );
        await assign(trx, auth.tenantId, created.id, clientIds);
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "user.created",
          target: `user:${created.id}`,
          details: { role: body.role, client_ids: clientIds },
        });
        return listUsers(trx);
      });
      return reply.code(201).send(result);
    },
  );

  app.put(
    "/admin/users/:id",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Change a user's name, role, status and assigned clients",
        params: UuidParams,
        body: UserUpdateSchema,
        response: {
          200: UserListResponseSchema,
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
      const body = request.body;
      const userId = request.params.id;
      if (userId === auth.userId && (body.role !== "admin" || !body.active)) {
        throw new HttpProblem(409, "You cannot demote or deactivate your own account.");
      }
      return db.transaction(scope(auth), async (trx) => {
        const before = await trx
          .selectFrom("users")
          .select(["id", "role", "active"])
          .where("id", "=", userId)
          .executeTakeFirst();
        if (!before) throw new HttpProblem(404, "No such user.");
        const clientIds = body.role === "coordinator" ? (body.client_ids ?? []) : [];
        await checkClients(trx, clientIds);
        await trx
          .updateTable("users")
          .set({ display_name: body.display_name, role: body.role, active: body.active })
          .where("id", "=", userId)
          .execute();
        await assign(trx, auth.tenantId, userId, clientIds);
        if (!body.active || body.role !== before.role) {
          // A new role or a deactivated account takes effect now, not at the next login.
          await trx.deleteFrom("sessions").where("user_id", "=", userId).execute();
        }
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "user.updated",
          target: `user:${userId}`,
          details: {
            role: { from: before.role, to: body.role },
            active: { from: before.active, to: body.active },
            client_ids: clientIds,
          },
        });
        return listUsers(trx);
      });
    },
  );

  app.post(
    "/cases/:id/reopen",
    {
      preValidation: requireRole(...ADMIN),
      schema: {
        tags: ["admin"],
        summary: "Reopen a closed case: it is checked again (not after retention deleted it)",
        params: CaseParams,
        body: ReopenRequestSchema,
        response: {
          202: DecisionAcceptedSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
          409: ProblemSchema,
        },
      },
    },
    async (request, reply) => {
      const auth = authOf(request);
      const result = await db.transaction(scope(auth), async (trx) => {
        const row = await visibleCase(trx, request.params.id);
        requireState(row, ["closed"], "Reopening");
        if (row.closed_reason === "retention") {
          throw new HttpProblem(
            409,
            "Retention already deleted this case's documents and extracted data, so it cannot be " +
              "reopened. Start a new case for the placement instead.",
            { title: "Deleted by retention" },
          );
        }
        return submitDecision(trx, auth, row, { kind: "reopen", reason: request.body.reason });
      });
      return reply
        .code(202)
        .send({ status: "accepted", review_id: result.reviewId, case_id: result.caseId });
    },
  );
};
