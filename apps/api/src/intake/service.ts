// Inbound emails and manual uploads into quarantine, with a scan requested for every file
// (architecture section 10, flow 1; SPEC-06).
//
// 1. Duplicates are dropped by Message-ID before anything is stored (R06-1; the unique index
//    is the final word when two deliveries race).
// 2. Accepted files go to `quarantine/{tenant}/{upload_id}/{sha256}`. Object writes cannot join a
//    database transaction, so they happen first; an object whose rows never commit is orphaned
//    and expires with the quarantine lifecycle.
// 3. One transaction writes the email, the upload, a row per file (accepted or rejected) and the
//    outbox messages: one `scan.requested` per accepted file, or `case.files_ready` with no
//    files when nothing goes to the scanner (R06-2). They commit together or not at all.
import {
  InboundEmailSchema,
  type IntakeFileReceipt,
  type UploadPurpose,
} from "@lanyard/ts-common/contracts";
import { sql } from "kysely";

import type { IntakeLimits } from "../config.js";
import { PG, pgErrorCode, type Database, type Tx } from "../db/database.js";
import { sha256Hex, uuidv7 } from "../ids.js";
import type { KeyValueStore } from "../kv/store.js";
import { buildEnvelope, writeOutbox } from "../outbox/writer.js";
import {
  currentTraceId,
  setAttributes,
  SPAN,
  withSpan,
  workflowAttributes,
} from "@lanyard/ts-common/telemetry";
import {
  openEmailCard,
  openUploadCard,
  refuseEmailCard,
  type EmailCard,
  type NotAcceptedReason,
} from "../activity/repository.js";
import type { QuarantineWriter } from "../storage/object-store.js";
import { planFiles, type IntakePlan, type PlannedFile } from "./plan.js";
import type { EmailOrigin, IncomingFile, ParsedEmail } from "./types.js";

export type EmailOutcome =
  | { status: "accepted"; emailId: string; uploadId: string; scanned: number; rejected: number }
  | { status: "duplicate"; emailId: string | null }
  | { status: "rate_limited"; emailId: string };

export interface UploadRequest {
  purpose: UploadPurpose;
  files: IncomingFile[];
  uploadedBy: string;
  placementId: string | null;
  caseId: string | null;
  /** For policy uploads: a client ID or `shared`. */
  scope: string | null;
  /** A People CSV import (SPEC-31): the client whose placements the file lists. The workflow
   * imports it through the roster importer once the scan passes it. */
  rosterClientId?: string | null;
  /** A policy upload's version and effective date from the form (SPEC-31). */
  policyVersion?: string | null;
  policyEffectiveDate?: string | null;
}

export interface UploadOutcome {
  uploadId: string;
  caseId: string | null;
  files: IntakeFileReceipt[];
}

export interface IntakeSettings {
  tenantId: string;
  limits: IntakeLimits;
  senderRateLimit: number;
  senderRateWindowSeconds: number;
}

const STORE_CONCURRENCY = 4;

async function inBatches<T>(items: T[], size: number, work: (item: T) => Promise<void>) {
  for (let i = 0; i < items.length; i += size) {
    await Promise.all(items.slice(i, i + size).map(work));
  }
}

export class IntakeService {
  constructor(
    private readonly db: Database,
    private readonly quarantine: QuarantineWriter,
    private readonly kv: KeyValueStore,
    private readonly settings: IntakeSettings,
  ) {}

  get tenantId(): string {
    return this.settings.tenantId;
  }

  quarantineKey(uploadId: string, sha256: string): string {
    return `${this.settings.tenantId}/${uploadId}/${sha256}`;
  }

