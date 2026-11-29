// Raw RFC 5322 email to a `ParsedEmail` (SPEC-06 commit 2).
//
// The API opens an email only to the MIME level: headers, text, attachments and inline images.
// It never parses document contents (architecture section 7). Forwarded emails attached as
// `message/rfc822` (or `.eml`) are opened the same way: their attachments become
// `forwarded_attachment` files and their sender is the original sender (R06-4). Bodies are kept
// as plain text and never rendered as HTML (R06-1).
import { simpleParser, type AddressObject, type Attachment, type ParsedMail } from "mailparser";

import { sha256Hex } from "../ids.js";
import { alignedDomain, organisationalDomain, parseAuthenticationResults } from "./auth-results.js";
import { findFileSharingLinks } from "./links.js";
import type { IncomingFile, ParsedEmail } from "./types.js";

const MAX_BODY_CHARS = 200_000;
const MAX_FORWARD_DEPTH = 3;
const EMAIL = /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/;
const MESSAGE_ID = /^<?([^<>\s]{1,990})>?$/;

export class MalformedEmailError extends Error {
  override readonly name = "MalformedEmailError";
}

export interface ParseOverrides {
  receivedAt?: Date;
  providerThreadId?: string | null;
  spf?: ParsedEmail["spf"];
  dkim?: ParsedEmail["dkim"];
  /**
   * The test adapter only: true marks the sender verified (aligned to `From`), false marks it
   * not verified; left out, the topmost `Authentication-Results` header decides.
   */
  authenticated?: boolean;
  /** Used when the email has no To header (Gmail: the mailbox it was delivered to). */
  defaultRecipient?: string;
}

function addresses(value: AddressObject | AddressObject[] | undefined): string[] {
  const groups = value === undefined ? [] : Array.isArray(value) ? value : [value];
  const out = new Set<string>();
  for (const group of groups) {
    for (const entry of group.value) {
      const nested = entry.group ?? [entry];
      for (const member of nested) {
        const address = member.address?.trim().toLowerCase();
        if (address && EMAIL.test(address) && address.length <= 320) out.add(address);
      }
    }
  }
  return [...out];
}

function normaliseMessageId(value: string | undefined | null): string | null {
  const match = MESSAGE_ID.exec((value ?? "").trim());
  return match ? `<${match[1]}>` : null;
}

function references(value: string[] | string | undefined): string[] {
  const list = Array.isArray(value) ? value : (value ?? "").split(/\s+/);
  const ids = list
    .map((ref) => normaliseMessageId(ref))
    .filter((ref): ref is string => ref !== null);
  return [...new Set(ids)].slice(-50);
}

function topmostHeaderLine(mail: ParsedMail, name: string): string | undefined {
  const line = mail.headerLines.find((header) => header.key === name)?.line;
  return line?.slice(line.indexOf(":") + 1);
}

function isEmbeddedEmail(attachment: Attachment): boolean {
  return (
    attachment.contentType.toLowerCase() === "message/rfc822" ||
    (attachment.filename ?? "").toLowerCase().endsWith(".eml")
  );
}

/** A forward written inline in the body ("---------- Forwarded message ---------", "From: ..."). */
export function inlineForwardSender(text: string): string | null {
  const block =
    /-{3,}\s*(?:Forwarded message|Original Message)\s*-{3,}[\s\S]{0,400}?^\s*From:\s*(.+)$/im.exec(
      text,
    ) ?? /^\s*From:\s*(.+)$\s*^\s*Sent:/im.exec(text);
  const from = block?.[1];
  if (!from) return null;
  const address = (/<([^<>\s]+@[^<>\s]+)>/.exec(from)?.[1] ?? from.trim()).toLowerCase();
  return EMAIL.test(address) ? address : null;
}

interface Walked {
  files: IncomingFile[];
  forwardedFrom: string | null;
  forwardedText: string[];
  forwardedHtml: string[];
}

