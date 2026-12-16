// Ask a worker a question and wait for the answer (ADR-0040): the admin test search and MCP
// tool discovery. Everything else the API sends goes through its outbox and the relay.
//
// Requests go to an `rpc.*` queue through the `lanyard` exchange, with `replyTo` set to
// RabbitMQ's direct reply-to pseudo-queue, a correlation ID, the tenant in a header and an
// expiration equal to the timeout, so a request nobody took in time is dropped by the broker.
// One connection and one channel are shared; they are opened on first use and again after a
// failure. Replies are JSON; a worker's error reply becomes a problem response.
import { currentTraceparent } from "@lanyard/ts-common/telemetry";
import { randomUUID } from "node:crypto";

import amqp, { type Channel, type ChannelModel, type ConsumeMessage } from "amqplib";
import type { z } from "zod";

import type { Config } from "../config.js";
import { HttpProblem } from "../http/problem.js";

export const REPLY_TO = "amq.rabbitmq.reply-to";
const EXCHANGE = "lanyard";

/** Per request: how long to wait for the worker (default `API_RPC_TIMEOUT_MS`). */
export interface RequestOptions {
  timeoutMs?: number;
}

export interface RpcClient {
  request<S extends z.ZodType>(
    queue: string,
    tenantId: string,
    body: unknown,
    schema: S,
    options?: RequestOptions,
  ): Promise<z.output<S>>;
  close(): Promise<void>;
}

interface Pending {
  resolve(message: ConsumeMessage): void;
  reject(error: Error): void;
  timer: NodeJS.Timeout;
}

interface ErrorReply {
  error?: string;
  detail?: string;
}

export class AmqpRpcClient implements RpcClient {
  readonly #config: Config["rabbitmq"];
  readonly #pending = new Map<string, Pending>();
  #opening: Promise<Channel> | null = null;
  #connection: ChannelModel | null = null;

  constructor(config: Config["rabbitmq"]) {
    this.#config = config;
  }

  #url(): string {
    const { host, port, vhost, username, password } = this.#config;
    const user = encodeURIComponent(username);
    const secret = encodeURIComponent(password ?? "");
    return `amqp://${user}:${secret}@${host}:${port}/${encodeURIComponent(vhost)}?heartbeat=30`;
  }

  #fail(error: Error): void {
    this.#opening = null;
    this.#connection = null;
    for (const [id, pending] of this.#pending) {
      clearTimeout(pending.timer);
      pending.reject(error);
      this.#pending.delete(id);
    }
  }

  async #channel(): Promise<Channel> {
    if (this.#opening) return this.#opening;
    this.#opening = (async () => {
      const connection = await amqp.connect(this.#url(), { timeout: 5000 });
      connection.on("error", () => undefined); // "close" follows and handles it
      connection.on("close", () => this.#fail(new Error("broker connection closed")));
      const channel = await connection.createChannel();
      channel.on("error", () => undefined);
      channel.on("close", () => this.#fail(new Error("broker channel closed")));
      // Consume the reply pseudo-queue before publishing on the same channel (RabbitMQ rule).
      await channel.consume(REPLY_TO, (message) => this.#onReply(message), { noAck: true });
      this.#connection = connection;
      return channel;
    })();
    try {
      return await this.#opening;
    } catch (error) {
      this.#opening = null;
      throw error;
    }
  }

  #onReply(message: ConsumeMessage | null): void {
    if (!message) return;
    const id = String(message.properties.correlationId ?? "");
    const pending = this.#pending.get(id);
    if (!pending) return; // a late answer to a request that already timed out
    this.#pending.delete(id);
    clearTimeout(pending.timer);
    pending.resolve(message);
  }

  async request<S extends z.ZodType>(
    queue: string,
    tenantId: string,
    body: unknown,
    schema: S,
    options: RequestOptions = {},
  ): Promise<z.output<S>> {
    if (!this.#config.password) {
      throw new HttpProblem(503, "Worker requests are not configured on this server.");
    }
    let channel: Channel;
    try {
      channel = await this.#channel();
    } catch {
      throw new HttpProblem(503, "The message broker is not reachable; try again shortly.");
    }
    const id = randomUUID();
    const timeout = options.timeoutMs ?? this.#config.rpcTimeoutMs;
    const reply = new Promise<ConsumeMessage>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.#pending.delete(id);
        reject(new HttpProblem(504, "The worker did not answer in time; try again."));
      }, timeout);
      this.#pending.set(id, { resolve, reject, timer });
    });
    const traceparent = currentTraceparent();
    channel.publish(EXCHANGE, queue, Buffer.from(JSON.stringify(body)), {
      replyTo: REPLY_TO,
      correlationId: id,
      contentType: "application/json",
      expiration: String(timeout),
      persistent: false,
      headers: {
        "x-tenant-id": tenantId,
        // The worker continues this request's trace (SPEC-21).
        ...(traceparent ? { traceparent } : {}),
      },
      // RabbitMQ checks user_id against this connection's user, so a worker can trust it: only
      // the API may switch a policy version on or off (rpc.knowledge `activate`).
      userId: this.#config.username,
    });
    let message: ConsumeMessage;
    try {
      message = await reply;
    } catch (error) {
      if (error instanceof HttpProblem) throw error;
      throw new HttpProblem(503, "The message broker connection was lost; try again.");
    }
    const status = String(message.properties.headers?.["x-rpc-status"] ?? "ok");
    let parsed: unknown;
    try {
      parsed = JSON.parse(message.content.toString("utf8"));
    } catch {
      throw new HttpProblem(502, "The worker answered with something that is not JSON.");
    }
    if (status !== "ok") {
      const failure = parsed as ErrorReply;
      const detail = typeof failure.detail === "string" ? failure.detail.slice(0, 300) : "";
      if (failure.error === "bad_request") throw new HttpProblem(422, detail || "Not possible.");
      if (failure.error === "timeout") throw new HttpProblem(504, "The worker ran out of time.");
      throw new HttpProblem(502, "The worker could not answer the request.");
    }
    const result = schema.safeParse(parsed);
    if (!result.success)
      throw new HttpProblem(502, "The worker's answer did not match the contract.");
    return result.data;
  }

  async close(): Promise<void> {
    const connection = this.#connection;
    this.#fail(new Error("closing"));
    if (connection) await connection.close().catch(() => undefined);
  }
}

/** For tests: answers from a function instead of a broker. */
export class FakeRpcClient implements RpcClient {
  readonly calls: { queue: string; tenantId: string; body: unknown }[] = [];

  constructor(private readonly answer: (queue: string, body: unknown) => unknown) {}

  async request<S extends z.ZodType>(
    queue: string,
    tenantId: string,
    body: unknown,
    schema: S,
    _options: RequestOptions = {},
  ): Promise<z.output<S>> {
    this.calls.push({ queue, tenantId, body });
    const value = this.answer(queue, body);
    if (value instanceof HttpProblem) throw value;
    return schema.parse(value);
  }

  async close(): Promise<void> {}
}
