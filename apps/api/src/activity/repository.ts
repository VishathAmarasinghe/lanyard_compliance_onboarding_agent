// The live activity board, API side (SPEC-29, ADR-0046).
//
// The API opens a card for every email and coordinator upload, in the transaction that stores
// it, and finishes the card itself when intake refuses the email (a duplicate, a rate-limited
// sender, an unreadable message). The workflow carries the card on from the scan. Reads go
// through `api_activity` and `api_activity_steps`, which apply the client rule and show a card
// with no case to compliance leads and admins only.
//
// Card text is never document text, an email body or model output: the subject is masked here
// (rule 12) and every other line comes from the templates below.
import type { ActivityChanged } from "@lanyard/ts-common/contracts";
import { sql, type Selectable } from "kysely";

import type { Tx } from "../db/database.js";
import type { ApiActivity, ApiActivitySteps } from "../db/schema.generated.js";
import { mask } from "../logging/mask.js";

export const ACTIVITY_CHANGED_CHANNEL = "lanyard_activity_changed";

export type ActivityRow = Selectable<ApiActivity>;
export type ActivityStepRow = Selectable<ApiActivitySteps>;

/** Why intake did not take an email, as the card says it. */
export const NOT_ACCEPTED = {
  duplicate: "Already received; this copy was not processed again",
  rate_limited: "Too many emails from this sender; this one was not processed",
  unreadable: "Lanyard could not read this email; it was skipped",
} as const;

export type NotAcceptedReason = keyof typeof NOT_ACCEPTED;

/** Collapse whitespace and cut to `limit` characters (database limits: title and subject 200). */
export function clip(value: string | null | undefined, limit: number): string | null {
  if (value == null) return null;
  const text = value.replace(/\s+/g, " ").trim();
  if (!text) return null;
  return text.length <= limit ? text : `${text.slice(0, limit - 1)}…`;
}

/** The subject as a card shows it: masked, one line, at most 200 characters. */
export function cardSubject(subject: string | null | undefined): string | null {
  return clip(mask(subject ?? ""), 200);
}

/** A sender address the contract accepts, or null (a malformed From header shows no sender). */
export function cardSender(address: string | null | undefined): string | null {
  const value = (address ?? "").trim().toLowerCase();
  return value.length <= 320 && /^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$/.test(value) ? value : null;
}

