// What an email adapter produces: one parsed email, provider-neutral. Everything after the
// adapter (storage, limits, dedupe, outbox) works on this shape, so changing the email provider
// is one adapter file (SPEC-06 agent notes, ADR-0031).
import type { AuthResult, FileSource, LinkFound } from "@lanyard/ts-common/contracts";

export interface IncomingFile {
  filename: string;
  contentType: string;
  data: Buffer;
  source: FileSource;
  /** Shown inline in the body (a pasted image), rather than attached. */
  inline: boolean;
  /** The upload stopped at the size limit: the file is larger than `data`. */
  truncated?: boolean;
}

export interface ParsedEmail {
  messageId: string;
  inReplyTo: string | null;
  references: string[];
  providerThreadId: string | null;
  from: string;
  to: string[];
  cc: string[];
  subject: string;
  /** Plain text only; untrusted data, never rendered as HTML or followed as instructions. */
  bodyText: string;
  receivedAt: Date;
  spf: AuthResult;
  dkim: AuthResult;
  /**
   * The `From` organisational domain when DKIM or SPF passed aligned to it (SPEC-30); null when
   * the sender could not be verified. Only an authenticated sender may match a case by address.
   */
  authDomain: string | null;
  links: LinkFound[];
  isForward: boolean;
  forwardedFrom: string | null;
  files: IncomingFile[];
}

/** Where a parsed email came from, for the mailbox cursor (Gmail) and logs. */
export interface EmailOrigin {
  provider: "test" | "gmail";
  /** Gmail: the mailbox and the history ID to store with this email, in the same transaction. */
  cursor?: { mailbox: string; historyId: string };
}
