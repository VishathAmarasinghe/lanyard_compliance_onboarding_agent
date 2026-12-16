// SPEC-37 in the case detail: what a reading adds to a document (supporting kind, label, award
// status), the photos of a document across photos, and opening one photo's clean copy.
import { describe, expect, it } from "vitest";

import { documentParts, readingFacts } from "./mappers.js";
import { partFile } from "./routes.js";

const FORM_1 = "4419aaaa-0000-4000-8000-000000004419";
const FORM_2 = "4420aaaa-0000-4000-8000-000000004420";
const log = { warn: () => undefined } as never;

const viewParts = [
  { file_id: FORM_1, pages: [1], filename: "IMG_4419.HEIC", clean_key: "clean/t/4419" },
  { file_id: FORM_2, pages: [1], filename: "IMG_4420.HEIC", clean_key: "clean/t/4420" },
];

describe("document facts from the reading", () => {
  it("shows a supporting document's kind and a person's label", () => {
    const filed = {
      data: { document_type: "supporting_document", kind: "other", label: "Proof of address" },
    };
    expect(readingFacts(filed as never)).toEqual({
      supporting_kind: "other",
      supporting_label: "Proof of address",
      award_status: null,
    });
  });

  it("shows a degree's award status only when it was found", () => {
    const found = { data: { award_status: { status: "found", value: "provisional" } } };
    const missing = { data: { award_status: { status: "not_found", value: null } } };
    expect(readingFacts(found as never).award_status).toBe("provisional");
    expect(readingFacts(missing as never).award_status).toBeNull();
    expect(readingFacts(undefined)).toEqual({
      supporting_kind: null,
      supporting_label: null,
      award_status: null,
    });
  });
});

describe("a document across photos", () => {
  it("lists each photo with its file name, never its storage key", () => {
    const parts = documentParts({ parts: viewParts } as never, log);
    expect(parts).toEqual([
      { file_id: FORM_1, filename: "IMG_4419.HEIC", pages: [1] },
      { file_id: FORM_2, filename: "IMG_4420.HEIC", pages: [1] },
    ]);
    expect(JSON.stringify(parts)).not.toContain("clean/");
    expect(documentParts({ parts: null } as never, log)).toBeUndefined();
  });

  it("opens a photo only when it is one of the document's parts", () => {
    expect(partFile(viewParts, FORM_2)?.clean_key).toBe("clean/t/4420");
    expect(partFile(viewParts, "00000000-0000-4000-8000-000000000000")).toBeUndefined();
    expect(partFile(null, FORM_2)).toBeUndefined();
  });
});
