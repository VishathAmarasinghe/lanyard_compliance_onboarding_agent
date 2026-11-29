// The agency's mailbox, connected from Settings → Email (SPEC-28, ADR-0045).
//
// An admin starts the Google OAuth flow; the callback stores the mailbox with its refresh token
// sealed (crypto.ts), starts the Gmail watch, and from then on the Gmail sync reads mail through
// `current()`. When Google refuses the stored sign-in (`invalid_grant`), the connection moves to
// `needs_reconnect` and intake waits; reconnecting resumes from the stored history cursor, so no
// email is lost. Every change is audited in the transaction that makes it (ADR-0039).
//
// Never logged: the refresh token, the authorisation code, the PKCE verifier, the `state`.
import { randomBytes } from "node:crypto";

import {
  MailboxConnectionViewSchema,
  type EmailIntakeMode,
  type MailboxStatus,
} from "@lanyard/ts-common/contracts";
import type { FastifyBaseLogger } from "fastify";
import type { AuthClient } from "google-auth-library";
import { sql } from "kysely";

import { audit } from "../audit/log.js";
import type { AuthContext } from "../auth/service.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { uuidv7 } from "../ids.js";
import type { GmailApi } from "../intake/adapters/gmail/client.js";
import type { CursorStore } from "../intake/adapters/gmail/sync.js";
import type { KeyValueStore } from "../kv/store.js";
import { SealedTokenError, type TokenSealer } from "./crypto.js";
import {
  isInvalidGrant,
  SCOPE_GMAIL_READONLY,
  SCOPE_GMAIL_SEND,
  type MailboxOAuth,
} from "./google.js";

/** The outcome the callback reports to the Email page (`/admin/email?mailbox=<outcome>`). */
export type ConnectOutcome =
  "connected" | "denied" | "invalid_state" | "missing_read_scope" | "no_refresh_token" | "failed";

/** A mailbox the Gmail sync may read now. */
export interface ConnectedMailbox {
  id: string;
  address: string;
  canSend: boolean;
  gmail: GmailApi;
}

/** Where the Gmail sync gets its mailbox (tests pass a fake). */
export interface MailboxSource {
  /** The connected mailbox, or null when none is connected or it needs reconnecting. */
  current(): Promise<ConnectedMailbox | null>;
  /** Report a failed Gmail call; true when it means the mailbox must be reconnected. */
  failed(mailbox: ConnectedMailbox, error: unknown): Promise<boolean>;
}

/** What `GET /admin/mailbox` returns, with every default filled in. */
export type MailboxView = ReturnType<typeof MailboxConnectionViewSchema.parse>;

export interface MailboxServiceOptions {
  tenantId: string;
  intakeMode: EmailIntakeMode;
  /** The Pub/Sub topic Gmail publishes to; empty means no watch (the test mode). */
  topic: string;
  stateTtlSeconds: number;
}

/** Google's OAuth client and the token key; null when sign-in with Google is not set up. */
export interface MailboxGoogle {
  oauth: MailboxOAuth;
  sealer: TokenSealer;
}

interface StartedFlow {
  tenantId: string;
  userId: string;
  sessionId: string;
  verifier: string;
}

type ConnectionRow = {
  id: string;
  email_address: string;
  status: string;
  scopes: string[];
  refresh_token_sealed: string | null;
  connected_at: Date | string;
  connected_by_name: string | null;
  last_checked_at: Date | string | null;
  last_error: string | null;
  updated_at: Date | string;
};

const NEEDS_RECONNECT_REASON =
  "Google no longer accepts Lanyard's access to this mailbox. Reconnect it to resume email.";
const stateKey = (state: string) => `mailbox:oauth:${state}`;
const usedKey = (state: string) => `mailbox:oauth:used:${state}`;
const STATE = /^[A-Za-z0-9_-]{43}$/;

const iso = (value: Date | string | null | undefined): string | null =>
  value == null ? null : new Date(value).toISOString();

