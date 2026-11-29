// Background loops for Gmail: the daily watch renewal (push and pull modes) and, in pull mode,
// the Pub/Sub pull loop used on a laptop with no public URL (SPEC-06 R06-9 steps 1 and 2). Both
// act on whichever mailbox is connected at the time (SPEC-28), and idle while none is.
import type { FastifyBaseLogger } from "fastify";

import type { PubSubApi } from "./client.js";
import { decodeNotification } from "./push.js";
import type { GmailSync } from "./sync.js";

export interface GmailRuntimeOptions {
  sync: GmailSync;
  pubsub: PubSubApi | null;
  topic: string;
  subscription: string;
  pullIntervalSeconds: number;
  watchRenewHours: number;
  log: FastifyBaseLogger;
}

export class GmailRuntime {
  #stopped = false;
  #watchTimer: NodeJS.Timeout | null = null;
  #pullTimer: NodeJS.Timeout | null = null;
  #pulling: Promise<void> | null = null;

  constructor(private readonly options: GmailRuntimeOptions) {}

  start(): void {
    this.#stopped = false;
    void this.#renew();
    this.#watchTimer = setInterval(
      () => void this.#renew(),
      this.options.watchRenewHours * 3_600_000,
    );
    this.#watchTimer.unref();
    if (this.options.pubsub) this.#schedulePull(0);
  }

  async #renew(): Promise<void> {
    if (!this.options.topic) return;
    try {
      const expires = await this.options.sync.renewWatch(this.options.topic);
      if (expires) this.options.log.info({ expires: expires.toISOString() }, "gmail watch renewed");
      else this.options.log.info("no mailbox connected; gmail watch not renewed");
    } catch (error) {
      this.options.log.error({ err: error }, "gmail watch renewal failed; will retry");
    }
  }

  #schedulePull(delayMs: number): void {
    if (this.#stopped) return;
    this.#pullTimer = setTimeout(() => {
      this.#pulling = this.#pullOnce().finally(() => {
        this.#pulling = null;
      });
    }, delayMs);
    this.#pullTimer.unref();
  }

  async #pullOnce(): Promise<void> {
    const { pubsub, subscription, sync, log } = this.options;
    if (!pubsub) return;
    let received = 0;
    try {
      const messages = await pubsub.pull(subscription, 10);
      received = messages.length;
      const done: string[] = [];
      for (const message of messages) {
        let notification;
        try {
          notification = decodeNotification(message.messageId, message.publishTime, message.data);
        } catch {
          log.warn("pub/sub message is not a Gmail notification; acknowledged and dropped");
          done.push(message.ackId);
          continue;
        }
        try {
          await sync.process(notification);
          done.push(message.ackId);
        } catch (error) {
          // Not acknowledged: Pub/Sub redelivers it after the ack deadline.
          log.warn({ err: error }, "gmail notification failed; it will be redelivered");
        }
      }
      await pubsub.acknowledge(subscription, done);
    } catch (error) {
      log.error({ err: error }, "pub/sub pull failed");
    }
    this.#schedulePull(received > 0 ? 0 : this.options.pullIntervalSeconds * 1000);
  }

  async stop(): Promise<void> {
    this.#stopped = true;
    if (this.#watchTimer) clearInterval(this.#watchTimer);
    if (this.#pullTimer) clearTimeout(this.#pullTimer);
    await this.#pulling;
  }
}
