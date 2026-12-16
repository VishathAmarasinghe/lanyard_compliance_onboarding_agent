// The case agent's run trail (SPEC-33, ADR-0052), for every staff role who may open the case:
//
//   GET /cases/{id}/agent-runs            the case's runs, newest first
//   GET /agent-runs/{runId}/events        a run and its events (after `after`, when given)
//
// Both read through `api_agent_run_events` (the case rule), so a run on a case the user may not
// open answers 404. With AGENT_SHOW_THOUGHTS off, thought, note and plan events come back with
// no text; the trail itself is always saved in full.
//
// Thoughts and notes are the agent's own words and may quote a document: they were masked and
// cleaned to plain text by the workflow, and are cleaned again here (no links, no Markdown).
import {
  AgentRunEventSchema,
  AgentRunEventsSchema,
  AgentRunHeaderSchema,
  AgentRunListSchema,
  ProblemSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyPluginAsyncZod } from "fastify-type-provider-zod";
import { z } from "zod";

import { authOf, requireRole, STAFF } from "../auth/plugin.js";
import { traceUrl } from "../cases/mappers.js";
import type { Database } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import {
  caseVisible,
  getRun,
  listEvents,
  listRuns,
  type AgentRunEventRow,
  type AgentRunHeaderRow,
} from "./repository.js";

type AgentRunHeader = z.output<typeof AgentRunHeaderSchema>;
type AgentRunEvent = z.output<typeof AgentRunEventSchema>;
type AgentRunStatus = AgentRunHeader["status"];

export interface AgentRunRouteOptions {
  db: Database;
  showThoughts: boolean;
  traceUrlTemplate?: string;
}

const CaseParams = z.strictObject({ id: z.string().regex(/^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/) });
const RunParams = z.strictObject({ runId: z.uuid() });
const EventsQuery = z.strictObject({ after: z.coerce.number().int().min(-1).optional() });

const WORDS = new Set(["thought", "note", "plan", "verifier_thought"]);
const STATUSES = new Set([
  "proposed",
  "invalid_output",
  "model_refused",
  "budget",
  "model_unavailable",
]);

