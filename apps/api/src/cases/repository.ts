// Case reads through the api_* views only (architecture section 7). The views already limit rows
// to the tenant and to the user's assigned clients, from `app.tenant_id` and `app.user_id`.
import type { CaseListQuerySchema } from "@lanyard/ts-common/contracts";
import { sql, type Selectable } from "kysely";
import type { z } from "zod";

import type { Tx } from "../db/database.js";
import type {
  ApiCaseDetail,
  ApiCaseDocumentSuggestions,
  ApiCaseDocuments,
  ApiCaseEvents,
  ApiCaseExtractions,
  ApiCaseFiles,
  ApiCaseList,
  ApiCaseRtwChecks,
  ApiCaseRuns,
  ApiCaseTriageOptions,
} from "../db/schema.generated.js";
import { NO_DEADLINE, NO_START_DATE, type InboxSortKey, type NewestSortKey } from "./cursor.js";

export type CaseListRow = Selectable<ApiCaseList>;
export type CaseDetailRow = Selectable<ApiCaseDetail>;
export type CaseListQuery = z.output<typeof CaseListQuerySchema>;

export interface CaseDetailRows {
  detail: CaseDetailRow;
  events: Selectable<ApiCaseEvents>[];
  documents: Selectable<ApiCaseDocuments>[];
  files: Selectable<ApiCaseFiles>[];
  extractions: Selectable<ApiCaseExtractions>[];
  rtwChecks: Selectable<ApiCaseRtwChecks>[];
  runs: Selectable<ApiCaseRuns>[];
  triageOptions: Selectable<ApiCaseTriageOptions>[];
  /** The agent's suggestions for unknown documents from the latest pass (SPEC-37). */
  suggestions?: Selectable<ApiCaseDocumentSuggestions> | null;
  /** The latest email's sender was authenticated (SPEC-30); null without an email. */
  senderVerified?: boolean | null;
}

const startKey = sql<string>`coalesce(start_date, ${NO_START_DATE}::date)`;
const deadlineKey = sql<Date>`coalesce(review_due_at, ${NO_DEADLINE}::timestamptz)`;
// Triage cases first: nothing else can happen until a person chooses the placement (ADR-0046).
const triageKey = sql<number>`(CASE WHEN triage THEN 0 ELSE 1 END)`;

export function sortKeyOf(row: CaseListRow): InboxSortKey {
  return {
    triageRank: row.triage ? 0 : 1,
    priorityRank: row.priority_rank ?? 1,
    startDate: row.start_date ?? NO_START_DATE,
    reviewDueAt: row.review_due_at ? new Date(row.review_due_at).toISOString() : NO_DEADLINE,
    caseId: row.case_id ?? "",
  };
}

export function newestKeyOf(row: CaseListRow): NewestSortKey {
  return {
    createdAt: row.created_at ? new Date(row.created_at).toISOString() : new Date(0).toISOString(),
    caseId: row.case_id ?? "",
  };
}

function filtered(trx: Tx, query: CaseListQuery) {
  let select = trx.selectFrom("api_case_list").selectAll();
  if (query.state) select = select.where("state", "=", query.state);
  if (query.client_id) select = select.where("client_id", "=", query.client_id);
  if (query.priority) select = select.where("priority", "=", query.priority);
  if (query.attention) {
    select = select.where((eb) =>
      eb.or([
        eb("state", "=", "needs_review"),
        eb("triage", "=", true),
        eb.and([eb("state", "=", "client_signoff"), eb("review_due_at", "<", sql<Date>`now()`)]),
      ]),
    );
  }
  return select;
}

/** One page of the inbox in urgency order; returns one extra row to tell if there is more. */
export async function listCases(
  trx: Tx,
  query: CaseListQuery,
  after: InboxSortKey | null,
): Promise<CaseListRow[]> {
  let select = filtered(trx, query);
  if (after) {
    select = select.where(
      sql<boolean>`(${triageKey}, priority_rank, ${startKey}, ${deadlineKey}, case_id) > (${after.triageRank}, ${after.priorityRank}, ${after.startDate}::date, ${after.reviewDueAt}::timestamptz, ${after.caseId})`,
    );
  }
  return select
    .orderBy(triageKey)
    .orderBy("priority_rank")
    .orderBy(startKey)
    .orderBy(deadlineKey)
    .orderBy("case_id")
    .limit(query.limit + 1)
    .execute();
}

/** One page of the inbox, newest case first (ADR-0046); one extra row tells if there is more. */
export async function listNewestCases(
  trx: Tx,
  query: CaseListQuery,
  after: NewestSortKey | null,
): Promise<CaseListRow[]> {
  let select = filtered(trx, query);
  if (after) {
    select = select.where(
      sql<boolean>`(created_at, case_id) < (${after.createdAt}::timestamptz, ${after.caseId})`,
    );
  }
  return select
    .orderBy("created_at", "desc")
    .orderBy("case_id", "desc")
    .limit(query.limit + 1)
    .execute();
}

/** Everything the case page shows, or null when the case does not exist or is not visible. */
export async function getCaseDetail(trx: Tx, caseId: string): Promise<CaseDetailRows | null> {
  const detail = await trx
    .selectFrom("api_case_detail")
    .selectAll()
    .where("case_id", "=", caseId)
    .executeTakeFirst();
  if (!detail) return null;
  const [events, documents, files, extractions, rtwChecks, runs, triageOptions, suggestions] =
    await Promise.all([
      trx
        .selectFrom("api_case_events")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("seq")
        .execute(),
      trx
        .selectFrom("api_case_documents")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("created_at")
        .execute(),
      trx
        .selectFrom("api_case_files")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("created_at")
        .execute(),
      trx
        .selectFrom("api_case_extractions")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("created_at")
        .execute(),
      trx
        .selectFrom("api_case_rtw_checks")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("checked_at")
        .execute(),
      trx
        .selectFrom("api_case_runs")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("started_at")
        .execute(),
      trx
        .selectFrom("api_case_triage_options")
        .selectAll()
        .where("case_id", "=", caseId)
        .orderBy("start_date")
        .execute(),
      trx
        .selectFrom("api_case_document_suggestions")
        .selectAll()
        .where("case_id", "=", caseId)
        .executeTakeFirst(),
    ]);
  // The latest email that brought files to the case: was its sender authenticated (SPEC-30)?
  const email = await trx
    .selectFrom("uploads as u")
    .innerJoin("inbound_emails as e", "e.id", "u.inbound_email_id")
    .select(["e.auth_domain"])
    .where("u.case_id", "=", caseId)
    .orderBy("e.received_at", "desc")
    .limit(1)
    .executeTakeFirst();
  const senderVerified = email ? email.auth_domain !== null : null;
  return {
    detail,
    events,
    documents,
    files,
    extractions,
    rtwChecks,
    runs,
    triageOptions,
    suggestions: suggestions ?? null,
    senderVerified,
  };
}
