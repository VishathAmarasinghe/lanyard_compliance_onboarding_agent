// Case changes from Postgres LISTEN/NOTIFY, fanned out to every open SSE stream (SPEC-05).
//
// One dedicated connection per API process listens on `lanyard_case_changed`; the workflow
// notifies in the same transaction as the state change, so a notification is only ever sent for
// a committed change. When the connection drops, it reconnects with backoff and tells every
// subscriber to resynchronise, since notifications sent while it was away are lost.
import { EventEmitter } from "node:events";

import {
  ActivityChangedSchema,
  AgentRunChangedSchema,
  CaseChangedSchema,
  CaseChatChangedSchema,
  KnowledgeChatChangedSchema,
  RuleDraftChangedSchema,
  type CaseChanged,
} from "@lanyard/ts-common/contracts";
import type { FastifyBaseLogger } from "fastify";
import pg from "pg";
import type { z } from "zod";

export const CASE_CHANGED_CHANNEL = "lanyard_case_changed";
/** Activity board changes (SPEC-29), from the API itself and the workflow. */
export const ACTIVITY_CHANGED_CHANNEL = "lanyard_activity_changed";

export type CaseChangedEvent = z.output<typeof CaseChangedSchema>;

export type ActivityChangedEvent = z.output<typeof ActivityChangedSchema>;

/** The knowledge test agent's turns (SPEC-31): for the user who asked only. */
export const KNOWLEDGE_CHAT_CHANNEL = "lanyard_knowledge_chat";

export type KnowledgeChatChangedEvent = z.output<typeof KnowledgeChatChangedSchema>;

/** The case copilot's turns and cards (SPEC-35): for the user who asked only. */
export const CASE_CHAT_CHANNEL = "lanyard_case_chat";

export type CaseChatChangedEvent = z.output<typeof CaseChatChangedSchema>;

/** Parse a case chat NOTIFY payload; null when it does not match the contract. */
export function parseCaseChatNotification(
  payload: string | undefined,
): CaseChatChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = CaseChatChangedSchema.safeParse(JSON.parse(payload) as unknown);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

/** Rule drafts from a client's policy (SPEC-36): for the user who asked only. */
export const RULE_DRAFT_CHANNEL = "lanyard_rule_draft";

export type RuleDraftChangedEvent = z.output<typeof RuleDraftChangedSchema>;

/** Parse a rule draft NOTIFY payload; null when it does not match the contract. */
export function parseRuleDraftNotification(
  payload: string | undefined,
): RuleDraftChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = RuleDraftChangedSchema.safeParse(JSON.parse(payload) as unknown);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

/** The case agent's run trail (SPEC-33): for users who may open the case. */
export const AGENT_RUN_CHANNEL = "lanyard_agent_run_changed";

export type AgentRunChangedEvent = z.output<typeof AgentRunChangedSchema>;

/** Parse an agent run NOTIFY payload; null when it does not match the contract. */
export function parseAgentRunNotification(
  payload: string | undefined,
): AgentRunChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = AgentRunChangedSchema.safeParse(JSON.parse(payload) as unknown);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

export type StreamSignal =
  | { kind: "case_changed"; event: CaseChangedEvent }
  | { kind: "activity_changed"; event: ActivityChangedEvent }
  | { kind: "knowledge_chat_changed"; event: KnowledgeChatChangedEvent }
  | { kind: "case_chat_changed"; event: CaseChatChangedEvent }
  | { kind: "agent_run_changed"; event: AgentRunChangedEvent }
  | { kind: "rule_draft_changed"; event: RuleDraftChangedEvent }
  | { kind: "resync" };

export interface CaseChangeSource {
  subscribe(listener: (signal: StreamSignal) => void): () => void;
}

/** Parse a NOTIFY payload; null (and a warning) when it does not match the contract. */
export function parseNotification(payload: string | undefined): CaseChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = CaseChangedSchema.safeParse(JSON.parse(payload) as CaseChanged);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

/** Parse an activity NOTIFY payload; null when it does not match the contract. */
export function parseActivityNotification(
  payload: string | undefined,
): ActivityChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = ActivityChangedSchema.safeParse(JSON.parse(payload) as unknown);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

