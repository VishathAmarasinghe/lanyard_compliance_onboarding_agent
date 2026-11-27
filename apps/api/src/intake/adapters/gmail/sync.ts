// Gmail notifications to stored emails (SPEC-06 R06-9 steps 4 to 6).
//
// A notification carries only the mailbox and a history ID. The API lists the history from the
// last stored cursor, fetches each added message in raw form, and runs it through the same
// parser and intake as every other email. The cursor is stored in the same transaction as each
// email, so a missed or failed notification loses nothing: the next one lists from the cursor.
// Pub/Sub delivers at least once, so notifications are deduplicated by their Pub/Sub message ID,
// and emails, as always, by Message-ID.
import { randomUUID } from "node:crypto";

import type { FastifyBaseLogger } from "fastify";

import { sql } from "kysely";

import type { Database } from "../../../db/database.js";
import type { KeyValueStore } from "../../../kv/store.js";
import { MalformedEmailError, parseRawEmail } from "../../mime.js";
import type { IntakeService } from "../../service.js";
import { HistoryGoneError, type GmailApi } from "./client.js";
import type { Notification } from "./push.js";

const PROCESSED_TTL_SECONDS = 8 * 24 * 3600;
const LOCK_TTL_SECONDS = 120;
/** When the cursor is missing or too old, re-read this much of the inbox (dedupe makes it safe). */
const RECOVERY_QUERY = "newer_than:8d";

export class MailboxBusyError extends Error {
  override readonly name = "MailboxBusyError";
}

export type SyncOutcome = "processed" | "duplicate" | "stale" | "other_mailbox";

/** Where emails go: the intake service (tests pass a fake). */
export type EmailSink = Pick<IntakeService, "tenantId" | "ingestEmail" | "advanceCursor">;

/** The stored Gmail cursor per mailbox (`mailbox_cursors`). */
export interface CursorStore {
  read(mailbox: string): Promise<string | null>;
  /** Record a new watch; starts the cursor only when there is none. */
  recordWatch(mailbox: string, historyId: string, expiresAt: Date): Promise<void>;
}

export class DatabaseCursorStore implements CursorStore {
  constructor(
    private readonly db: Database,
    private readonly tenantId: string,
  ) {}

  async read(mailbox: string): Promise<string | null> {
    const row = await this.db.transaction({ tenantId: this.tenantId }, (trx) =>
      trx
        .selectFrom("mailbox_cursors")
        .select("history_id")
        .where("mailbox", "=", mailbox)
        .executeTakeFirst(),
    );
    return row?.history_id ?? null;
  }

  async recordWatch(mailbox: string, historyId: string, expiresAt: Date): Promise<void> {
    // Moving an existing cursor forward here would skip messages not processed yet.
    await this.db.transaction({ tenantId: this.tenantId }, (trx) =>
      trx
        .insertInto("mailbox_cursors")
        .values({
          tenant_id: this.tenantId,
          mailbox,
          history_id: historyId,
          watch_expires_at: expiresAt,
        })
        .onConflict((conflict) =>
          conflict
            .columns(["tenant_id", "mailbox"])
            .doUpdateSet({ watch_expires_at: expiresAt, updated_at: sql<Date>`now()` }),
        )
        .execute(),
    );
  }
}

export class GmailSync {
  constructor(
    private readonly gmail: GmailApi,
    private readonly intake: EmailSink,
    private readonly cursors: CursorStore,
    private readonly kv: KeyValueStore,
    private readonly settings: { mailbox: string; replayWindowSeconds: number },
    private readonly log: FastifyBaseLogger,
  ) {}

  get #tenant(): string {
    return this.intake.tenantId;
  }

  async #cursor(): Promise<string | null> {
    return this.cursors.read(this.settings.mailbox);
  }

  async #lock(): Promise<() => Promise<void>> {
    const key = `gmail:sync:${this.#tenant}:${this.settings.mailbox}`;
    const token = randomUUID();
    if (!(await this.kv.setIfAbsent(key, token, LOCK_TTL_SECONDS))) {
      throw new MailboxBusyError("another sync of this mailbox is running");
    }
    return async () => {
      if ((await this.kv.get(key)) === token) await this.kv.delete(key);
    };
  }

  async #ingest(messageId: string, historyId: string): Promise<void> {
    const message = await this.gmail.getRawMessage(messageId);
    try {
      const parsed = await parseRawEmail(message.raw, {
        receivedAt: message.internalDate,
        providerThreadId: message.threadId,
        defaultRecipient: this.settings.mailbox,
      });
      const outcome = await this.intake.ingestEmail(parsed, {
        provider: "gmail",
        cursor: { mailbox: this.settings.mailbox, historyId },
      });
      this.log.info({ outcome: outcome.status }, "gmail message handled");
    } catch (error) {
      if (!(error instanceof MalformedEmailError)) throw error;
      // An email we can never store must not block the mailbox: log it and move on.
      this.log.warn({ reason: error.message }, "gmail message skipped as malformed");
    }
  }

  async #recover(historyId: string): Promise<void> {
    let pageToken: string | undefined;
    do {
      const page = await this.gmail.listRecentInbox(RECOVERY_QUERY, pageToken);
      for (const id of page.ids) await this.#ingest(id, historyId);
      pageToken = page.nextPageToken;
    } while (pageToken);
    await this.intake.advanceCursor(this.settings.mailbox, historyId);
  }

  async process(notification: Notification, now = new Date()): Promise<SyncOutcome> {
    if (notification.gmail.emailAddress.toLowerCase() !== this.settings.mailbox) {
      return "other_mailbox";
    }
    const ageSeconds = (now.getTime() - notification.publishTime.getTime()) / 1000;
    if (ageSeconds > this.settings.replayWindowSeconds) {
      // Authentic but old (a replay, or Pub/Sub retrying for too long). The cursor means the
      // next notification still picks up every message, so it is safe to drop.
      return "stale";
    }
    const processedKey = `gmail:pubsub:${this.#tenant}:${notification.pubsubMessageId}`;
    if (await this.kv.get(processedKey)) return "duplicate";

    const release = await this.#lock();
    try {
      const cursor = await this.#cursor();
      if (cursor === null) {
        await this.#recover(notification.gmail.historyId);
      } else {
        try {
          let pageToken: string | undefined;
          let latest = cursor;
          do {
            const page = await this.gmail.listHistory(cursor, pageToken);
            for (const added of page.added)
              await this.#ingest(added.messageId, added.historyRecordId);
            latest = page.historyId;
            pageToken = page.nextPageToken;
          } while (pageToken);
          await this.intake.advanceCursor(this.settings.mailbox, latest);
        } catch (error) {
          if (!(error instanceof HistoryGoneError)) throw error;
          this.log.warn("gmail history cursor too old; re-reading the recent inbox");
          await this.#recover(notification.gmail.historyId);
        }
      }
    } finally {
      await release();
    }
    await this.kv.set(processedKey, "1", PROCESSED_TTL_SECONDS);
    return "processed";
  }

  /** users.watch, renewed daily (a watch lasts 7 days); idempotent. */
  async renewWatch(topic: string): Promise<Date> {
    const watch = await this.gmail.watch(topic);
    await this.cursors.recordWatch(this.settings.mailbox, watch.historyId, watch.expiration);
    return watch.expiration;
  }
}
