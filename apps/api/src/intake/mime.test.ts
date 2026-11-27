import { describe, expect, it } from "vitest";

import { buildEmail, fakePdf, fakePng, forwardOf } from "../testing/mime.js";
import { inlineForwardSender, MalformedEmailError, parseRawEmail } from "./mime.js";

describe("parseRawEmail", () => {
  it("reads thread headers, addresses and attachments", async () => {
    const parsed = await parseRawEmail(
      buildEmail({
        messageId: "<reply-1@example.test>",
        inReplyTo: "<request-1@lanyard.example.test>",
        references: ["<start@example.test>", "<request-1@lanyard.example.test>"],
        headers: {
          "Authentication-Results":
            "mx.google.com; dkim=pass header.i=@example.test; spf=softfail smtp.mailfrom=example.test",
        },
        parts: [{ filename: "nic.pdf", contentType: "application/pdf", data: fakePdf() }],
      }),
    );
    expect(parsed.messageId).toBe("<reply-1@example.test>");
    expect(parsed.inReplyTo).toBe("<request-1@lanyard.example.test>");
    expect(parsed.references).toEqual(["<start@example.test>", "<request-1@lanyard.example.test>"]);
    expect(parsed.from).toBe("kasun.perera@example.test");
    expect(parsed.spf).toBe("softfail");
    expect(parsed.dkim).toBe("pass");
    expect(parsed.files).toHaveLength(1);
    expect(parsed.files[0]).toMatchObject({
      filename: "nic.pdf",
      source: "attachment",
      inline: false,
    });
  });

  it("opens a forwarded email to the MIME level and keeps the original sender", async () => {
    const original = buildEmail({
      from: "Kasun Perera <kasun.perera@example.test>",
      parts: [{ filename: "degree.pdf", contentType: "application/pdf", data: fakePdf() }],
    });
    const parsed = await parseRawEmail(
      forwardOf(original, { from: "Lumio Hiring <hiring@lumio.example.test>", text: "FYI" }),
    );
    expect(parsed.isForward).toBe(true);
    expect(parsed.forwardedFrom).toBe("kasun.perera@example.test");
    expect(parsed.files).toEqual([
      expect.objectContaining({ filename: "degree.pdf", source: "forwarded_attachment" }),
    ]);
  });

  it("marks pasted images as inline", async () => {
    const parsed = await parseRawEmail(
      buildEmail({
        text: "photo below",
        parts: [
          {
            filename: "photo.png",
            contentType: "image/png",
            data: fakePng(3000, 4000, 50_000),
            disposition: "inline",
            contentId: "p1",
          },
        ],
      }),
    );
    expect(parsed.files[0]).toMatchObject({ source: "inline_image", inline: true });
  });

  it("derives a stable Message-ID when the email has none", async () => {
    const raw = Buffer.from(
      "From: a@example.test\r\nTo: compliance@example.test\r\nSubject: hi\r\n\r\nbody",
    );
    const first = await parseRawEmail(raw);
    const second = await parseRawEmail(raw);
    expect(first.messageId).toMatch(/@lanyard\.invalid>$/);
    expect(first.messageId).toBe(second.messageId);
  });

  it("refuses an email with no sender", async () => {
    await expect(
      parseRawEmail(Buffer.from("To: compliance@example.test\r\nSubject: x\r\n\r\nbody")),
    ).rejects.toBeInstanceOf(MalformedEmailError);
  });

  it("finds the original sender of an inline forward", () => {
    const body =
      "FYI\n\n---------- Forwarded message ---------\nFrom: Kasun <kasun.perera@example.test>\nDate: today";
    expect(inlineForwardSender(body)).toBe("kasun.perera@example.test");
  });
});
