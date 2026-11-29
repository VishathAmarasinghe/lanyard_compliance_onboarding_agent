import type { FastifyBaseLogger } from "fastify";
import { describe, expect, it } from "vitest";

import { MemoryStore } from "../../../kv/store.js";
import type { ConnectedMailbox, MailboxSource } from "../../../mailbox/service.js";
import { buildEmail } from "../../../testing/mime.js";
import type { EmailOrigin, ParsedEmail } from "../../types.js";
import { HistoryGoneError, type GmailApi, type HistoryPage, type RawMessage } from "./client.js";
import type { Notification } from "./push.js";
import { GmailSync, MailboxBusyError, type CursorStore, type EmailSink } from "./sync.js";

const MAILBOX = "compliance@example.test";
const log = { info() {}, warn() {}, error() {} } as unknown as FastifyBaseLogger;

class FakeGmail implements GmailApi {
  readonly fetched: string[] = [];
  readonly messages = new Map<string, { historyId: number; raw: Buffer }>();
  current = 100;
  gone = false;
  refused = false;

  deliver(id: string): void {
    this.current += 1;
    this.messages.set(id, {
      historyId: this.current,
      raw: buildEmail({ messageId: `<${id}@example.test>` }),
    });
  }

  async stop() {}

  async profile() {
    return { emailAddress: MAILBOX, historyId: String(this.current) };
  }

  async watch() {
    if (this.refused) throw new Error("invalid_grant: Token has been expired or revoked.");
    return { historyId: String(this.current), expiration: new Date(Date.now() + 7 * 86_400_000) };
  }

  async listHistory(start: string): Promise<HistoryPage> {
    if (this.refused) throw new Error("invalid_grant: Token has been expired or revoked.");
    if (this.gone) throw new HistoryGoneError("gone");
    const added = [...this.messages.entries()]
      .filter(([, message]) => message.historyId > Number(start))
      .map(([messageId, message]) => ({ messageId, historyRecordId: String(message.historyId) }));
    return { historyId: String(this.current), added };
  }

  async getRawMessage(id: string): Promise<RawMessage> {
    this.fetched.push(id);
    const message = this.messages.get(id);
    if (!message) throw new Error("no such message");
    return {
      id,
      threadId: `t-${id}`,
      raw: message.raw,
      historyId: String(message.historyId),
      internalDate: new Date(),
    };
  }

  async listRecentInbox() {
    return { ids: [...this.messages.keys()] };
  }
}

class FakeSink implements EmailSink {
  readonly tenantId = "talentbridge";
  readonly stored = new Map<string, ParsedEmail>();
  cursor: string | null = null;

  async ingestEmail(email: ParsedEmail, origin?: EmailOrigin) {
    if (origin?.cursor) this.cursor = origin.cursor.historyId;
    if (this.stored.has(email.messageId)) return { status: "duplicate" as const, emailId: "x" };
    this.stored.set(email.messageId, email);
    return { status: "accepted" as const, emailId: "e", uploadId: "u", scanned: 0, rejected: 0 };
  }

  async advanceCursor(_mailbox: string, historyId: string) {
    if (this.cursor === null || Number(historyId) > Number(this.cursor)) this.cursor = historyId;
  }

  unreadable = 0;

  async recordUnreadable() {
    this.unreadable += 1;
  }
}

/** The connected mailbox, as the mailbox service hands it out; `connected = false` for none. */
class FakeSource implements MailboxSource {
  connected = true;
  readonly needsReconnect: string[] = [];

  constructor(private readonly gmail: FakeGmail) {}

  async current(): Promise<ConnectedMailbox | null> {
    if (!this.connected) return null;
    return { id: "mb-1", address: MAILBOX, canSend: true, gmail: this.gmail };
  }

  async failed(mailbox: ConnectedMailbox, error: unknown) {
    if (!(error instanceof Error) || !error.message.includes("invalid_grant")) return false;
    this.needsReconnect.push(mailbox.id);
    this.connected = false;
    return true;
  }
}

function setup(cursor: string | null = "100") {
  const gmail = new FakeGmail();
  const source = new FakeSource(gmail);
  const sink = new FakeSink();
  sink.cursor = cursor;
  const cursors: CursorStore = {
    read: async () => sink.cursor,
    recordWatch: async (_mailbox, historyId) => {
      sink.cursor ??= historyId;
    },
  };
  const kv = new MemoryStore();
  const sync = new GmailSync(source, sink, cursors, kv, { replayWindowSeconds: 3600 }, log);
  return { gmail, sink, sync, kv, source };
}

const note = (id: string, historyId: number): Notification => ({
  pubsubMessageId: id,
  publishTime: new Date(),
  gmail: { emailAddress: MAILBOX, historyId: String(historyId) },
});

