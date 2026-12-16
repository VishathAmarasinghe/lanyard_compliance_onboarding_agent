// Extracted values as the case page and review screen show them (SPEC-17).
//
// An extraction's `data` holds one object per field: the value, whether it was found, the code
// confidence and the evidence (the quote, the page and, when the reader gave one, a box on the
// page as fractions of its width and height). Nested values (an address, a list of items) are
// shown as text; only top-level fields can be corrected (R16-2).
import type { Extraction } from "@lanyard/ts-common/contracts";

export type BBox = [number, number, number, number];

export interface FieldView {
  documentId: string;
  fileId: string;
  path: string;
  label: string;
  value: string;
  raw: unknown;
  status: string;
  confidence: number | null;
  page: number | null;
  bbox: BBox | null;
  quote: string | null;
}

export type ConfidenceTone = "success" | "warning" | "danger" | "neutral";

interface FieldLike {
  value?: unknown;
  status?: string;
  confidence?: number;
  evidence?: {
    file_id?: string | null;
    page?: number | null;
    bbox?: number[] | null;
    quote?: string;
  } | null;
}

function isField(value: unknown): value is FieldLike {
  return (
    typeof value === "object" &&
    value !== null &&
    "status" in value &&
    typeof (value as { status: unknown }).status === "string"
  );
}

export function labelOf(path: string): string {
  const words = path.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(show).join(", ");
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .filter(([, v]) => v !== null && v !== undefined && v !== "")
      .map(([k, v]) => `${labelOf(k)}: ${show(v)}`)
      .join("; ");
  }
  return String(value);
}

function bboxOf(raw: number[] | null | undefined): BBox | null {
  if (!raw || raw.length !== 4) return null;
  const [x0, y0, x1, y1] = raw as BBox;
  if ([x0, y0, x1, y1].some((n) => typeof n !== "number" || n < 0 || n > 1)) return null;
  return x1 > x0 && y1 > y0 ? [x0, y0, x1, y1] : null;
}

/** Every top-level field of an extraction, in the order the schema lists them. */
export function fieldsOf(extraction: Extraction): FieldView[] {
  const data = extraction.data as unknown as Record<string, unknown>;
  const out: FieldView[] = [];
  for (const [path, value] of Object.entries(data)) {
    if (path === "document_type" || !isField(value)) continue;
    const evidence = value.evidence ?? null;
    out.push({
      documentId: extraction.document_id,
      // A document across photos (SPEC-37): the photo the evidence is on.
      fileId: evidence?.file_id ?? extraction.file_id,
      path,
      label: labelOf(path),
      value: show(value.value),
      raw: value.value ?? null,
      status: value.status ?? "not_found",
      confidence: typeof value.confidence === "number" ? value.confidence : null,
      page: evidence?.page ?? null,
      bbox: bboxOf(evidence?.bbox),
      quote: evidence?.quote ?? null,
    });
  }
  return out;
}

export function confidenceTone(field: Pick<FieldView, "status" | "confidence">): ConfidenceTone {
  if (field.status !== "found") return field.status === "unreadable" ? "danger" : "neutral";
  if (field.confidence === null) return "neutral";
  if (field.confidence >= 0.9) return "success";
  if (field.confidence >= 0.7) return "warning";
  return "danger";
}

export function confidenceText(field: Pick<FieldView, "status" | "confidence">): string {
  if (field.status === "not_found") return "Not found";
  if (field.status === "unreadable") return "Unreadable";
  return field.confidence === null ? "Found" : `${Math.round(field.confidence * 100)}%`;
}
