// Forward a person's decision to the workflow (SPEC-16 commit 4, architecture section 17).
//
// The API holds no case logic and never changes a case itself: it checks that the caller may
// decide (role, client assignment, case state), then writes one `case.review_decided` message to
// its outbox with the case version the decision was made on, and an audit entry, in one
// transaction. The workflow applies it exactly once and drops it if the case has moved on.
import type { ReviewDecision } from "@lanyard/ts-common/contracts";
import type { Selectable } from "kysely";

import { audit } from "../audit/log.js";
import type { AuthContext } from "../auth/service.js";
import type { Tx } from "../db/database.js";
import type { ApiCaseDetail } from "../db/schema.generated.js";
import { HttpProblem } from "../http/problem.js";
import { uuidv7 } from "../ids.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";

export type CaseRow = Selectable<ApiCaseDetail>;

export const CASE_ID = /^[A-Z]{2,6}-[0-9]{4}-[0-9]{4,6}$/;

/** The case as the caller may see it, or 404 (a hidden case looks exactly like a missing one). */
export async function visibleCase(trx: Tx, caseId: string): Promise<CaseRow> {
  const row = await trx
    .selectFrom("api_case_detail")
    .selectAll()
    .where("case_id", "=", caseId)
    .executeTakeFirst();
  if (!row) throw new HttpProblem(404, "No such case.");
  return row;
}

export function requireState(row: CaseRow, allowed: readonly string[], what: string): void {
  if (!row.state || !allowed.includes(row.state)) {
    throw new HttpProblem(
      409,
      `${what} is not possible while the case is ${row.state ?? "unknown"}.`,
    );
  }
}

export interface Submitted {
  reviewId: string;
  caseId: string;
}

export async function submitDecision(
  trx: Tx,
  auth: AuthContext,
  row: CaseRow,
  decision: ReviewDecision,
  options: { reviewId?: string; auditDetails?: Record<string, unknown> } = {},
): Promise<Submitted> {
  const caseId = row.case_id ?? "";
  const reviewId = options.reviewId ?? uuidv7();
  const envelope = buildEnvelope(
    "case.review_decided",
    {
      review_id: reviewId,
      reviewer_id: auth.userId,
      decided_at: new Date().toISOString(),
      decision,
    },
    {
      tenantId: auth.tenantId,
      idempotencyKey: `${caseId}:review:${reviewId}`,
      caseId,
      expectedCaseVersion: row.version ?? 0,
    },
  );
  await writeOutbox(trx, envelope);
  await audit(trx, {
    tenantId: auth.tenantId,
    actor: auth.userId,
    action: `review.${decision.kind}`,
    target: `case:${caseId}`,
    details: { review_id: reviewId, case_version: row.version, ...options.auditDetails },
  });
  return { reviewId, caseId };
}
