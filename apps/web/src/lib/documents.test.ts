import type { DocumentSummary } from "@lanyard/ts-common/contracts";
import { describe, expect, it } from "vitest";

import { documentLabel, firstPage, groupByFile, pageRange } from "./documents";

function doc(
  id: string,
  fileId: string,
  filename: string,
  type: DocumentSummary["document_type"],
  pages: number[],
): DocumentSummary {
  return {
    document_id: id,
    file_id: fileId,
    filename,
    document_type: type,
    pages,
    quality_notes: [],
    name_mismatch: false,
  };
}

describe("a case's documents on screen", () => {
  it("writes pages as runs", () => {
    expect(pageRange([4])).toBe("4");
    expect(pageRange([11, 9, 10])).toBe("9–11");
    expect(pageRange([2, 3, 8])).toBe("2–3, 8");
    expect(pageRange([5, 5])).toBe("5");
  });

  it("names a document in a split file by its type and pages", () => {
    expect(documentLabel({ document_type: "nic", pages: [4] })).toBe("NIC · p. 4");
    expect(documentLabel({ document_type: "offer_contract", pages: [9, 10, 11, 12, 13, 14] })).toBe(
      "Offer or contract · pp. 9–14",
    );
    expect(documentLabel({ document_type: "unknown", pages: [2, 3] })).toBe(
      "Unidentified · pp. 2–3",
    );
  });

  it("groups documents under the file they came from, in page order", () => {
    // TB-2026-0003: five files, twelve documents; the merged PDF holds eight of them.
    const documents = [
      doc("d1", "bank", "eStatement.pdf", "bank_details", [1, 2]),
      doc("d2", "merged", "Ishara_Fernando_Documents.pdf", "nic", [4]),
      doc("d3", "photo", "IMG_4417.HEIC", "police_clearance", [1]),
      doc("d4", "merged", "Ishara_Fernando_Documents.pdf", "unknown", [1]),
      doc("d5", "merged", "Ishara_Fernando_Documents.pdf", "offer_contract", [9, 10]),
    ];
    const groups = groupByFile(documents);
    expect(groups.map((g) => [g.filename, g.documents.map((d) => d.document_id)])).toEqual([
      ["eStatement.pdf", ["d1"]],
      ["Ishara_Fernando_Documents.pdf", ["d4", "d2", "d5"]],
      ["IMG_4417.HEIC", ["d3"]],
    ]);
  });

  it("opens a document on its own first page", () => {
    expect(firstPage({ pages: [9, 10, 11] })).toBe(9);
    expect(firstPage({ pages: [5] })).toBe(5);
  });
});
