// A narrow key-value interface over Valkey: rate limits, idempotency records and dedupe markers.
// Code depends on `KeyValueStore`, so tests run against `MemoryStore` without a server.
import { Valkey } from "iovalkey";

import type { Config } from "../config.js";

export interface Counter {
  count: number;
  ttlSeconds: number;
}

export interface KeyValueStore {
  get(key: string): Promise<string | null>;
  /** Set only when the key is missing; true when this call set it. */
  setIfAbsent(key: string, value: string, ttlSeconds: number): Promise<boolean>;
  set(key: string, value: string, ttlSeconds: number): Promise<void>;
  /** Increment a counter; the first increment starts its expiry window. */
  increment(key: string, windowSeconds: number): Promise<Counter>;
  delete(key: string): Promise<void>;
  ping(): Promise<void>;
  close(): Promise<void>;
}

export class ValkeyStore implements KeyValueStore {
  readonly #client: Valkey;

  constructor(client: Valkey) {
    this.#client = client;
  }

  static connect(config: Config["valkey"]): ValkeyStore {
    return new ValkeyStore(
      new Valkey({
        host: config.host,
        port: config.port,
        username: config.username,
        password: config.password,
        connectionName: "lanyard-api",
        maxRetriesPerRequest: 2,
        enableOfflineQueue: true,
        connectTimeout: 5_000,
        lazyConnect: false,
        // The ready check runs INFO, which the service ACL does not allow.
        enableReadyCheck: false,
      }),
    );
  }

  async get(key: string): Promise<string | null> {
    return this.#client.get(key);
  }

  async setIfAbsent(key: string, value: string, ttlSeconds: number): Promise<boolean> {
    return (await this.#client.set(key, value, "EX", ttlSeconds, "NX")) === "OK";
  }

  async set(key: string, value: string, ttlSeconds: number): Promise<void> {
    await this.#client.set(key, value, "EX", ttlSeconds);
  }

  async increment(key: string, windowSeconds: number): Promise<Counter> {
    const results = await this.#client
      .multi()
      .incr(key)
      .expire(key, windowSeconds, "NX")
      .ttl(key)
      .exec();
    if (!results) throw new Error("valkey transaction aborted");
    const [incr, , ttl] = results;
    if (incr?.[0] || ttl?.[0]) throw incr?.[0] ?? ttl?.[0];
    return { count: Number(incr?.[1]), ttlSeconds: Math.max(Number(ttl?.[1]), 0) };
  }

  async delete(key: string): Promise<void> {
    await this.#client.del(key);
  }

  async ping(): Promise<void> {
    const answer = await this.#client.ping();
    if (answer !== "PONG") throw new Error("valkey did not answer PONG");
  }

  async close(): Promise<void> {
    await this.#client.quit();
  }
}

/** An in-process store with the same semantics, for tests and local tools. */
export class MemoryStore implements KeyValueStore {
  readonly #entries = new Map<string, { value: string; expiresAt: number }>();

  constructor(private readonly now: () => number = Date.now) {}

  #live(key: string): { value: string; expiresAt: number } | undefined {
    const entry = this.#entries.get(key);
    if (entry && entry.expiresAt <= this.now()) {
      this.#entries.delete(key);
      return undefined;
    }
    return entry;
  }

  async get(key: string): Promise<string | null> {
    return this.#live(key)?.value ?? null;
  }

  async setIfAbsent(key: string, value: string, ttlSeconds: number): Promise<boolean> {
    if (this.#live(key)) return false;
    this.#entries.set(key, { value, expiresAt: this.now() + ttlSeconds * 1000 });
    return true;
  }

  async set(key: string, value: string, ttlSeconds: number): Promise<void> {
    this.#entries.set(key, { value, expiresAt: this.now() + ttlSeconds * 1000 });
  }

  async increment(key: string, windowSeconds: number): Promise<Counter> {
    const entry = this.#live(key);
    const expiresAt = entry?.expiresAt ?? this.now() + windowSeconds * 1000;
    const count = Number(entry?.value ?? 0) + 1;
    this.#entries.set(key, { value: String(count), expiresAt });
    return { count, ttlSeconds: Math.ceil((expiresAt - this.now()) / 1000) };
  }

  async delete(key: string): Promise<void> {
    this.#entries.delete(key);
  }

  async ping(): Promise<void> {}

  async close(): Promise<void> {
    this.#entries.clear();
  }
}
