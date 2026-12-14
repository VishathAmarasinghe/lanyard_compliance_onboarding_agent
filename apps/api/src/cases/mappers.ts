// View rows to contract shapes. Every result is parsed by its generated Zod schema, so a row
// that does not fit the contract fails loudly here instead of reaching a client.
import {
  CaseDetailSchema,
  CaseSummarySchema,
  DocumentPartSummarySchema,
  DocumentSuggestionSchema,
  ExtractionSchema,
  ItemStatusSchema,
  ReasonSchema,
  VersionsUsedSchema,
} from "@lanyard/ts-common/contracts";
import type { FastifyBaseLogger } from "fastify";
import { z } from "zod";

import type { CaseDetailRows, CaseListRow } from "./repository.js";
import { isoDate, workingDaysBetween } from "./working-days.js";

// Parsed (output) shapes: defaults applied, so every field is present.
export type CaseSummary = z.output<typeof CaseSummarySchema>;
export type CaseDetail = z.output<typeof CaseDetailSchema>;
type Reason = z.output<typeof ReasonSchema>;
type ItemStatus = z.output<typeof ItemStatusSchema>;
type Extraction = z.output<typeof ExtractionSchema>;
type VersionsUsed = z.output<typeof VersionsUsedSchema>;

const iso = (value: Date | string | null | undefined): string | null =>
  value == null ? null : new Date(value).toISOString();

function parseList<S extends z.ZodType>(
  schema: S,
  value: unknown,
  log: FastifyBaseLogger,
  what: string,
): z.output<S>[] {
  if (!Array.isArray(value)) return [];
  const out: z.output<S>[] = [];
  for (const item of value) {
    const parsed = schema.safeParse(item);
    if (parsed.success) out.push(parsed.data);
    else log.warn({ what }, "stored value does not match its contract; left out");
  }
  return out;
}

function summaryFields(row: CaseListRow, today: string) {
  return {
    case_id: row.case_id,
    version: row.version,
    state: row.state,
    priority: row.priority,
    lane: row.lane,
    client_id: row.client_id,
    client_name: row.client_name,
    candidate_name: row.candidate_name,
    role: row.role,
    start_date: row.start_date,
    working_days_to_start: row.start_date ? workingDaysBetween(today, row.start_date) : null,
    review_due_at: iso(row.review_due_at),
    top_reason: row.top_reason,
    reason_count: row.reason_count ?? 0,
    triage: row.triage ?? false,
    degraded: row.degraded ?? false,
    security_flag: row.security_flag ?? false,
    updated_at: iso(row.updated_at),
  };
}

export function toCaseSummary(row: CaseListRow, now: Date = new Date()): CaseSummary {
  return CaseSummarySchema.parse(summaryFields(row, isoDate(now)));
}

/** `CaseEvent.summary` is a contract `Note`: at most 2000 characters. */
export const TIMELINE_SUMMARY_MAX = 2000;

/** A stored summary longer than the contract allows is cut, not a failed case page. */
export const clip = (text: string, max: number): string =>
  text.length <= max ? text : `${text.slice(0, max - 1)}…`;

