// Gmail notifications to stored emails (SPEC-06 R06-9 steps 4 to 6).
//
// A notification carries only the mailbox and a history ID. The API lists the history from the
// last stored cursor, fetches each added message in raw form, and runs it through the same
// parser and intake as every other email. The cursor is stored in the same transaction as each
// email, so a missed or failed notification loses nothing: the next one lists from the cursor.
// Pub/Sub delivers at least once, so notifications are deduplicated by their Pub/Sub message ID,
// and emails, as always, by Message-ID.
//
// The mailbox is the one an admin connected (SPEC-28): `MailboxSource.current()` is read on
// every run, so a connect, reconnect or disconnect on any API replica takes effect at once. When
// Google refuses the stored sign-in, the source marks the connection `needs_reconnect` and the
// sync stops until an admin reconnects; the cursor then picks up everything that arrived.
import { randomUUID } from "node:crypto";

import type { FastifyBaseLogger } from "fastify";

import { sql } from "kysely";

import type { Database } from "../../../db/database.js";
import type { KeyValueStore } from "../../../kv/store.js";
import { MalformedEmailError, parseRawEmail } from "../../mime.js";
import type { IntakeService } from "../../service.js";
import type { ConnectedMailbox, MailboxSource } from "../../../mailbox/service.js";
import { HistoryGoneError } from "./client.js";
import type { Notification } from "./push.js";

const PROCESSED_TTL_SECONDS = 8 * 24 * 3600;
const LOCK_TTL_SECONDS = 120;
/** When the cursor is missing or too old, re-read this much of the inbox (dedupe makes it safe). */
const RECOVERY_QUERY = "newer_than:8d";

export class MailboxBusyError extends Error {
  override readonly name = "MailboxBusyError";
}

export type SyncOutcome =
  "processed" | "duplicate" | "stale" | "other_mailbox" | "not_connected" | "needs_reconnect";

/** Where emails go: the intake service (tests pass a fake). */
export type EmailSink = Pick<
  IntakeService,
  "tenantId" | "ingestEmail" | "advanceCursor" | "recordUnreadable"
>;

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
    private readonly mailboxes: MailboxSource,
    private readonly intake: EmailSink,
    private readonly cursors: CursorStore,
    private readonly kv: KeyValueStore,
    private readonly settings: { replayWindowSeconds: number },
    private readonly log: FastifyBaseLogger,
  ) {}

  get #tenant(): string {
    return this.intake.tenantId;
  }

  async #lock(mailbox: string): Promise<() => Promise<void>> {
    const key = `gmail:sync:${this.#tenant}:${mailbox}`;
    const token = randomUUID();
    if (!(await this.kv.setIfAbsent(key, token, LOCK_TTL_SECONDS))) {
      throw new MailboxBusyError("another sync of this mailbox is running");
    }
    return async () => {
      if ((await this.kv.get(key)) === token) await this.kv.delete(key);
    };
  }

  async #ingest(mailbox: ConnectedMailbox, messageId: string, historyId: string): Promise<void> {
    const message = await mailbox.gmail.getRawMessage(messageId);
    try {
      const parsed = await parseRawEmail(message.raw, {
        receivedAt: message.internalDate,
        providerThreadId: message.threadId,
        defaultRecipient: mailbox.address,
      });
      const outcome = await this.intake.ingestEmail(parsed, {
        provider: "gmail",
        cursor: { mailbox: mailbox.address, historyId },
      });
      this.log.info({ outcome: outcome.status }, "gmail message handled");
    } catch (error) {
      if (!(error instanceof MalformedEmailError)) throw error;
      // An email we can never store must not block the mailbox: log it, show it on the
      // activity board as not accepted (SPEC-29), and move on.
      this.log.warn({ reason: error.message }, "gmail message skipped as malformed");
      await this.intake.recordUnreadable();
    }
  }

  async #recover(mailbox: ConnectedMailbox, historyId: string): Promise<void> {
    let pageToken: string | undefined;
    do {
      const page = await mailbox.gmail.listRecentInbox(RECOVERY_QUERY, pageToken);
      for (const id of page.ids) await this.#ingest(mailbox, id, historyId);
      pageToken = page.nextPageToken;
    } while (pageToken);
    await this.intake.advanceCursor(mailbox.address, historyId);
  }

  async #sync(mailbox: ConnectedMailbox, notification: Notification): Promise<void> {
    const cursor = await this.cursors.read(mailbox.address);
    if (cursor === null) {
      await this.#recover(mailbox, notification.gmail.historyId);
      return;
    }
    try {
      let pageToken: string | undefined;
      let latest = cursor;
      do {
        const page = await mailbox.gmail.listHistory(cursor, pageToken);
        for (const added of page.added)
          await this.#ingest(mailbox, added.messageId, added.historyRecordId);
        latest = page.historyId;
        pageToken = page.nextPageToken;
      } while (pageToken);
      await this.intake.advanceCursor(mailbox.address, latest);
    } catch (error) {
      if (!(error instanceof HistoryGoneError)) throw error;
      this.log.warn("gmail history cursor too old; re-reading the recent inbox");
      await this.#recover(mailbox, notification.gmail.historyId);
    }
  }

  async process(notification: Notification, now = new Date()): Promise<SyncOutcome> {
    const mailbox = await this.mailboxes.current();
    if (!mailbox) return "not_connected";
    if (notification.gmail.emailAddress.toLowerCase() !== mailbox.address) {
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

    const release = await this.#lock(mailbox.address);
    try {
      await this.#sync(mailbox, notification);
    } catch (error) {
      // Nothing is lost by dropping the notification: the cursor did not move past it.
      if (await this.mailboxes.failed(mailbox, error)) return "needs_reconnect";
      throw error;
    } finally {
      await release();
    }
    await this.kv.set(processedKey, "1", PROCESSED_TTL_SECONDS);
    return "processed";
  }

  /** users.watch, renewed daily (a watch lasts 7 days); idempotent. Null with no mailbox. */
  async renewWatch(topic: string): Promise<Date | null> {
    const mailbox = await this.mailboxes.current();
    if (!mailbox) return null;
    try {
      const watch = await mailbox.gmail.watch(topic);
      await this.cursors.recordWatch(mailbox.address, watch.historyId, watch.expiration);
      return watch.expiration;
    } catch (error) {
      if (await this.mailboxes.failed(mailbox, error)) return null;
      throw error;
    }
  }
}
