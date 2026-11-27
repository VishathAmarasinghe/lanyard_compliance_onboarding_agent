// Builds raw test emails (RFC 5322 with MIME parts) and small synthetic files. Test-only.
// Every person and address is fictional; no real document content is ever used.
import { randomUUID } from "node:crypto";

export interface TestPart {
  filename?: string;
  contentType: string;
  data: Buffer;
  disposition?: "attachment" | "inline";
  contentId?: string;
}

export interface TestEmail {
  from?: string;
  to?: string;
  subject?: string;
  text?: string;
  html?: string;
  messageId?: string;
  inReplyTo?: string;
  references?: string[];
  headers?: Record<string, string>;
  parts?: TestPart[];
}

function wrap(base64: string): string {
  return base64.replace(/.{1,76}/g, (line) => `${line}\r\n`);
}

export function buildEmail(email: TestEmail): Buffer {
  const boundary = `b-${randomUUID()}`;
  const related = `r-${randomUUID()}`;
  const headers = [
    `From: ${email.from ?? "Kasun Perera <kasun.perera@example.test>"}`,
    `To: ${email.to ?? "compliance@example.test"}`,
    `Subject: ${email.subject ?? "My documents"}`,
    `Date: Fri, 27 Nov 2026 09:00:00 +0530`,
    `Message-ID: ${email.messageId ?? `<${randomUUID()}@example.test>`}`,
    ...(email.inReplyTo ? [`In-Reply-To: ${email.inReplyTo}`] : []),
    ...(email.references ? [`References: ${email.references.join(" ")}`] : []),
    ...Object.entries(email.headers ?? {}).map(([key, value]) => `${key}: ${value}`),
    "MIME-Version: 1.0",
    `Content-Type: multipart/mixed; boundary="${boundary}"`,
  ];
  const inline = (email.parts ?? []).filter((part) => part.disposition === "inline");
  const attached = (email.parts ?? []).filter((part) => part.disposition !== "inline");
  const body: string[] = [];

  const partBlock = (part: TestPart) =>
    [
      `Content-Type: ${part.contentType}${part.filename ? `; name="${part.filename}"` : ""}`,
      "Content-Transfer-Encoding: base64",
      `Content-Disposition: ${part.disposition ?? "attachment"}${part.filename ? `; filename="${part.filename}"` : ""}`,
      ...(part.contentId ? [`Content-ID: <${part.contentId}>`] : []),
      "",
      wrap(part.data.toString("base64")),
    ].join("\r\n");

  if (inline.length > 0 || email.html) {
    body.push(`--${boundary}`, `Content-Type: multipart/related; boundary="${related}"`, "");
    body.push(`--${related}`, "Content-Type: text/html; charset=utf-8", "");
    body.push(email.html ?? `<p>${email.text ?? ""}</p>`);
    for (const part of inline) body.push(`--${related}`, partBlock(part));
    body.push(`--${related}--`);
    if (email.text) {
      body.push(`--${boundary}`, "Content-Type: text/plain; charset=utf-8", "", email.text);
    }
  } else {
    body.push(
      `--${boundary}`,
      "Content-Type: text/plain; charset=utf-8",
      "",
      email.text ?? "Hello",
    );
  }
  for (const part of attached) body.push(`--${boundary}`, partBlock(part));
  body.push(`--${boundary}--`, "");
  return Buffer.from([...headers, "", ...body].join("\r\n"), "utf8");
}

/** A forwarded email: the original attached as message/rfc822. */
export function forwardOf(original: Buffer, forwarder: TestEmail): Buffer {
  return buildEmail({
    subject: "Fwd: documents",
    ...forwarder,
    parts: [
      ...(forwarder.parts ?? []),
      { contentType: "message/rfc822", filename: "original.eml", data: original },
    ],
  });
}

/** A file that starts like a PDF and is marked as a synthetic specimen. */
export function fakePdf(sizeBytes = 2048): Buffer {
  const head = Buffer.from("%PDF-1.7\n% SPECIMEN - SYNTHETIC\n");
  return Buffer.concat([head, Buffer.alloc(Math.max(sizeBytes - head.length, 0), 0x20)]);
}

/** A PNG header (signature and IHDR) claiming `width` x `height`, padded to `sizeBytes`. */
export function fakePng(width: number, height: number, sizeBytes: number): Buffer {
  const signature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const ihdr = Buffer.alloc(25);
  ihdr.writeUInt32BE(13, 0);
  ihdr.write("IHDR", 4, "ascii");
  ihdr.writeUInt32BE(width, 8);
  ihdr.writeUInt32BE(height, 12);
  ihdr[16] = 8;
  ihdr[17] = 2;
  const head = Buffer.concat([signature, ihdr]);
  return Buffer.concat([head, Buffer.alloc(Math.max(sizeBytes - head.length, 0), 1)]);
}
