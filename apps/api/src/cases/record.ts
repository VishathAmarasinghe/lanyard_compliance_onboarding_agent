// The case as one JSON record (SPEC-05 R05-3, REVIEW G04): what was found, checked against
// which rule, and why the case took its route. Built from the detail view, validated by the
// `CaseRecord` contract. Values extracted from documents join it as extraction lands (SPEC-11).
import { CaseRecordSchema, type ItemStatus, type RecordCheck } from "@lanyard/ts-common/contracts";
import type { z } from "zod";

import { HttpProblem } from "../http/problem.js";
import type { DetailParts } from "./mappers.js";
import { normaliseMoney } from "./mappers.js";
import type { CaseDetailRows } from "./repository.js";

const RESULT: Record<ItemStatus["status"], RecordCheck["result"]> = {
  satisfied: "pass",
  missing: "missing",
  not_accepted: "fail",
  uncertain: "uncertain",
};

/** A requirement ID (`agency.photo_id`) as a check slug (`agency_photo_id`). */
export function checkSlug(requirementId: string): string {
  const slug = requirementId
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "_")
    .replace(/^[^a-z]+/, "");
  return (slug || "check").slice(0, 63);
}

export function toCaseRecord(
  rows: CaseDetailRows,
  parts: DetailParts,
  now = new Date(),
): z.output<typeof CaseRecordSchema> {
  const row = rows.detail;
  if (!row.client_id || !row.role || !row.country || !row.placement_start_date) {
    throw new HttpProblem(409, "The case has no placement yet (triage), so there is no record.");
  }
  if (!row.final_route) {
    throw new HttpProblem(409, "The case has no decision yet, so there is no record.");
  }
  const agencyRecord = (value: string | null) =>
    value ? { value, source: null, confidence: 1, status: "found" as const } : null;

  return CaseRecordSchema.parse({
    schema_version: 1,
    case_id: row.case_id,
    client: row.client_id,
    placement: {
      placement_id: row.placement_id,
      role: row.role,
      country: row.country,
      contract_type: row.contract_type,
      location: row.location,
      start_date: row.placement_start_date,
      end_date: row.placement_end_date,
    },
    candidate: {
      full_name: agencyRecord(row.candidate_name),
      email: agencyRecord(row.candidate_email),
    },
    documents: (parts.detail.documents ?? []).map((document) => ({
      document_id: document.document_id,
      file: document.filename,
      type: document.document_type,
      quality: document.quality_notes?.length
        ? document.quality_notes.join(", ").slice(0, 200)
        : null,
    })),
    checks: parts.items.map((item) => ({
      check: checkSlug(item.requirement_id),
      result: RESULT[item.status],
      requirement_id: item.requirement_id,
      note: null,
      rule: null,
    })),
    state: row.state,
    route: row.final_route,
    priority: row.priority,
    degraded: row.degraded ?? false,
    reasons: parts.reasons,
    next_actions: [],
    versions: parts.versions ?? {
      rule_set_version: row.rule_set_version,
      settings_version: row.settings_version,
    },
    cost: {
      model_calls: Number(row.model_calls ?? 0),
      tool_calls: Number(row.tool_calls ?? 0),
      tokens_in: Number(row.tokens_in ?? 0),
      tokens_out: Number(row.tokens_out ?? 0),
      cost_usd: normaliseMoney(row.cost_usd),
      duration_ms: Number(row.duration_ms ?? 0),
    },
    generated_at: now.toISOString(),
  });
}