function plural(count: number, word: string): string {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

export function receivedDetail(files: number, refused: number): string {
  if (files === 0) return "No files attached";
  const parts = [`${plural(files, "file")} attached`];
  if (refused > 0) parts.push(`${refused} refused at intake (type or size)`);
  return parts.join("; ");
}

export async function notifyActivity(trx: Tx, id: string): Promise<void> {
  const row = await trx
    .selectFrom("activity")
    .select(["tenant_id", "client_id", "case_id"])
    .where("id", "=", id)
    .executeTakeFirst();
  if (!row) return;
  const message: ActivityChanged = {
    tenant_id: row.tenant_id,
    activity_id: id,
    client_id: row.client_id,
    has_case: row.case_id !== null,
    changed_at: new Date().toISOString(),
  };
  await sql`SELECT pg_notify(${ACTIVITY_CHANGED_CHANNEL}, ${JSON.stringify(message)})`.execute(trx);
}

export interface EmailCard {
  tenantId: string;
  emailId: string | null;
  uploadId: string | null;
  sender: string | null;
  subject: string | null;
  files: number;
  refused: number;
  traceId: string | null;
  /** The sender passed SPF or DKIM aligned to its From domain (SPEC-30); unknown when absent. */
  senderVerified?: boolean | null;
}

const senderLabel = (verified: boolean | null | undefined): string =>
  verified === true ? " · Sender verified" : verified === false ? " · Sender not verified" : "";

async function insertCard(
  trx: Tx,
  card: EmailCard,
  kind: "email" | "upload",
  title: string,
  caseId: string | null = null,
  clientId: string | null = null,
): Promise<string> {
  const subject = cardSubject(card.subject);
  const row = await trx
    .insertInto("activity")
    .values({
      tenant_id: card.tenantId,
      kind,
      title: clip(title, 200) ?? kind,
      sender: cardSender(card.sender),
      subject,
      file_count: card.files,
      inbound_email_id: card.emailId,
      upload_id: card.uploadId,
      case_id: caseId,
      client_id: clientId,
      trace_id: card.traceId && /^[0-9a-f]{32}$/.test(card.traceId) ? card.traceId : null,
    })
    .returning("id")
    .executeTakeFirstOrThrow();
  return row.id;
}

async function addStep(
  trx: Tx,
  tenantId: string,
  cardId: string,
  step: {
    stage: "received" | "scanned";
    status: "running" | "done" | "warning";
    label: string;
    detail: string | null;
  },
): Promise<void> {
  await trx
    .insertInto("activity_steps")
    .values({
      tenant_id: tenantId,
      activity_id: cardId,
      stage: step.stage,
      status: step.status,
      label: step.label,
      detail: clip(step.detail, 500),
      started_at: sql<string>`clock_timestamp()`,
      finished_at: step.status === "running" ? null : sql<string>`clock_timestamp()`,
    })
    .execute();
}

/** An accepted email: received, and its files are on their way to the scanner. */
export async function openEmailCard(trx: Tx, card: EmailCard): Promise<string> {
  const id = await insertCard(trx, card, "email", cardSubject(card.subject) ?? "(no subject)");
  await addStep(trx, card.tenantId, id, {
    stage: "received",
    status: card.refused > 0 ? "warning" : "done",
    label: "Email received",
    detail: `${receivedDetail(card.files, card.refused)}${senderLabel(card.senderVerified)}`,
  });
  const queued = card.files - card.refused;
  await addStep(trx, card.tenantId, id, {
    stage: "scanned",
    status: "running",
    label: queued > 0 ? "Virus scan" : "Preparing the email",
    detail: queued > 0 ? `${plural(queued, "file")} queued` : null,
  });
  await notifyActivity(trx, id);
  return id;
}

/** An email intake refused: one finished card that says why. */
export async function refuseEmailCard(
  trx: Tx,
  card: EmailCard,
  reason: NotAcceptedReason,
): Promise<string> {
  const id = await insertCard(trx, card, "email", cardSubject(card.subject) ?? "(no subject)");
  await addStep(trx, card.tenantId, id, {
    stage: "received",
    status: "warning",
    label: "Email received",
    detail: NOT_ACCEPTED[reason],
  });
  await trx
    .updateTable("activity")
    .set({
      status: "not_accepted",
      outcome: NOT_ACCEPTED[reason],
      finished_at: sql<string>`now()`,
      updated_at: sql<string>`now()`,
    })
    .where("id", "=", id)
    .execute();
  await notifyActivity(trx, id);
  return id;
}

/** A coordinator's upload to a case or placement: received, files queued for the scanner. */
export async function openUploadCard(
  trx: Tx,
  card: EmailCard & { caseId: string | null; clientId: string | null },
): Promise<string> {
  const title = card.caseId ? `Files uploaded to ${card.caseId}` : "Files uploaded";
  const id = await insertCard(trx, card, "upload", title, card.caseId, card.clientId);
  await addStep(trx, card.tenantId, id, {
    stage: "received",
    status: card.refused > 0 ? "warning" : "done",
    label: "Upload received",
    detail: receivedDetail(card.files, card.refused),
  });
  const queued = card.files - card.refused;
  await addStep(trx, card.tenantId, id, {
    stage: "scanned",
    status: "running",
    label: "Virus scan",
    detail: `${plural(queued, "file")} queued`,
  });
  await notifyActivity(trx, id);
  return id;
}

export interface ActivityWindow {
  retentionHours: number;
  limit: number;
}

/** What runs now and what finished within the window, newest first (through the views). */
export async function listActivity(
  trx: Tx,
  window: ActivityWindow,
): Promise<{ running: ActivityRow[]; done: ActivityRow[]; steps: ActivityStepRow[] }> {
  const [running, done] = await Promise.all([
    trx
      .selectFrom("api_activity")
      .selectAll()
      .where("status", "=", "running")
      .orderBy("started_at", "desc")
      .limit(window.limit)
      .execute(),
    trx
      .selectFrom("api_activity")
      .selectAll()
      .where("status", "<>", "running")
      .where(sql<boolean>`finished_at >= now() - make_interval(hours => ${window.retentionHours})`)
      .orderBy("finished_at", "desc")
      .limit(window.limit)
      .execute(),
  ]);
  const ids = [...running, ...done].map((row) => row.id).filter((id): id is string => !!id);
  return { running, done, steps: await stepsOf(trx, ids) };
}

export async function getActivity(
  trx: Tx,
  id: string,
): Promise<{ card: ActivityRow; steps: ActivityStepRow[] } | null> {
  const card = await trx
    .selectFrom("api_activity")
    .selectAll()
    .where("id", "=", id)
    .executeTakeFirst();
  if (!card) return null;
  return { card, steps: await stepsOf(trx, [id]) };
}

async function stepsOf(trx: Tx, ids: string[]): Promise<ActivityStepRow[]> {
  if (ids.length === 0) return [];
  return trx
    .selectFrom("api_activity_steps")
    .selectAll()
    .where("activity_id", "in", ids)
    .orderBy("started_at")
    .orderBy("id")
    .execute();
}