const humanise = (type: string): string => {
  const text = type.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

type DocumentRow = CaseDetailRows["documents"][number];

/** What a document's current reading says about it beyond its type (SPEC-37): a supporting
 * document's kind and label, a degree's award status. */
export function readingFacts(extraction: Extraction | undefined): {
  supporting_kind: string | null;
  supporting_label: string | null;
  award_status: string | null;
} {
  const data = (extraction?.data ?? {}) as Record<string, unknown>;
  const award = data["award_status"] as { status?: string; value?: unknown } | undefined;
  return {
    supporting_kind: typeof data["kind"] === "string" ? data["kind"] : null,
    supporting_label: typeof data["label"] === "string" ? data["label"] : null,
    award_status: award?.status === "found" && typeof award.value === "string" ? award.value : null,
  };
}

const ViewPartSchema = DocumentPartSummarySchema.extend({ clean_key: z.string().nullable() });

/** A document across photos (SPEC-37): each photo with its file name, in page order. The view
 * also carries each photo's clean key, which never leaves the API. */
export function documentParts(
  d: DocumentRow,
  log: FastifyBaseLogger,
): { file_id: string; filename: string; pages: number[] }[] | undefined {
  if (d.parts == null) return undefined;
  return parseList(ViewPartSchema, d.parts, log, "document part").map((p) => ({
    file_id: p.file_id,
    filename: p.filename,
    pages: p.pages,
  }));
}

export interface DetailParts {
  detail: CaseDetail;
  reasons: Reason[];
  items: ItemStatus[];
  extractions: Extraction[];
  versions: VersionsUsed | null;
}

/** The case page's trace link (SPEC-21 R21-2): the template with the trace ID in it. */
export function traceUrl(template: string, traceId: string | null | undefined): string | null {
  if (!template || !traceId || !/^[0-9a-f]{32}$/.test(traceId)) return null;
  return template.replaceAll("{trace_id}", traceId);
}

export function toCaseDetail(
  rows: CaseDetailRows,
  log: FastifyBaseLogger,
  now: Date = new Date(),
  traceUrlTemplate = "",
): DetailParts {
  const { detail: row } = rows;
  const reasons = parseList(ReasonSchema, row.reasons, log, "reasons");
  const items = parseList(ItemStatusSchema, row.items, log, "items");
  const extractions = parseList(
    ExtractionSchema,
    rows.extractions.map((x) => x.data),
    log,
    "extraction",
  );
  const byDocument = new Map(extractions.map((x) => [x.document_id, x]));
  const unknownIds = new Set(
    rows.documents.flatMap((d) =>
      d.document_type === "unknown" && d.document_id ? [d.document_id] : [],
    ),
  );
  const versionsParsed = row.versions ? VersionsUsedSchema.safeParse(row.versions) : null;
  const versions = versionsParsed?.success ? versionsParsed.data : null;
  const hasRun =
    Number(row.model_calls ?? 0) > 0 || Number(row.tool_calls ?? 0) > 0 || row.trace_id != null;

  const detail = CaseDetailSchema.parse({
    ...summaryFields(row as unknown as CaseListRow, isoDate(now)),
    placement:
      row.placement_id && row.client_id && row.client_name && row.role && row.placement_start_date
        ? {
            placement_id: row.placement_id,
            client_id: row.client_id,
            client_name: row.client_name,
            role: row.role,
            contract_type: row.contract_type,
            country: row.country,
            start_date: row.placement_start_date,
            end_date: row.placement_end_date,
          }
        : null,
    candidate:
      row.candidate_id && row.candidate_name
        ? {
            candidate_id: row.candidate_id,
            full_name: row.candidate_name,
            email: row.candidate_email,
          }
        : null,
    documents: rows.documents.map((d) => ({
      document_id: d.document_id,
      file_id: d.file_id,
      filename: d.filename,
      document_type: d.document_type,
      pages: d.pages,
      quality_notes: d.quality_notes ?? [],
      name_mismatch: d.name_mismatch ?? false,
      ...readingFacts(byDocument.get(d.document_id ?? "")),
      parts: documentParts(d, log),
    })),
    // Only for documents still unknown: a filed page's suggestion is answered.
    document_suggestions: parseList(
      DocumentSuggestionSchema,
      rows.suggestions?.suggestions,
      log,
      "document suggestion",
    ).filter((s) => unknownIds.has(s.document_id)),
    failed_files: rows.files
      .filter((f) => f.failure_reason != null)
      .map((f) => ({ file_id: f.file_id, filename: f.filename, reason: f.failure_reason })),
    extractions,
    items,
    reasons,
    rtw_checks: rows.rtwChecks.map((r) => ({
      method: r.method,
      checked_at: iso(r.checked_at),
      result: r.result,
      reference: r.reference,
      follow_up_date: r.follow_up_date,
      checked_by: r.checked_by,
    })),
    timeline: rows.events.map((e) => ({
      seq: e.seq,
      type: e.type,
      at: iso(e.at),
      actor: e.actor,
      summary: clip(e.summary || humanise(e.type ?? "event"), TIMELINE_SUMMARY_MAX),
      state: e.state,
    })),
    versions,
    cost: hasRun
      ? {
          model_calls: Number(row.model_calls ?? 0),
          tool_calls: Number(row.tool_calls ?? 0),
          tokens_in: Number(row.tokens_in ?? 0),
          tokens_out: Number(row.tokens_out ?? 0),
          cost_usd: normaliseMoney(row.cost_usd),
          duration_ms: Number(row.duration_ms ?? 0),
        }
      : null,
    pending_approvals: Number(row.pending_approvals ?? 0),
    sender_verified: rows.senderVerified ?? null,
    // The latest agent run's trace, or the intake's before any run (SPEC-21 R21-2).
    trace_url: traceUrl(traceUrlTemplate, row.trace_id),
    runs: rows.runs.map((r) => ({
      run_id: r.run_id,
      started_at: iso(r.started_at),
      outcome: r.outcome,
      degraded: r.degraded ?? false,
      budget_hit: r.budget_hit,
      model_calls: Number(r.model_calls ?? 0),
      tool_calls: Number(r.tool_calls ?? 0),
      tokens_in: Number(r.tokens_in ?? 0),
      tokens_out: Number(r.tokens_out ?? 0),
      cost_usd: normaliseMoney(r.cost_usd),
      duration_ms: Number(r.duration_ms ?? 0),
    })),
    triage_options: rows.triageOptions.map((o) => ({
      placement_id: o.placement_id,
      client_id: o.client_id,
      client_name: o.client_name,
      role: o.role,
      start_date: o.start_date,
    })),
    final_route: row.final_route,
    closed_reason: row.closed_reason,
    rule_set_version: row.rule_set_version,
  });
  return { detail, reasons, items, extractions, versions };
}

/** Postgres NUMERIC as a contract Money string: at most six decimals, no sign, no exponent. */
export function normaliseMoney(value: string | number | null | undefined): string {
  const number = Number(value ?? 0);
  if (!Number.isFinite(number) || number <= 0) return "0";
  return number.toFixed(6).replace(/\.?0+$/, "");
}