/** Plain text: no links (a URL loses its scheme), no Markdown emphasis, no HTML. */
export function plainText(value: string | null | undefined): string | null {
  if (value == null) return null;
  const out = value
    .replace(/!?\[([^\]]*)\]\(([^)\s]*)\)/g, "$1 $2")
    .replace(/<[^>]{1,200}>/g, " ")
    .replace(/(\*\*|__|`{1,3}|~~)/g, "")
    .replace(/\b(?:https?|ftp|mailto|javascript|data):\/{0,2}/gi, "")
    .trim();
  return out.length > 0 ? out.slice(0, 8000) : null;
}

function iso(value: unknown): string {
  const date = value instanceof Date ? value : new Date(String(value));
  return Number.isNaN(date.getTime()) ? new Date(0).toISOString() : date.toISOString();
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function toHeader(row: AgentRunHeaderRow, traceUrlTemplate: string): AgentRunHeader {
  const start = record(row.start_payload);
  const end = record(row.end_payload);
  const endOutcome = typeof end?.outcome === "string" ? end.outcome : null;
  const outcome = endOutcome ?? row.run_outcome;
  const status = (outcome && STATUSES.has(outcome) ? outcome : "running") as AgentRunStatus;
  const pass = typeof start?.pass_number === "number" ? start.pass_number : null;
  const num = (value: unknown, fallback: number | null): number | null =>
    typeof value === "number" && Number.isFinite(value) ? Math.max(0, value) : fallback;
  const cost = typeof end?.cost_usd === "string" ? end.cost_usd : row.run_cost_usd;
  return {
    run_id: row.run_id,
    case_id: row.case_id,
    pass_number: pass,
    status,
    started_at: iso(row.started_at),
    duration_ms: num(end?.duration_ms, row.run_duration_ms),
    model_calls: num(end?.model_calls, row.run_model_calls) ?? 0,
    tool_calls: num(end?.tool_calls, row.run_tool_calls) ?? 0,
    cost_usd: cost && /^[0-9]+(\.[0-9]{1,6})?$/.test(cost) ? cost : null,
    trace_url: traceUrl(traceUrlTemplate, row.trace_id),
    last_seq: Number(row.last_seq) || 0,
  };
}

export function toEvent(row: AgentRunEventRow, showThoughts: boolean): AgentRunEvent {
  const kind = (row.kind ?? "note") as AgentRunEvent["kind"];
  const payload = record(row.payload);
  const ids = Array.isArray(row.ids)
    ? row.ids.filter((v): v is string => typeof v === "string")
    : [];
  const hidden = !showThoughts && WORDS.has(kind);
  const problems = Array.isArray(payload?.problems)
    ? payload.problems.filter((p): p is string => typeof p === "string").map((p) => p.slice(0, 500))
    : [];
  return {
    seq: row.seq ?? 0,
    kind,
    created_at: iso(row.created_at),
    updated_at: iso(row.updated_at ?? row.created_at),
    model_call_seq: row.model_call_seq ?? null,
    label: row.label ?? null,
    text: hidden ? null : plainText(row.text),
    tool: row.tool ?? null,
    outcome: (row.outcome ?? null) as AgentRunEvent["outcome"],
    duration_ms: row.duration_ms ?? null,
    ids,
    requirement_id: row.requirement_id ?? null,
    state: (row.state ?? null) as AgentRunEvent["state"],
    problems,
    start: kind === "start" ? (payload as AgentRunEvent["start"]) : null,
    proposal: kind === "proposal" ? (payload as AgentRunEvent["proposal"]) : null,
    gate: kind === "gate" ? (payload as AgentRunEvent["gate"]) : null,
    end: kind === "end" ? (payload as AgentRunEvent["end"]) : null,
    verifier_start: kind === "verifier_start" ? (payload as AgentRunEvent["verifier_start"]) : null,
    verifier_item: kind === "verifier_item" ? (payload as AgentRunEvent["verifier_item"]) : null,
    verifier_end: kind === "verifier_end" ? (payload as AgentRunEvent["verifier_end"]) : null,
  };
}

export const agentRunRoutes: FastifyPluginAsyncZod<AgentRunRouteOptions> = async (
  app,
  { db, showThoughts, traceUrlTemplate = "" },
) => {
  app.get(
    "/cases/:id/agent-runs",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "The case agent's runs that kept a trail, newest first",
        params: CaseParams,
        response: {
          200: AgentRunListSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const rows = await db.transaction(
        { tenantId: auth.tenantId, userId: auth.userId },
        async (trx) => {
          if (!(await caseVisible(trx, request.params.id))) return null;
          return listRuns(trx, request.params.id);
        },
      );
      if (rows === null) throw new HttpProblem(404, "No such case, or it is not yours to see.");
      return {
        runs: rows.map((row) => toHeader(row, traceUrlTemplate)),
        show_thoughts: showThoughts,
      };
    },
  );

  app.get(
    "/agent-runs/:runId/events",
    {
      preValidation: requireRole(...STAFF),
      schema: {
        tags: ["cases"],
        summary: "One agent run's trail: thoughts, steps, checklist, proposal and gate",
        params: RunParams,
        querystring: EventsQuery,
        response: {
          200: AgentRunEventsSchema,
          401: ProblemSchema,
          403: ProblemSchema,
          404: ProblemSchema,
        },
      },
    },
    async (request) => {
      const auth = authOf(request);
      const found = await db.transaction(
        { tenantId: auth.tenantId, userId: auth.userId },
        async (trx) => {
          const run = await getRun(trx, request.params.runId);
          if (!run) return null;
          const after = request.query.after;
          const events = await listEvents(trx, request.params.runId, after);
          return { run, events };
        },
      );
      if (!found) throw new HttpProblem(404, "No such agent run, or it is not yours to see.");
      return {
        run: toHeader(found.run, traceUrlTemplate),
        events: found.events.map((row) => toEvent(row, showThoughts)),
        show_thoughts: showThoughts,
      };
    },
  );
};
