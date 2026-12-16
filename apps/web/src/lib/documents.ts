// How a case's documents read on screen. One uploaded file can hold several documents (a merged
// PDF is split into its NIC, degree, contract and so on), so a file with more than one document is
// shown once, with one button per document named by its type and pages.
import type { DocumentSummary, DocumentType, SupportingKind } from "@lanyard/ts-common/contracts";

export interface FileGroup {
  fileId: string;
  filename: string;
  documents: DocumentSummary[];
}

/** The documents grouped by the file they came from, files in their first-seen order and each
 * file's documents in page order. */
export function groupByFile(documents: readonly DocumentSummary[]): FileGroup[] {
  const groups = new Map<string, FileGroup>();
  for (const d of documents) {
    const group: FileGroup = groups.get(d.file_id) ?? {
      fileId: d.file_id,
      filename: d.filename,
      documents: [],
    };
    group.documents.push(d);
    groups.set(d.file_id, group);
  }
  return [...groups.values()].map((g) => ({
    ...g,
    documents: [...g.documents].sort((a, b) => firstPage(a) - firstPage(b)),
  }));
}

/** The first page of the file the document starts on. */
export function firstPage(document: Pick<DocumentSummary, "pages">): number {
  return document.pages.length ? Math.min(...document.pages) : 1;
}

/** Pages as runs: [4] → "4", [9, 10, 11] → "9–11", [2, 3, 8] → "2–3, 8". */
export function pageRange(pages: readonly number[]): string {
  const sorted = [...new Set(pages)].sort((a, b) => a - b);
  const runs: string[] = [];
  let start: number | undefined = sorted[0];
  let previous: number | undefined = start;
  for (const page of [...sorted.slice(1), undefined]) {
    if (page !== undefined && previous !== undefined && page === previous + 1) {
      previous = page;
      continue;
    }
    if (start !== undefined && previous !== undefined) {
      runs.push(start === previous ? `${start}` : `${start}–${previous}`);
    }
    start = page;
    previous = page;
  }
  return runs.join(", ");
}

export const DOCUMENT_TYPE_LABEL: Record<DocumentType, string> = {
  passport: "Passport",
  nic: "NIC",
  brp: "BRP",
  share_code_result: "Share code result",
  right_to_work_evidence: "Right-to-work evidence",
  degree_certificate: "Degree certificate",
  police_clearance: "Police clearance",
  signed_nda: "Signed NDA",
  background_check_consent: "Background check consent",
  bank_details: "Bank details",
  offer_contract: "Offer or contract",
  emergency_contact: "Emergency contact",
  joiner_roster: "Joiner roster",
  supporting_document: "Supporting document",
  unknown: "Unidentified",
};

/** The kinds of supporting document (SPEC-37); `other` carries a person's own label. */
export const SUPPORTING_KIND_LABEL: Record<SupportingKind, string> = {
  cover_letter: "Cover letter",
  cv: "CV",
  academic_transcript: "Academic transcript",
  reference_letter: "Reference letter",
  service_letter: "Service letter",
  professional_certificate: "Professional certificate",
  other: "Other",
};

type Named = Pick<DocumentSummary, "document_type" | "pages"> &
  Partial<Pick<DocumentSummary, "supporting_kind" | "supporting_label" | "award_status" | "parts">>;

/** What the document is, in words: "Cover letter", "Degree certificate (provisional)",
 * "Registrar's letter", or a person's own label for a page filed as other. */
export function documentName(document: Named): string {
  if (document.document_type === "supporting_document") {
    if (document.supporting_kind === "other" && document.supporting_label) {
      return document.supporting_label;
    }
    return document.supporting_kind
      ? SUPPORTING_KIND_LABEL[document.supporting_kind]
      : DOCUMENT_TYPE_LABEL.supporting_document;
  }
  if (document.document_type === "degree_certificate") {
    if (document.award_status === "provisional") return "Degree certificate (provisional)";
    if (document.award_status === "completion_letter") return "Registrar's letter";
  }
  return DOCUMENT_TYPE_LABEL[document.document_type];
}

/** A document's button label: "NIC · p. 4", "Offer or contract · pp. 9–14", and for a
 * document across photos "Emergency contact · 2 photos". */
export function documentLabel(document: Named): string {
  const photos = document.parts?.length ?? 0;
  if (photos > 1) return `${documentName(document)} · ${photos} photos`;
  const single = new Set(document.pages).size === 1;
  return `${documentName(document)} · ${single ? "p." : "pp."} ${pageRange(document.pages)}`;
}
