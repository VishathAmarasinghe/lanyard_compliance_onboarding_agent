import { describe, expect, it } from "vitest";

import { markdownBlocks } from "./knowledge";

describe("markdownBlocks", () => {
  it("reads headings, lists and paragraphs, with inline marks as plain text", () => {
    const blocks = markdownBlocks(
      [
        "# Lumio onboarding policy",
        "",
        "Contractors must send **all** documents",
        "before the start date.",
        "",
        "## Documents",
        "- A national identity card",
        "- A signed [NDA](https://example.test)",
        "  continued on the next line",
        "1. Bank letter",
      ].join("\n"),
    );
    expect(blocks).toEqual([
      { kind: "heading", level: 1, text: "Lumio onboarding policy" },
      { kind: "paragraph", text: "Contractors must send all documents before the start date." },
      { kind: "heading", level: 2, text: "Documents" },
      {
        kind: "list",
        items: [
          "A national identity card",
          "A signed NDA continued on the next line",
          "Bank letter",
        ],
      },
    ]);
  });

  it("drops single emphasis marks but keeps snake_case words", () => {
    expect(markdownBlocks("_SPECIMEN – SYNTHETIC_ and *note*, type: onboarding_policy")).toEqual([
      { kind: "paragraph", text: "SPECIMEN – SYNTHETIC and note, type: onboarding_policy" },
    ]);
  });

  it("never passes HTML through as markup", () => {
    const blocks = markdownBlocks("<script>alert(1)</script>");
    expect(blocks).toEqual([{ kind: "paragraph", text: "<script>alert(1)</script>" }]);
  });
});
