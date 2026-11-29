// The live activity board (SPEC-29, ADR-0046), for every staff role:
//
//   GET /activity        what runs now, and what finished within the window, newest first
//   GET /activity/{id}   one card, for the web app to refresh after `activity.changed`
//
// Both read through `api_activity`, so a coordinator sees only their clients' cards and triage
// cards; a card with no case (an email intake refused) is for compliance leads and admins.
import {
  ActivityItemSchema,
  ActivityListResponseSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { stepsByCard, toActivityItem } from "./mappers.js";
import { getActivity, listActivity } from "./repository.js";

export interface ActivitySettings {
  retentionHours: number;
  stallMinutes: number;
}

export interface ActivityRouteOptions {
  db: Database;
  settings: ActivitySettings;
  traceUrlTemplate?: string;
}

const LIST_LIMIT = 100;

const ActivityParams = z.strictObject({ id: z.uuid() });

export const activityRoutes: FastifyPluginAsyncZod<ActivityRouteOptions> = async (
  app,
  { db, settings, traceUrlTemplate = "" },
) => {
  app.get(
    "/activity",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["activity"],
        summary: "The live activity board: running cards and those finished within the window",
        response: { 200: ActivityListResponseSchema, 401: ProblemSchema, 403: ProblemSchema },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
        listActivity(trx, { retentionHours: settings.retentionHours, limit: LIST_LIMIT }),
      );
      const now = new Date();
      const steps = stepsByCard(rows.steps);
      const options = { now, stallMinutes: settings.stallMinutes, traceUrlTemplate };
      return {
        in_progress: rows.running.map((row) =>
          toActivityItem(row, steps.get(row.id ?? "") ?? [], options),
        ),
        done: rows.done.map((row) => toActivityItem(row, steps.get(row.id ?? "") ?? [], options)),
        retention_hours: settings.retentionHours,
        stall_minutes: settings.stallMinutes,
        generated_at: now.toISOString(),
      };
    },
  );

  app.get(
    "/activity/:id",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["activity"],
        summary: "One activity card with its steps",
        params: ActivityParams,
        response: {
          200: ActivityItemSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const found = await db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
        getActivity(trx, request.params.id),
      );
      if (!found) throw new HttpProblem(404, "No such activity card, or it is not yours to see.");
      return toActivityItem(found.card, found.steps, {
        now: new Date(),
        stallMinutes: settings.stallMinutes,
        traceUrlTemplate,
      });
    },
  );
};