async function liveRow(trx: Tx): Promise<ConnectionRow | undefined> {
  return trx
    .selectFrom("mailbox_connections as m")
    .leftJoin("users as u", "u.id", "m.connected_by")
    .select([
      "m.id",
      "m.email_address",
      "m.status",
      "m.scopes",
      "m.refresh_token_sealed",
      "m.connected_at",
      "u.display_name as connected_by_name",
      "m.last_checked_at",
      "m.last_error",
      "m.updated_at",
    ])
    .where("m.status", "<>", "disconnected")
    .executeTakeFirst() as Promise<ConnectionRow | undefined>;
}

export class MailboxService implements MailboxSource {
  #cached: { id: string; sealed: string; mailbox: ConnectedMailbox } | null = null;

  constructor(
    private readonly db: Database,
    private readonly kv: KeyValueStore,
    private readonly cursors: CursorStore,
    private readonly google: MailboxGoogle | null,
    private readonly gmailFor: (auth: AuthClient) => GmailApi,
    private readonly options: MailboxServiceOptions,
    private readonly log: FastifyBaseLogger,
  ) {}

  get #scope() {
    return { tenantId: this.options.tenantId };
  }

  #requireGoogle(): MailboxGoogle {
    if (!this.google) {
      throw new HttpProblem(409, "Sign-in with Google is not set up on this server.");
    }
    return this.google;
  }

  #open(row: { id: string; refresh_token_sealed: string | null }): string {
    if (!row.refresh_token_sealed) throw new SealedTokenError("the connection holds no token");
    return this.#requireGoogle().sealer.open(row.refresh_token_sealed, {
      tenantId: this.options.tenantId,
      connectionId: row.id,
    });
  }

  #gmail(refreshToken: string): GmailApi {
    return this.gmailFor(this.#requireGoogle().oauth.client(refreshToken));
  }

  // ------------------------------------------------------------------------------- the page

  async view(): Promise<MailboxView> {
    const row = await this.db.transaction(this.#scope, liveRow);
    const base = {
      intake_mode: this.options.intakeMode,
      oauth_configured: this.google !== null,
    };
    if (!row) return MailboxConnectionViewSchema.parse({ status: "not_connected", ...base });
    const cursor = await this.db.transaction(this.#scope, (trx) =>
      trx
        .selectFrom("mailbox_cursors")
        .select("watch_expires_at")
        .where("mailbox", "=", row.email_address)
        .executeTakeFirst(),
    );
    return MailboxConnectionViewSchema.parse({
      status: row.status as MailboxStatus,
      email_address: row.email_address,
      can_read: row.scopes.includes(SCOPE_GMAIL_READONLY),
      can_send: row.scopes.includes(SCOPE_GMAIL_SEND),
      connected_at: iso(row.connected_at),
      connected_by: row.connected_by_name,
      last_checked_at: iso(row.last_checked_at),
      last_error: row.last_error,
      watch_expires_at: iso(cursor?.watch_expires_at as Date | string | null | undefined),
      ...base,
    });
  }

  // ------------------------------------------------------------------------------- connect

  /** Step 1: a single-use `state` bound to this admin's session, and Google's URL. */
  async start(auth: AuthContext): Promise<string> {
    const google = this.#requireGoogle();
    const state = randomBytes(32).toString("base64url");
    const { verifier, challenge } = await google.oauth.pkce();
    const flow: StartedFlow = {
      tenantId: auth.tenantId,
      userId: auth.userId,
      sessionId: auth.sessionId,
      verifier,
    };
    await this.kv.set(stateKey(state), JSON.stringify(flow), this.options.stateTtlSeconds);
    return google.oauth.authorizeUrl({ state, codeChallenge: challenge });
  }

  /** Step 2, Google's redirect: check the state, exchange the code, store, watch. */
  async complete(
    auth: AuthContext,
    query: { state?: string; code?: string; error?: string },
  ): Promise<ConnectOutcome> {
    const google = this.#requireGoogle();
    const flow = await this.#consumeState(auth, query.state);
    if (!flow) return "invalid_state";
    if (query.error) return "denied";
    if (!query.code) return "invalid_state";

    let tokens;
    try {
      tokens = await google.oauth.exchange(query.code, flow.verifier);
    } catch (error) {
      this.log.warn({ err: errorName(error) }, "mailbox code exchange failed");
      return "failed";
    }
    if (!tokens.scopes.includes(SCOPE_GMAIL_READONLY)) return "missing_read_scope";
    if (!tokens.refreshToken) return "no_refresh_token";

    const gmail = this.#gmail(tokens.refreshToken);
    let address: string;
    try {
      address = (await gmail.profile()).emailAddress.toLowerCase();
    } catch (error) {
      this.log.warn({ err: errorName(error) }, "mailbox profile lookup failed");
      return "failed";
    }

    const id = uuidv7();
    const sealed = google.sealer.seal(tokens.refreshToken, {
      tenantId: this.options.tenantId,
      connectionId: id,
    });
    const canSend = tokens.scopes.includes(SCOPE_GMAIL_SEND);
    await this.db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, async (trx) => {
      // Replacing a connection never revokes the old token at Google: for the same account that
      // would revoke the grant the new token belongs to.
      const previous = await liveRow(trx);
      if (previous) {
        await trx
          .updateTable("mailbox_connections")
          .set({
            status: "disconnected",
            refresh_token_sealed: null,
            disconnected_at: sql<Date>`now()`,
            updated_at: sql<Date>`now()`,
          })
          .where("id", "=", previous.id)
          .execute();
      }
      await trx
        .insertInto("mailbox_connections")
        .values({
          id,
          tenant_id: auth.tenantId,
          provider: "gmail",
          email_address: address,
          status: "connected",
          scopes: tokens.scopes,
          refresh_token_sealed: sealed,
          connected_by: auth.userId,
          last_checked_at: sql<Date>`now()`,
        })
        .execute();
      await audit(trx, {
        tenantId: auth.tenantId,
        actor: auth.userId,
        action: previous ? "mailbox.reconnected" : "mailbox.connected",
        target: `mailbox:${id}`,
        details: {
          provider: "gmail",
          can_send: canSend,
          replaced: previous?.id ?? null,
          same_address: previous ? previous.email_address === address : null,
        },
      });
    });
    this.#cached = null;
    await this.#watch(gmail, address);
    this.log.info({ can_send: canSend }, "mailbox connected");
    return "connected";
  }

  async #consumeState(auth: AuthContext, state: string | undefined): Promise<StartedFlow | null> {
    if (!state || !STATE.test(state)) return null;
    const raw = await this.kv.get(stateKey(state));
    if (!raw) return null;
    // Single use, even when two callbacks race with the same state.
    if (!(await this.kv.setIfAbsent(usedKey(state), "1", this.options.stateTtlSeconds))) {
      return null;
    }
    await this.kv.delete(stateKey(state));
    let flow: StartedFlow;
    try {
      flow = JSON.parse(raw) as StartedFlow;
    } catch {
      return null;
    }
    const sameSession =
      flow.tenantId === auth.tenantId &&
      flow.userId === auth.userId &&
      flow.sessionId === auth.sessionId;
    return sameSession && typeof flow.verifier === "string" ? flow : null;
  }

  async #watch(gmail: GmailApi, address: string): Promise<void> {
    if (!this.options.topic) return;
    try {
      const watch = await gmail.watch(this.options.topic);
      await this.cursors.recordWatch(address, watch.historyId, watch.expiration);
    } catch (error) {
      // The daily renewal retries; the page shows no watch expiry until one succeeds.
      this.log.warn({ err: errorName(error) }, "gmail watch after connecting failed");
    }
  }

  // ------------------------------------------------------------------------------- check

  /** Ask Gmail for the mailbox's profile now; repairs or flags the status to match. */
  async check(auth: AuthContext): Promise<MailboxView> {
    const row = await this.db.transaction(this.#scope, liveRow);
    if (!row) throw new HttpProblem(404, "No mailbox is connected.");
    try {
      await this.#gmail(this.#open(row)).profile();
    } catch (error) {
      if (isInvalidGrant(error) || error instanceof SealedTokenError) {
        await this.#markNeedsReconnect(row.id, auth.userId);
        return this.view();
      }
      this.log.warn({ err: errorName(error) }, "mailbox check could not reach Gmail");
      throw new HttpProblem(502, "Gmail could not be reached. Try again in a minute.");
    }
    await this.db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, async (trx) => {
      await trx
        .updateTable("mailbox_connections")
        .set({
          status: "connected",
          last_error: null,
          last_checked_at: sql<Date>`now()`,
          updated_at: sql<Date>`now()`,
        })
        .where("id", "=", row.id)
        .execute();
      if (row.status !== "connected") {
        await audit(trx, {
          tenantId: auth.tenantId,
          actor: auth.userId,
          action: "mailbox.restored",
          target: `mailbox:${row.id}`,
        });
      }
    });
    return this.view();
  }

  // ------------------------------------------------------------------------------- disconnect

  async disconnect(auth: AuthContext): Promise<MailboxView> {
    const row = await this.db.transaction(this.#scope, liveRow);
    if (!row) throw new HttpProblem(404, "No mailbox is connected.");
    let watchStopped = false;
    let revoked = false;
    // A token that no longer opens (key changed) cannot be revoked; the row is cleared anyway.
    let token: string | null;
    try {
      token = this.#open(row);
    } catch {
      token = null;
    }
    if (token && this.google) {
      try {
        await this.#gmail(token).stop();
        watchStopped = true;
      } catch (error) {
        this.log.warn({ err: errorName(error) }, "gmail stop on disconnect failed");
      }
      try {
        await this.google.oauth.revoke(token);
        revoked = true;
      } catch (error) {
        this.log.warn({ err: errorName(error) }, "token revocation on disconnect failed");
      }
    }
    await this.db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, async (trx) => {
      await trx
        .updateTable("mailbox_connections")
        .set({
          status: "disconnected",
          refresh_token_sealed: null,
          disconnected_at: sql<Date>`now()`,
          updated_at: sql<Date>`now()`,
        })
        .where("id", "=", row.id)
        .execute();
      await audit(trx, {
        tenantId: auth.tenantId,
        actor: auth.userId,
        action: "mailbox.disconnected",
        target: `mailbox:${row.id}`,
        details: { watch_stopped: watchStopped, revoked },
      });
    });
    this.#cached = null;
    return this.view();
  }

  // ------------------------------------------------------------------------------- the sync

  async current(): Promise<ConnectedMailbox | null> {
    if (!this.google) return null;
    // Read on every use: another API replica may have connected or disconnected it.
    const row = await this.db.transaction(this.#scope, liveRow);
    if (!row || row.status !== "connected" || !row.refresh_token_sealed) {
      this.#cached = null;
      return null;
    }
    if (this.#cached?.id === row.id && this.#cached.sealed === row.refresh_token_sealed) {
      return this.#cached.mailbox;
    }
    let token: string;
    try {
      token = this.#open(row);
    } catch {
      this.log.error("the stored mailbox token does not open with the configured key");
      await this.#markNeedsReconnect(row.id, "system");
      return null;
    }
    const mailbox: ConnectedMailbox = {
      id: row.id,
      address: row.email_address,
      canSend: row.scopes.includes(SCOPE_GMAIL_SEND),
      gmail: this.#gmail(token),
    };
    this.#cached = { id: row.id, sealed: row.refresh_token_sealed, mailbox };
    return mailbox;
  }

  async failed(mailbox: ConnectedMailbox, error: unknown): Promise<boolean> {
    if (!isInvalidGrant(error)) return false;
    await this.#markNeedsReconnect(mailbox.id, "system");
    return true;
  }

  async #markNeedsReconnect(id: string, actor: string): Promise<void> {
    this.#cached = null;
    await this.db.transaction(this.#scope, async (trx) => {
      const changed = await trx
        .updateTable("mailbox_connections")
        .set({
          status: "needs_reconnect",
          last_error: NEEDS_RECONNECT_REASON,
          last_checked_at: sql<Date>`now()`,
          updated_at: sql<Date>`now()`,
        })
        .where("id", "=", id)
        .where("status", "=", "connected")
        .executeTakeFirst();
      if (Number(changed.numUpdatedRows) > 0) {
        await audit(trx, {
          tenantId: this.options.tenantId,
          actor,
          action: "mailbox.needs_reconnect",
          target: `mailbox:${id}`,
          details: { reason: "invalid_grant" },
        });
      }
    });
    this.log.warn("mailbox needs reconnecting: Google refused the stored sign-in");
  }
}

/** Only the error's class name: Google's messages can echo request details. */
function errorName(error: unknown): string {
  return error instanceof Error ? error.name : typeof error;
}