/** Parse a knowledge chat NOTIFY payload; null when it does not match the contract. */
export function parseKnowledgeChatNotification(
  payload: string | undefined,
): KnowledgeChatChangedEvent | null {
  if (!payload) return null;
  try {
    const parsed = KnowledgeChatChangedSchema.safeParse(JSON.parse(payload) as unknown);
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

export class CaseChangeHub implements CaseChangeSource {
  readonly #emitter = new EventEmitter();

  constructor() {
    // Each open stream is one listener; the default limit of 10 is far too low.
    this.#emitter.setMaxListeners(0);
  }

  subscribe(listener: (signal: StreamSignal) => void): () => void {
    this.#emitter.on("signal", listener);
    return () => this.#emitter.off("signal", listener);
  }

  publish(signal: StreamSignal): void {
    this.#emitter.emit("signal", signal);
  }

  get subscribers(): number {
    return this.#emitter.listenerCount("signal");
  }
}

export class PostgresCaseListener {
  #client: pg.Client | null = null;
  #stopped = false;
  #attempt = 0;
  #timer: NodeJS.Timeout | null = null;

  constructor(
    private readonly connection: pg.ClientConfig,
    private readonly hub: CaseChangeHub,
    private readonly log: FastifyBaseLogger,
  ) {}

  async start(): Promise<void> {
    this.#stopped = false;
    await this.#connect();
  }

  async #connect(): Promise<void> {
    if (this.#stopped) return;
    const client = new pg.Client({ ...this.connection, application_name: "lanyard-api-listen" });
    client.on("notification", (message) => {
      if (message.channel === ACTIVITY_CHANGED_CHANNEL) {
        const event = parseActivityNotification(message.payload);
        if (event) this.hub.publish({ kind: "activity_changed", event });
        else this.log.warn("activity notification did not match the ActivityChanged contract");
        return;
      }
      if (message.channel === KNOWLEDGE_CHAT_CHANNEL) {
        const event = parseKnowledgeChatNotification(message.payload);
        if (event) this.hub.publish({ kind: "knowledge_chat_changed", event });
        else this.log.warn("knowledge chat notification did not match its contract");
        return;
      }
      if (message.channel === CASE_CHAT_CHANNEL) {
        const event = parseCaseChatNotification(message.payload);
        if (event) this.hub.publish({ kind: "case_chat_changed", event });
        else this.log.warn("case chat notification did not match its contract");
        return;
      }
      if (message.channel === RULE_DRAFT_CHANNEL) {
        const event = parseRuleDraftNotification(message.payload);
        if (event) this.hub.publish({ kind: "rule_draft_changed", event });
        else this.log.warn("rule draft notification did not match its contract");
        return;
      }
      if (message.channel === AGENT_RUN_CHANNEL) {
        const event = parseAgentRunNotification(message.payload);
        if (event) this.hub.publish({ kind: "agent_run_changed", event });
        else this.log.warn("agent run notification did not match its contract");
        return;
      }
      if (message.channel !== CASE_CHANGED_CHANNEL) return;
      const event = parseNotification(message.payload);
      if (event) this.hub.publish({ kind: "case_changed", event });
      else this.log.warn("case notification did not match the CaseChanged contract");
    });
    client.on("error", (error) => {
      this.log.warn({ err: error }, "case listener connection failed; reconnecting");
      this.#scheduleReconnect(client);
    });
    client.on("end", () => this.#scheduleReconnect(client));
    try {
      await client.connect();
      await client.query(`LISTEN ${CASE_CHANGED_CHANNEL}`);
      await client.query(`LISTEN ${ACTIVITY_CHANGED_CHANNEL}`);
      await client.query(`LISTEN ${KNOWLEDGE_CHAT_CHANNEL}`);
      await client.query(`LISTEN ${CASE_CHAT_CHANNEL}`);
      await client.query(`LISTEN ${AGENT_RUN_CHANNEL}`);
      await client.query(`LISTEN ${RULE_DRAFT_CHANNEL}`);
      this.#client = client;
      if (this.#attempt > 0) this.hub.publish({ kind: "resync" });
      this.#attempt = 0;
      this.log.info("listening for case changes");
    } catch (error) {
      this.log.warn({ err: error }, "case listener could not connect; retrying");
      this.#scheduleReconnect(client);
    }
  }

  #scheduleReconnect(client: pg.Client): void {
    if (this.#stopped || this.#timer) return;
    if (this.#client === client) this.#client = null;
    client.removeAllListeners("notification");
    client.end().catch(() => undefined);
    this.#attempt += 1;
    const delay = Math.min(250 * 2 ** this.#attempt, 15_000);
    this.#timer = setTimeout(() => {
      this.#timer = null;
      void this.#connect();
    }, delay);
    this.#timer.unref();
  }

  get connected(): boolean {
    return this.#client !== null;
  }

  async stop(): Promise<void> {
    this.#stopped = true;
    if (this.#timer) clearTimeout(this.#timer);
    this.#timer = null;
    const client = this.#client;
    this.#client = null;
    if (client) {
      client.removeAllListeners();
      client.on("error", () => undefined);
      await client.end().catch(() => undefined);
    }
  }
}
