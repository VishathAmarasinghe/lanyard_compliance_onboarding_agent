// How a case's documents read on screen. One uploaded file can hold several documents (a merged
// PDF is split into its NIC, degree, contract and so on), so a file with more than one document is
// shown once, with one button per document named by its type and pages.
import type { DocumentSummary, DocumentType } from "@lanyard/ts-common/contracts";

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
  unknown: "Unidentified",
};

/** A document's button label inside a split file: "NIC · p. 4", "Offer or contract · pp. 9–14". */
export function documentLabel(document: Pick<DocumentSummary, "document_type" | "pages">): string {
  const single = new Set(document.pages).size === 1;
  return `${DOCUMENT_TYPE_LABEL[document.document_type]} · ${single ? "p." : "pp."} ${pageRange(document.pages)}`;
}