async function walkAttachments(
  attachments: Attachment[],
  depth: number,
  inForward: boolean,
): Promise<Walked> {
  const walked: Walked = { files: [], forwardedFrom: null, forwardedText: [], forwardedHtml: [] };
  for (const attachment of attachments) {
    if (isEmbeddedEmail(attachment) && depth < MAX_FORWARD_DEPTH) {
      const inner = await simpleParser(attachment.content, {
        ignoreEmbedded: true,
        checksumAlgo: false,
        skipImageLinks: true,
        skipTextToHtml: true,
      });
      walked.forwardedFrom ??= addresses(inner.from)[0] ?? null;
      if (inner.text) walked.forwardedText.push(inner.text);
      if (inner.html) walked.forwardedHtml.push(inner.html);
      const nested = await walkAttachments(inner.attachments, depth + 1, true);
      walked.files.push(...nested.files);
      walked.forwardedText.push(...nested.forwardedText);
      walked.forwardedHtml.push(...nested.forwardedHtml);
      continue;
    }
    const disposition = (attachment.contentDisposition ?? "attachment").toLowerCase();
    const inline = disposition === "inline" || attachment.related === true;
    walked.files.push({
      filename: attachment.filename ?? "",
      contentType: attachment.contentType.toLowerCase(),
      data: attachment.content,
      source: inForward ? "forwarded_attachment" : inline ? "inline_image" : "attachment",
      inline: !inForward && inline,
    });
  }
  return walked;
}

/** Parse a raw email. Throws `MalformedEmailError` when it has no usable sender. */
export async function parseRawEmail(
  raw: Buffer,
  overrides: ParseOverrides = {},
): Promise<ParsedEmail> {
  const mail = await simpleParser(raw, {
    ignoreEmbedded: true,
    checksumAlgo: false,
    skipImageLinks: true,
    skipTextToHtml: true,
  });

  const from = addresses(mail.from)[0];
  if (!from) throw new MalformedEmailError("the email has no valid From address");
  const to = addresses(mail.to);
  if (to.length === 0 && overrides.defaultRecipient) to.push(overrides.defaultRecipient);
  if (to.length === 0) throw new MalformedEmailError("the email has no valid To address");

  const walked = await walkAttachments(mail.attachments, 0, false);
  // Inline parts that are not images are ordinary attachments (a PDF shown inline, say).
  const files = walked.files.map((file) =>
    file.source === "inline_image" && !file.contentType.startsWith("image/")
      ? { ...file, source: "attachment" as const, inline: false }
      : file,
  );

  const ownText = mail.text ?? "";
  const subject = (mail.subject ?? "").slice(0, 998);
  const inlineForward = inlineForwardSender(ownText);
  const forwardedFrom = walked.forwardedFrom ?? inlineForward;
  const isForward = forwardedFrom !== null || /^\s*(fwd?|fw)\s*:/i.test(subject);
  const bodyText = [
    ownText,
    ...walked.forwardedText.map((text) => `----- Forwarded message -----\n${text}`),
  ]
    .join("\n\n")
    .slice(0, MAX_BODY_CHARS);
  const html = [mail.html || "", ...walked.forwardedHtml].join("\n");

  const auth = parseAuthenticationResults(topmostHeaderLine(mail, "authentication-results"));
  // A missing Message-ID still deduplicates: derive a stable one from the raw bytes.
  const messageId =
    normaliseMessageId(mail.messageId) ?? `<${sha256Hex(raw).slice(0, 40)}@lanyard.invalid>`;

  return {
    messageId,
    inReplyTo: normaliseMessageId(mail.inReplyTo),
    references: references(mail.references),
    providerThreadId: overrides.providerThreadId ?? null,
    from,
    to: to.slice(0, 100),
    cc: addresses(mail.cc).slice(0, 100),
    subject,
    bodyText,
    receivedAt: overrides.receivedAt ?? mail.date ?? new Date(),
    spf: overrides.spf ?? auth.spf,
    dkim: overrides.dkim ?? auth.dkim,
    authDomain:
      overrides.authenticated === undefined
        ? alignedDomain(from, auth)
        : overrides.authenticated
          ? organisationalDomain(from)
          : null,
    links: findFileSharingLinks(bodyText, html),
    isForward,
    forwardedFrom: isForward ? forwardedFrom : null,
    files,
  };
}