describe("GmailSync", () => {
  it("fetches and stores an email once when Pub/Sub delivers its notification twice", async () => {
    const { gmail, sink, sync } = setup();
    gmail.deliver("a");
    expect(await sync.process(note("n1", gmail.current))).toBe("processed");
    expect(await sync.process(note("n1", gmail.current))).toBe("duplicate");
    expect(gmail.fetched).toEqual(["a"]);
    expect(sink.stored.size).toBe(1);
    expect(sink.cursor).toBe(String(gmail.current));
  });

  it("loses nothing when a notification is missed: the next one lists from the cursor", async () => {
    const { gmail, sink, sync } = setup();
    gmail.deliver("a"); // its notification never arrives
    gmail.deliver("b");
    await sync.process(note("n2", gmail.current));
    expect([...sink.stored.keys()].sort()).toEqual(["<a@example.test>", "<b@example.test>"]);
  });

  it("re-reads the recent inbox when the cursor is too old or missing", async () => {
    const { gmail, sink, sync } = setup();
    gmail.deliver("a");
    gmail.gone = true;
    await sync.process(note("n3", gmail.current));
    expect(sink.stored.size).toBe(1);

    const fresh = setup(null);
    fresh.gmail.deliver("z");
    await fresh.sync.process(note("n4", fresh.gmail.current));
    expect(fresh.sink.stored.size).toBe(1);
    expect(fresh.sink.cursor).toBe(String(fresh.gmail.current));
  });

  it("records an email it cannot parse on the activity board and moves on (SPEC-29)", async () => {
    const { gmail, sink, sync } = setup();
    gmail.current += 1;
    gmail.messages.set("broken", {
      historyId: gmail.current,
      raw: Buffer.from("Subject: no sender or recipient\r\n\r\nbody\r\n"),
    });
    gmail.deliver("b");
    await sync.process(note("n9", gmail.current));
    expect(sink.unreadable).toBe(1);
    expect([...sink.stored.keys()]).toEqual(["<b@example.test>"]);
  });

  it("drops stale and foreign notifications without fetching", async () => {
    const { gmail, sync } = setup();
    gmail.deliver("a");
    const old = { ...note("n5", gmail.current), publishTime: new Date(Date.now() - 2 * 3_600_000) };
    expect(await sync.process(old)).toBe("stale");
    expect(
      await sync.process({
        ...note("n6", 1),
        gmail: { emailAddress: "other@example.test", historyId: "1" },
      }),
    ).toBe("other_mailbox");
    expect(gmail.fetched).toEqual([]);
  });

  it("reports a busy mailbox so the notification is retried, not lost", async () => {
    const { sync, kv } = setup();
    await kv.setIfAbsent(`gmail:sync:talentbridge:${MAILBOX}`, "other-holder", 60);
    await expect(sync.process(note("n7", 101))).rejects.toBeInstanceOf(MailboxBusyError);
  });

  it("starts the cursor from the first watch and never moves it on renewal", async () => {
    const { gmail, sink, sync } = setup(null);
    await sync.renewWatch("projects/p/topics/t");
    expect(sink.cursor).toBe("100");
    gmail.current = 500;
    await sync.renewWatch("projects/p/topics/t");
    expect(sink.cursor).toBe("100");
  });

  it("waits quietly while no mailbox is connected", async () => {
    const { gmail, sync, source } = setup();
    source.connected = false;
    gmail.deliver("a");
    expect(await sync.process(note("n8", gmail.current))).toBe("not_connected");
    expect(await sync.renewWatch("projects/p/topics/t")).toBeNull();
    expect(gmail.fetched).toEqual([]);
  });

  it("flags the mailbox for reconnecting when Google refuses the token, and loses nothing", async () => {
    const { gmail, sink, sync, source } = setup();
    gmail.deliver("a");
    gmail.refused = true;
    expect(await sync.process(note("n9", gmail.current))).toBe("needs_reconnect");
    expect(source.needsReconnect).toEqual(["mb-1"]);
    expect(sink.cursor).toBe("100");

    // Reconnected: the same notification is not marked processed, and the cursor catches up.
    gmail.refused = false;
    source.connected = true;
    expect(await sync.process(note("n9", gmail.current))).toBe("processed");
    expect(sink.stored.size).toBe(1);
  });

  it("passes other Gmail failures up, so the notification is retried", async () => {
    const { sync, gmail } = setup();
    gmail.deliver("a");
    gmail.listHistory = async () => {
      throw new Error("socket hang up");
    };
    await expect(sync.process(note("n10", gmail.current))).rejects.toThrow("socket hang up");
  });
});
