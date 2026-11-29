// The case agent's run trail, API side (SPEC-33, ADR-0052).
//
// Reads go through `api_agent_run_events`, which applies the case rule (`app.can_see_client`);
// a run the user may not see simply has no rows, so the routes answer 404.
import { sql, type Selectable } from "kysely";

import type { Tx } from "../db/database.js";
import type { ApiAgentRunEvents } from "../db/schema.generated.js";

export type AgentRunEventRow = Selectable<ApiAgentRunEvents>;

export interface AgentRunHeaderRow {
  run_id: string;
  case_id: string;
  started_at: Date | string;
  last_seq: number;
  start_payload: unknown;
  end_payload: unknown;
  trace_id: string | null;
  run_duration_ms: number | null;
  run_model_calls: number | null;
  run_tool_calls: number | null;
  run_cost_usd: string | null;
  run_outcome: string | null;
}

/** Whether the user may open the case (the case page's rule). */
export async function caseVisible(trx: Tx, caseId: string): Promise<boolean> {
  const row = await trx
    .selectFrom("api_case_detail")
    .select("case_id")
    .where("case_id", "=", caseId)
    .executeTakeFirst();
  return row !== undefined;
}

const HEADER_SELECT = sql`
  SELECT e.run_id::text AS run_id,
         min(e.case_id) AS case_id,
         min(e.created_at) AS started_at,
         max(e.seq) AS last_seq,
         (array_agg(e.payload) FILTER (WHERE e.kind = 'start'))[1] AS start_payload,
         (array_agg(e.payload ORDER BY e.seq DESC) FILTER (WHERE e.kind = 'end'))[1] AS end_payload,
         min(e.trace_id) AS trace_id,
         min(e.run_duration_ms) AS run_duration_ms,
         min(e.run_model_calls) AS run_model_calls,
         min(e.run_tool_calls) AS run_tool_calls,
         min(e.run_cost_usd)::text AS run_cost_usd,
         min(e.run_outcome) AS run_outcome
    FROM api_agent_run_events e
`;

/** The case's runs that kept a trail, newest first. */
export async function listRuns(trx: Tx, caseId: string): Promise<AgentRunHeaderRow[]> {
  const result = await sql<AgentRunHeaderRow>`
    ${HEADER_SELECT}
    WHERE e.case_id = ${caseId}
    GROUP BY e.run_id
    ORDER BY min(e.created_at) DESC
    LIMIT 50
  `.execute(trx);
  return result.rows;
}

export async function getRun(trx: Tx, runId: string): Promise<AgentRunHeaderRow | null> {
  const result = await sql<AgentRunHeaderRow>`
    ${HEADER_SELECT}
    WHERE e.run_id = ${runId}::uuid
    GROUP BY e.run_id
  `.execute(trx);
  return result.rows[0] ?? null;
}

export async function listEvents(
  trx: Tx,
  runId: string,
  after: number | undefined,
): Promise<AgentRunEventRow[]> {
  let query = trx
    .selectFrom("api_agent_run_events")
    .selectAll()
    .where("run_id", "=", runId)
    .orderBy("seq", "asc")
    .limit(1000);
  if (after !== undefined) query = query.where("seq", ">", after);
  return query.execute();
}
