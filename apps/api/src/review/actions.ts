// Every action a person can take on a case, as one handler each (SPEC-35 commit 3).
//
// The review routes, the reopen route and the copilot's confirm route all call these, so a
// card the copilot proposed runs exactly the checks of the page's button: the role, the client
// rule (the case is read through `api_case_detail`), the case state and the action's own rules.
// Each handler ends in `submitDecision`: one `case.review_decided` message and one audit entry,
// in the caller's transaction. Nothing here changes a case itself.
import type {
  ApprovalDecision,
  CaseReviewDecision,
  FieldCorrection,
  ReasonDecision,
  RescanRequest,
  RtwCheckRequest,
  UserRole,
} from "@lanyard/ts-common/contracts";
import { ReasonSchema } from "@lanyard/ts-common/contracts";
import { z } from "zod";

import type { AuthContext } from "../auth/service.js";
import type { Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import {
  requireState,
  submitDecision,
  visibleCase,
  type CaseRow,
  type Submitted,
} from "./decisions.js";

export const DECIDERS: readonly UserRole[] = ["coordinator", "compliance_lead", "admin"];
export const LEADS = new Set<UserRole>(["compliance_lead", "admin"]);
export const ADMINS: readonly UserRole[] = ["admin"];
export const OPEN = [
  "received",
  "checking",
  "waiting_on_candidate",
  "needs_review",
  "client_signoff",
  "ready",
];
/** A rescan sends the case back to Checking: not while a run is due, a client is deciding, or
 * the case is closed (reopen it instead). */
export const RESCAN_STATES = ["waiting_on_candidate", "needs_review", "ready"];

/** Options every handler accepts: a fixed review ID (a copilot card's) and audit details. */
export interface ActionOptions {
  reviewId?: string;
  auditDetails?: Record<string, unknown>;
}

export function requireRoleIn(auth: AuthContext, roles: readonly UserRole[]): void {
  if (!roles.includes(auth.role)) {
    throw new HttpProblem(403, "Your role cannot do that.");
  }
}

export function requireLeadOnSecurity(row: CaseRow, auth: AuthContext): void {
  if (row.security_flag && !LEADS.has(auth.role)) {
    throw new HttpProblem(
      403,
      "A security issue froze this case; only the compliance lead decides it.",
    );
  }
}

/** Every reason in the packet decided exactly once (codes may repeat; counts must match). */
export function checkCoverage(row: CaseRow, codes: string[]): void {
  const packet = z
    .array(ReasonSchema)
    .catch([])
    .parse(row.reasons ?? []);
  const want = new Map<string, number>();
  for (const reason of packet) want.set(reason.code, (want.get(reason.code) ?? 0) + 1);
  const got = new Map<string, number>();
  for (const code of codes) got.set(code, (got.get(code) ?? 0) + 1);
  const missing = [...want].filter(([code, n]) => got.get(code) !== n).map(([code]) => code);
  const extra = [...got.keys()].filter((code) => !want.has(code));
  if (missing.length || extra.length) {
    throw new HttpProblem(422, "Decide every reason in the review packet once, and only those.", {
      errors: [
        ...missing.map((code) => ({
          path: "body.decisions",
          message: `missing a decision for ${code}`,
        })),
        ...extra.map((code) => ({
          path: "body.decisions",
          message: `${code} is not in the packet`,
        })),
      ],
    });
  }
}

/** A copilot suggestion the review form says the reviewer saw must be a real card of theirs,
 * on this case and this reason, suggesting what it says (SPEC-35): the record is the API's
 * word, not the browser's. Row-level security shows a user their own cards only. */
async function checkCopilotSuggestions(
  trx: Tx,
  caseId: string,
  decisions: ReasonDecision[],
): Promise<void> {
  const seen = decisions.filter((d) => d.copilot);
  if (!seen.length) return;
  const ids = seen.map((d) => d.copilot!.action_id);
  const rows = await trx
    .selectFrom("knowledge_chat_actions")
    .select(["id", "case_id", "kind", "action"])
    .where("id", "in", ids)
    .execute();
  const byId = new Map(rows.map((r) => [r.id, r]));
  for (const decision of seen) {
    const card = byId.get(decision.copilot!.action_id);
    const action = (card?.action ?? {}) as { reason_code?: string; decision?: string };
    if (
      !card ||
      card.case_id !== caseId ||
      card.kind !== "decide_reason" ||
      action.reason_code !== decision.reason_code ||
      action.decision !== decision.copilot!.suggestion
    ) {
      throw new HttpProblem(422, "A copilot suggestion on the form does not match its card.", {
        errors: [{ path: "body.decisions", message: `suggestion for ${decision.reason_code}` }],
      });
    }
  }
}

/** `POST /cases/{id}/review`: the decisions of the review screen. */
export async function decideCase(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  decision: CaseReviewDecision,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  switch (decision.kind) {
    case "decide_reasons":
      requireState(row, ["needs_review"], "Deciding the reasons");
      if (row.triage) throw new HttpProblem(409, "Choose the placement before deciding reasons.");
      requireLeadOnSecurity(row, auth);
      checkCoverage(
        row,
        decision.decisions.map((d) => d.reason_code),
      );
      await checkCopilotSuggestions(trx, caseId, decision.decisions);
      break;
    case "ask_for_more": {
      requireState(row, ["needs_review"], "Asking for more");
      requireLeadOnSecurity(row, auth);
      const known = new Set(
        z
          .array(z.object({ requirement_id: z.string() }).loose())
          .catch([])
          .parse(row.items ?? [])
          .map((i) => i.requirement_id),
      );
      const unknown = decision.requirement_ids.filter((r) => known.size > 0 && !known.has(r));
      if (unknown.length) {
        throw new HttpProblem(422, `Not a required item of this case: ${unknown.join(", ")}.`);
      }
      break;
    }
    case "withdraw":
    case "reject":
      requireState(row, OPEN, "Closing the case");
      break;
    case "assign_placement": {
      if (!row.triage) throw new HttpProblem(409, "Only a triage case needs a placement chosen.");
      const placement = await trx
        .selectFrom("api_placements")
        .select(["placement_id", "status"])
        .where("placement_id", "=", decision.placement_id)
        .executeTakeFirst();
      if (!placement) throw new HttpProblem(422, "That placement does not exist or is not yours.");
      break;
    }
    case "set_document_type":
    case "file_as_supporting":
    case "leave_document_unknown": {
      // Naming, filing as supporting (SPEC-37) or leaving unknown: any decider, on an unknown
      // document of an open case. The workflow checks again when it applies the decision.
      requireState(row, OPEN, "Naming a document");
      const document = await trx
        .selectFrom("api_case_documents")
        .select(["document_id", "document_type"])
        .where("case_id", "=", caseId)
        .where("document_id", "=", decision.document_id)
        .executeTakeFirst();
      if (!document) throw new HttpProblem(422, "That document is not on this case.");
      if (document.document_type !== "unknown") {
        throw new HttpProblem(409, "Only an unknown document can be named.");
      }
      break;
    }
  }
  return submitDecision(trx, auth, row, decision, options);
}

/** `POST /cases/{id}/rtw-check`: the coordinator's official UK right-to-work check. */
export async function recordRtwCheck(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  body: RtwCheckRequest,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  requireState(row, OPEN, "Recording a right-to-work check");
  if (row.country !== "GB") {
    throw new HttpProblem(409, "A right-to-work check is recorded only on UK placements.");
  }
  return submitDecision(
    trx,
    auth,
    row,
    { kind: "record_rtw_check", check: { ...body, checked_by: auth.userId } },
    options,
  );
}

/** `POST /cases/{id}/corrections`: change one extracted value, with a reason. */
export async function correctField(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  body: FieldCorrection,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  requireState(row, OPEN, "Correcting a value");
  const extraction = await trx
    .selectFrom("api_case_extractions")
    .select(["extraction_id", "data"])
    .where("case_id", "=", caseId)
    .where("document_id", "=", body.document_id)
    .executeTakeFirst();
  if (!extraction) throw new HttpProblem(422, "That document has no reading on this case.");
  const field = body.field_path.split(/[.[]/)[0] ?? "";
  const data = (extraction.data as { data?: Record<string, unknown> } | null)?.data ?? {};
  if (!(field in data) || field === "document_type") {
    throw new HttpProblem(422, `${field} is not a field of that document.`, {
      errors: [{ path: "body.field_path", message: "no such field on the document" }],
    });
  }
  return submitDecision(
    trx,
    auth,
    row,
    { kind: "correct_field", correction: body },
    {
      ...options,
      auditDetails: {
        document_id: body.document_id,
        field_path: body.field_path,
        ...options.auditDetails,
      },
    },
  );
}

/** `POST /approvals/{id}`: approve, edit or reject one outbound action. With `caseId`, the
 * approval must belong to that case (a copilot card acts on its own case only). */
export async function decideApproval(
  trx: Tx,
  auth: AuthContext,
  approvalId: string,
  body: ApprovalDecision,
  options: ActionOptions & { caseId?: string } = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await trx
    .selectFrom("api_approvals")
    .selectAll()
    .where("approval_id", "=", approvalId)
    .executeTakeFirst();
  if (!row || (options.caseId !== undefined && row.case_id !== options.caseId)) {
    throw new HttpProblem(404, "No such approval.");
  }
  if (row.status === "superseded")
    throw new HttpProblem(409, "A newer draft replaced this request; open the current one.");
  if (row.status !== "pending")
    throw new HttpProblem(409, `This action was already ${row.status}.`);
  if (body.decision === "edit" && row.action_type !== "send_email") {
    throw new HttpProblem(422, "Only an email can be edited before it is sent.");
  }
  const found = await visibleCase(trx, row.case_id ?? "");
  return submitDecision(
    trx,
    auth,
    found,
    { kind: "decide_approval", approval_id: approvalId, batch_approval_id: null, decision: body },
    {
      reviewId: options.reviewId,
      auditDetails: { approval_id: approvalId, decision: body.decision, ...options.auditDetails },
    },
  );
}

/** `POST /cases/{id}/reopen`: an admin reopens a closed case (not after retention). */
export async function reopenCase(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  reason: string,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, ADMINS);
  const row = await visibleCase(trx, caseId);
  requireState(row, ["closed"], "Reopening");
  if (row.closed_reason === "retention") {
    throw new HttpProblem(
      409,
      "Retention already deleted this case's documents and extracted data, so it cannot be " +
        "reopened. Start a new case for the placement instead.",
      { title: "Deleted by retention" },
    );
  }
  return submitDecision(trx, auth, row, { kind: "reopen", reason }, options);
}

function requireRescannable(row: CaseRow, auth: AuthContext): void {
  if (row.state === "checking" || row.state === "received") {
    throw new HttpProblem(409, "A check is already running or due; wait for it to finish.");
  }
  if (row.state === "client_signoff") {
    throw new HttpProblem(409, "The client is deciding this case; withdraw it first to rescan.");
  }
  if (row.state === "closed") {
    throw new HttpProblem(409, "The case is closed; reopen it to check it again.");
  }
  requireState(row, RESCAN_STATES, "Checking again");
  if (row.triage) throw new HttpProblem(409, "Choose the placement first; that checks it again.");
  requireLeadOnSecurity(row, auth);
}

/** `POST /cases/{id}/rescan` (SPEC-35): check the case again, keeping or re-reading. */
export async function rescanCase(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  body: RescanRequest,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  requireRescannable(row, auth);
  return submitDecision(
    trx,
    auth,
    row,
    { kind: "rescan_case", mode: body.mode, reason: body.reason },
    { ...options, auditDetails: { mode: body.mode, ...options.auditDetails } },
  );
}

/** `POST /cases/{id}/documents/{documentId}/rescan` (SPEC-35): read one document again. */
export async function rescanDocument(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  documentId: string,
  reason: string,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  requireRescannable(row, auth);
  // `api_case_documents` holds live documents only: one deleted by retention, or a file that
  // never passed the scan, is not there.
  const document = await trx
    .selectFrom("api_case_documents")
    .select(["document_id"])
    .where("case_id", "=", caseId)
    .where("document_id", "=", documentId)
    .executeTakeFirst();
  if (!document) throw new HttpProblem(422, "That document is not on this case.");
  return submitDecision(
    trx,
    auth,
    row,
    { kind: "rescan_document", document_id: documentId, reason },
    { ...options, auditDetails: { document_id: documentId, ...options.auditDetails } },
  );
}

/** `POST /cases/{id}/client-actions/{actionId}/run` (SPEC-32): one of the client's mapped MCP
 * actions, now. The workflow builds its inputs from the case and sends it through the outbox
 * and approvals; nothing here or in a model fills them. A closed case may run one too (a
 * cancellation after a withdrawal). */
export async function runClientAction(
  trx: Tx,
  auth: AuthContext,
  caseId: string,
  actionId: string,
  options: ActionOptions = {},
): Promise<Submitted> {
  requireRoleIn(auth, DECIDERS);
  const row = await visibleCase(trx, caseId);
  if (row.triage)
    throw new HttpProblem(409, "Choose the placement first; the action fills its inputs from it.");
  requireLeadOnSecurity(row, auth);
  const client = row.client_id
    ? await trx
        .selectFrom("clients")
        .select(["settings"])
        .where("id", "=", row.client_id)
        .executeTakeFirst()
    : undefined;
  const actions =
    (client?.settings as { mcp_actions?: { action_id: string; label: string }[] } | null)
      ?.mcp_actions ?? [];
  const action = actions.find((a) => a.action_id === actionId);
  if (!action) throw new HttpProblem(404, "The client has no such hand-off action.");
  return submitDecision(
    trx,
    auth,
    row,
    { kind: "run_client_action", action_id: actionId },
    {
      ...options,
      auditDetails: { action_id: actionId, label: action.label, ...options.auditDetails },
    },
  );
}