  async #existingEmail(messageId: string): Promise<string | null> {
    const row = await this.db.transaction({ tenantId: this.tenantId }, (trx) =>
      trx
        .selectFrom("inbound_emails")
        .select("id")
        .where("message_id", "=", messageId)
        .executeTakeFirst(),
    );
    return row?.id ?? null;
  }

  /** True when this sender is over its rate limit (R06-7); counted once per new email. */
  async #senderLimited(from: string): Promise<boolean> {
    const key = `intake:sender:${this.tenantId}:${sha256Hex(from.toLowerCase())}`;
    const counter = await this.kv.increment(key, this.settings.senderRateWindowSeconds);
    return counter.count > this.settings.senderRateLimit;
  }

  async #store(uploadId: string, files: PlannedFile[]): Promise<void> {
    await inBatches(files, STORE_CONCURRENCY, (file) =>
      this.quarantine.putQuarantine(
        this.quarantineKey(uploadId, file.sha256),
        file.data,
        file.declaredType,
      ),
    );
  }

  /** Store one parsed email and request its scans. Safe to call twice with the same email.
   *
   * One `invoke_workflow` span (step `email_intake`): the root of the case's trace, carried by
   * every scan request this writes (SPEC-21). */
  async ingestEmail(
    email: ParsedEmail,
    origin: EmailOrigin = { provider: "test" },
  ): Promise<EmailOutcome> {
    return withSpan(
      SPAN.workflow,
      { ...workflowAttributes("email_intake"), "lanyard.intake.provider": origin.provider },
      async (span) => {
        const outcome = await this.#ingestEmail(email, origin);
        setAttributes(span, {
          "lanyard.intake.status": outcome.status,
          "lanyard.email_id": outcome.emailId,
          ...(outcome.status === "accepted"
            ? {
                "lanyard.upload_id": outcome.uploadId,
                "lanyard.intake.scanned": outcome.scanned,
                "lanyard.intake.rejected": outcome.rejected,
              }
            : {}),
        });
        return outcome;
      },
      { tracerName: "lanyard.api.intake" },
    );
  }

  async #ingestEmail(email: ParsedEmail, origin: EmailOrigin): Promise<EmailOutcome> {
    const known = await this.#existingEmail(email.messageId);
    if (known) {
      if (origin.cursor) await this.advanceCursor(origin.cursor.mailbox, origin.cursor.historyId);
      await this.#refusedCard(email, "duplicate");
      return { status: "duplicate", emailId: known };
    }

    const emailId = uuidv7();
    const uploadId = uuidv7();
    const rateLimited = await this.#senderLimited(email.from);
    const plan: IntakePlan = rateLimited
      ? { accepted: [], rejected: [], ignored: [] }
      : planFiles(email.files, this.settings.limits);
    const record = InboundEmailSchema.parse({
      email_id: emailId,
      message_id: email.messageId,
      in_reply_to: email.inReplyTo,
      references: email.references,
      provider_thread_id: email.providerThreadId,
      from: email.from,
      to: email.to,
      cc: email.cc,
      subject: email.subject,
      body_text: email.bodyText,
      received_at: email.receivedAt.toISOString(),
      spf: email.spf,
      dkim: email.dkim,
      auth_domain: email.authDomain,
      links_found: email.links,
      is_forward: email.isForward,
      forwarded_from: email.forwardedFrom,
    });

    if (!rateLimited) await this.#store(uploadId, plan.accepted);

    try {
      await this.db.transaction({ tenantId: this.tenantId }, async (trx) => {
        await trx
          .insertInto("inbound_emails")
          .values({
            id: emailId,
            tenant_id: this.tenantId,
            message_id: record.message_id,
            in_reply_to: record.in_reply_to ?? null,
            references: record.references ?? [],
            provider_thread_id: record.provider_thread_id ?? null,
            from_address: record.from,
            to_addresses: record.to,
            cc_addresses: record.cc ?? [],
            subject: record.subject ?? "",
            body_text: record.body_text,
            received_at: email.receivedAt,
            spf: record.spf,
            dkim: record.dkim,
            auth_domain: record.auth_domain ?? null,
            links_found: JSON.stringify(record.links_found ?? []),
            is_forward: record.is_forward ?? false,
            forwarded_from: record.forwarded_from ?? null,
            rate_limited: rateLimited,
            ignored_parts: JSON.stringify(plan.ignored),
          })
          .execute();
        if (!rateLimited) {
          await this.#writeUpload(trx, {
            uploadId,
            plan,
            purpose: "case",
            inboundEmailId: emailId,
            messageId: record.message_id,
            caseId: null,
            placementId: null,
            uploadedBy: null,
            scope: null,
          });
        }
        if (origin.cursor) await writeCursor(trx, this.tenantId, origin.cursor);
        // The email's card on the activity board (SPEC-29), in the same transaction.
        const card = this.#emailCard(email, {
          emailId,
          uploadId: rateLimited ? null : uploadId,
          refused: plan.rejected.length,
        });
        if (rateLimited) await refuseEmailCard(trx, card, "rate_limited");
        else await openEmailCard(trx, card);
      });
    } catch (error) {
      if (pgErrorCode(error) === PG.UNIQUE_VIOLATION) {
        // Another delivery of the same email committed first.
        await this.#refusedCard(email, "duplicate");
        return { status: "duplicate", emailId: await this.#existingEmail(email.messageId) };
      }
      throw error;
    }
    if (rateLimited) return { status: "rate_limited", emailId };
    return {
      status: "accepted",
      emailId,
      uploadId,
      scanned: plan.accepted.length,
      rejected: plan.rejected.length,
    };
  }

  #emailCard(
    email: Pick<ParsedEmail, "from" | "subject" | "files"> &
      Partial<Pick<ParsedEmail, "authDomain">>,
    ids: { emailId: string | null; uploadId: string | null; refused: number },
  ): EmailCard {
    return {
      tenantId: this.tenantId,
      emailId: ids.emailId,
      uploadId: ids.uploadId,
      sender: email.from,
      subject: email.subject ?? null,
      files: email.files.length,
      refused: ids.refused,
      traceId: currentTraceId(),
      senderVerified: email.authDomain === undefined ? null : email.authDomain !== null,
    };
  }

  /** An email intake did not take, on the activity board with the reason (SPEC-29). The card
   * is best effort: it never turns a refusal into an error. */
  async #refusedCard(
    email: Pick<ParsedEmail, "from" | "subject" | "files">,
    reason: NotAcceptedReason,
  ): Promise<void> {
    try {
      await this.db.transaction({ tenantId: this.tenantId }, (trx) =>
        refuseEmailCard(
          trx,
          this.#emailCard(email, { emailId: null, uploadId: null, refused: 0 }),
          reason,
        ),
      );
    } catch {
      // The board is a window; the refusal itself is already logged by the caller.
    }
  }

  /** The client of the case or placement an upload goes to, as the uploader may see it. */
  async #clientOf(trx: Tx, caseId: string | null, placementId: string | null) {
    if (caseId) {
      const row = await trx
        .selectFrom("api_case_list")
        .select("client_id")
        .where("case_id", "=", caseId)
        .executeTakeFirst();
      return row?.client_id ?? null;
    }
    if (placementId) {
      const row = await trx
        .selectFrom("api_placements")
        .select("client_id")
        .where("placement_id", "=", placementId)
        .executeTakeFirst();
      return row?.client_id ?? null;
    }
    return null;
  }

  /** An email the Gmail sync cannot parse: no subject or files can be trusted, only the fact. */
  async recordUnreadable(): Promise<void> {
    await this.#refusedCard({ from: "", subject: "", files: [] }, "unreadable");
  }

  /** A coordinator's (or, for policies, the compliance lead's) manual upload (R06-8). */
  async ingestUpload(request: UploadRequest): Promise<UploadOutcome> {
    return withSpan(
      SPAN.workflow,
      {
        ...workflowAttributes("upload", request.caseId),
        "lanyard.upload.purpose": request.purpose,
      },
      async (span) => {
        const outcome = await this.#ingestUpload(request);
        setAttributes(span, {
          "lanyard.upload_id": outcome.uploadId,
          "lanyard.intake.files": outcome.files.length,
        });
        return outcome;
      },
      { tracerName: "lanyard.api.intake" },
    );
  }

  async #ingestUpload(request: UploadRequest): Promise<UploadOutcome> {
    const uploadId = uuidv7();
    const plan = planFiles(request.files, this.settings.limits);
    await this.#store(uploadId, plan.accepted);
    await this.db.transaction(
      { tenantId: this.tenantId, userId: request.uploadedBy },
      async (trx) => {
        await this.#writeUpload(trx, {
          uploadId,
          plan,
          purpose: request.purpose,
          inboundEmailId: null,
          messageId: null,
          caseId: request.caseId,
          placementId: request.placementId,
          uploadedBy: request.uploadedBy,
          scope: request.scope,
          rosterClientId: request.rosterClientId ?? null,
          policyVersion: request.policyVersion ?? null,
          policyEffectiveDate: request.policyEffectiveDate ?? null,
        });
        // A case upload's card on the activity board (SPEC-29); policy uploads stay on the
        // Knowledge page.
        if (request.purpose === "case") {
          await openUploadCard(trx, {
            tenantId: this.tenantId,
            emailId: null,
            uploadId,
            sender: null,
            subject: null,
            files: request.files.length,
            refused: plan.rejected.length,
            traceId: currentTraceId(),
            caseId: request.caseId,
            clientId:
              request.rosterClientId ??
              (await this.#clientOf(trx, request.caseId, request.placementId)),
          });
        }
      },
    );
    return {
      uploadId,
      caseId: request.caseId,
      files: [
        ...plan.accepted.map((file) => ({
          file_id: file.fileId,
          filename: file.filename,
          status: "queued_for_scan" as const,
          reason: null,
        })),
        ...plan.rejected.map((file) => ({
          file_id: file.fileId,
          filename: file.filename,
          status: "rejected_at_intake" as const,
          reason: file.reason,
        })),
      ],
    };
  }

  async #writeUpload(
    trx: Tx,
    upload: {
      uploadId: string;
      plan: IntakePlan;
      purpose: UploadPurpose;
      inboundEmailId: string | null;
      messageId: string | null;
      caseId: string | null;
      placementId: string | null;
      uploadedBy: string | null;
      scope: string | null;
      rosterClientId?: string | null;
      policyVersion?: string | null;
      policyEffectiveDate?: string | null;
    },
  ): Promise<void> {
    const { uploadId, plan, purpose } = upload;
    const tenantId = this.tenantId;
    await trx
      .insertInto("uploads")
      .values({
        id: uploadId,
        tenant_id: tenantId,
        purpose,
        knowledge_scope: purpose === "policy" ? upload.scope : null,
        inbound_email_id: upload.inboundEmailId,
        case_id: upload.caseId,
        placement_id: upload.placementId,
        uploaded_by: upload.uploadedBy,
        roster_client_id: upload.rosterClientId ?? null,
        knowledge_version: purpose === "policy" ? (upload.policyVersion ?? null) : null,
        knowledge_effective_date:
          purpose === "policy" ? (upload.policyEffectiveDate ?? null) : null,
        expected_file_count: plan.accepted.length,
      })
      .execute();

    const rows = [
      ...plan.accepted.map((file) => ({
        id: file.fileId,
        tenant_id: tenantId,
        upload_id: uploadId,
        sha256: file.sha256,
        filename: file.filename,
        declared_type: file.declaredType,
        size: file.size,
        source: file.source,
        quarantine_key: this.quarantineKey(uploadId, file.sha256),
        scan_status: "pending",
      })),
      ...plan.rejected.map((file) => ({
        id: file.fileId,
        tenant_id: tenantId,
        upload_id: uploadId,
        sha256: file.sha256,
        filename: file.filename,
        declared_type: file.declaredType,
        size: file.size,
        source: file.source,
        quarantine_key: null,
        intake_rejection_reason: file.reason,
        scan_status: "failed",
        scan_failure_reason: file.reason,
      })),
    ];
    if (rows.length > 0) await trx.insertInto("upload_files").values(rows).execute();

    for (const file of plan.accepted) {
      const envelope = buildEnvelope(
        "scan.requested",
        {
          file: {
            upload_id: uploadId,
            file_id: file.fileId,
            sha256: file.sha256,
            filename: file.filename,
            declared_type: file.declaredType,
            size: file.size,
            source: file.source,
            parent_file_id: null,
            purpose,
          },
          quarantine_key: this.quarantineKey(uploadId, file.sha256),
          expected_file_count: plan.accepted.length,
          client_id: purpose === "policy" ? upload.scope : null,
        },
        { tenantId, idempotencyKey: `scan.requested:${file.fileId}`, caseId: upload.caseId },
      );
      await writeOutbox(trx, envelope);
    }

    // Nothing to scan: the workflow still matches the case and asks for the files (R06-2).
    if (plan.accepted.length === 0 && purpose === "case") {
      const envelope = buildEnvelope(
        "case.files_ready",
        {
          upload_id: uploadId,
          inbound_email_id: upload.inboundEmailId,
          message_id: upload.messageId,
          verdicts: [],
        },
        { tenantId, idempotencyKey: `case.files_ready:${uploadId}`, caseId: upload.caseId },
      );
      await writeOutbox(trx, envelope);
    }
  }

  /** Move the Gmail cursor forward when there is nothing else to store. */
  async advanceCursor(mailbox: string, historyId: string): Promise<void> {
    await this.db.transaction({ tenantId: this.tenantId }, (trx) =>
      writeCursor(trx, this.tenantId, { mailbox, historyId }),
    );
  }
}

/** Upsert the mailbox cursor, never moving it backwards (history IDs only grow). */
export async function writeCursor(
  trx: Tx,
  tenantId: string,
  cursor: { mailbox: string; historyId: string },
): Promise<void> {
  if (!/^\d{1,30}$/.test(cursor.historyId)) throw new Error("a Gmail history ID is digits only");
  await trx
    .insertInto("mailbox_cursors")
    .values({
      tenant_id: tenantId,
      mailbox: cursor.mailbox,
      history_id: cursor.historyId,
    })
    .onConflict((conflict) =>
      conflict.columns(["tenant_id", "mailbox"]).doUpdateSet({
        history_id: sql<string>`CASE
          WHEN mailbox_cursors.history_id IS NULL
            OR mailbox_cursors.history_id::numeric < excluded.history_id::numeric
          THEN excluded.history_id ELSE mailbox_cursors.history_id END`,
        updated_at: sql<Date>`now()`,
      }),
    )
    .execute();
}
