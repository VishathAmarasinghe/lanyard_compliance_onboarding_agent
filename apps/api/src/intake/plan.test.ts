import { describe, expect, it } from "vitest";

import { fakePdf, fakePng } from "../testing/mime.js";
import { planFiles, safeFilename } from "./plan.js";
import type { IncomingFile } from "./types.js";

const limits = {
  maxFileBytes: 20 * 1024 * 1024,
  maxEmailBytes: 25 * 1024 * 1024,
  maxFiles: 3,
  inlineImageMinBytes: 30 * 1024,
  inlineImageMinShortSidePx: 400,
};

const file = (filename: string, data: Buffer, extra: Partial<IncomingFile> = {}): IncomingFile => ({
  filename,
  contentType: "application/pdf",
  data,
  source: "attachment",
  inline: false,
  ...extra,
});

describe("planFiles", () => {
  it("rejects a file over the per-file limit and keeps the small one", () => {
    const plan = planFiles(
      [file("huge.pdf", Buffer.alloc(40 * 1024 * 1024, 1)), file("small.pdf", fakePdf())],
      limits,
    );
    expect(plan.accepted.map((f) => f.filename)).toEqual(["small.pdf"]);
    expect(plan.rejected).toEqual([
      expect.objectContaining({ filename: "huge.pdf", reason: "too_large" }),
    ]);
  });

  it("rejects files past the count limit and past the total size", () => {
    const tenMb = Buffer.alloc(10 * 1024 * 1024, 2);
    const plan = planFiles(
      [
        file("a.pdf", Buffer.concat([tenMb, Buffer.from("a")])),
        file("b.pdf", Buffer.concat([tenMb, Buffer.from("b")])),
        file("c.pdf", Buffer.concat([tenMb, Buffer.from("c")])),
        file("d.pdf", fakePdf(4000)),
        file("e.pdf", fakePdf(5000)),
      ],
      limits,
    );
    expect(plan.accepted.map((f) => f.filename)).toEqual(["a.pdf", "b.pdf", "d.pdf"]);
    expect(plan.rejected.map((f) => [f.filename, f.reason])).toEqual([
      ["c.pdf", "too_large"],
      ["e.pdf", "rejected_at_intake"],
    ]);
  });

  it("ignores a small inline logo but keeps a pasted phone photo", () => {
    const plan = planFiles(
      [
        file("logo.png", fakePng(120, 40, 4 * 1024), {
          contentType: "image/png",
          inline: true,
          source: "inline_image",
        }),
        file("photo.png", fakePng(3024, 4032, 60 * 1024), {
          contentType: "image/png",
          inline: true,
          source: "inline_image",
        }),
      ],
      limits,
    );
    expect(plan.accepted.map((f) => f.filename)).toEqual(["photo.png"]);
    expect(plan.ignored).toEqual([
      expect.objectContaining({ filename: "logo.png", reason: "below_inline_image_floor" }),
    ]);
  });

  it("never ignores an attached image, and stores identical bytes once", () => {
    const logo = fakePng(120, 40, 4 * 1024);
    const plan = planFiles(
      [
        file("logo.png", logo, { contentType: "image/png" }),
        file("copy.png", logo, { contentType: "image/png" }),
      ],
      limits,
    );
    expect(plan.accepted.map((f) => f.filename)).toEqual(["logo.png"]);
    expect(plan.ignored).toEqual([
      expect.objectContaining({ filename: "copy.png", reason: "duplicate" }),
    ]);
  });

  it("treats a truncated upload as too large", () => {
    const plan = planFiles([file("big.pdf", fakePdf(), { truncated: true })], limits);
    expect(plan.rejected[0]?.reason).toBe("too_large");
  });

  it("makes safe file names", () => {
    expect(safeFilename("../../etc/passwd", "text/plain", 0)).toBe("passwd");
    expect(safeFilename("", "application/pdf", 1)).toBe("attachment-2.pdf");
    expect(safeFilename("a\u0000b.pdf", "application/pdf", 0)).toBe("ab.pdf");
  });
});
