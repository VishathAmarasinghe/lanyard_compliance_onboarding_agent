// Login, sessions and the current user (architecture sections 18 and 20, scope P1).
//
// Passwords are Argon2id. A session is a random token in an httpOnly cookie; only its SHA-256 is
// stored. Each session has a CSRF token whose hash is stored with it; mutations must send the
// token back in a header. Repeated wrong passwords are rate-limited per account and per address.
import { randomBytes, timingSafeEqual } from "node:crypto";

import { hash, verify } from "@node-rs/argon2";
import { CurrentUserSchema, type CurrentUser, type UserRole } from "@lanyard/ts-common/contracts";
import { sql } from "kysely";

import type { Config } from "../config.js";
import type { Database, Tx } from "../db/database.js";
import { HttpProblem } from "../http/problem.js";
import { sha256Hex } from "../ids.js";
import type { KeyValueStore } from "../kv/store.js";

export interface AuthContext {
  tenantId: string;
  userId: string;
  email: string;
  displayName: string;
  role: UserRole;
  sessionId: string;
  csrfTokenHash: string;
  expiresAt: Date;
}

export interface LoginResult {
  user: CurrentUser;
  sessionToken: string;
  csrfToken: string;
  expiresAt: Date;
}

const ROLES = new Set<UserRole>(["coordinator", "compliance_lead", "admin"]);

function newToken(): string {
  return randomBytes(32).toString("base64url");
}

export function tokensMatch(token: string, expectedHash: string): boolean {
  const actual = Buffer.from(sha256Hex(token), "hex");
  const expected = Buffer.from(expectedHash, "hex");
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

export class AuthService {
  #dummyHash: Promise<string> | undefined;

  constructor(
    private readonly db: Database,
    private readonly kv: KeyValueStore,
    private readonly config: Pick<Config, "tenantId" | "auth">,
  ) {}

  /** A real Argon2id hash to verify against when the email is unknown, so timing reveals nothing. */
  #dummy(): Promise<string> {
    this.#dummyHash ??= hash(randomBytes(16).toString("hex"));
    return this.#dummyHash;
  }

  #failureKeys(email: string, ip: string): { account: string; address: string } {
    const tenant = this.config.tenantId;
    return {
      account: `login:fail:account:${tenant}:${sha256Hex(email.toLowerCase())}`,
      address: `login:fail:ip:${tenant}:${sha256Hex(ip)}`,
    };
  }

  async #assertNotLimited(email: string, ip: string): Promise<void> {
    const keys = this.#failureKeys(email, ip);
    const [account, address] = await Promise.all([
      this.kv.get(keys.account),
      this.kv.get(keys.address),
    ]);
    const { loginMaxFailures, loginIpMaxFailures, loginWindowSeconds } = this.config.auth;
    if (Number(account ?? 0) >= loginMaxFailures || Number(address ?? 0) >= loginIpMaxFailures) {
      throw new HttpProblem(429, "Too many failed sign-in attempts. Try again later.", {
        headers: { "retry-after": String(loginWindowSeconds) },
      });
    }
  }

  async #recordFailure(email: string, ip: string): Promise<void> {
    const keys = this.#failureKeys(email, ip);
    const window = this.config.auth.loginWindowSeconds;
    await Promise.all([
      this.kv.increment(keys.account, window),
      this.kv.increment(keys.address, window),
    ]);
  }

  async login(email: string, password: string, ip: string): Promise<LoginResult> {
    const normalised = email.trim().toLowerCase();
    await this.#assertNotLimited(normalised, ip);
    const scope = { tenantId: this.config.tenantId };
    const user = await this.db.transaction(scope, (trx) =>
      trx
        .selectFrom("users")
        .select(["id", "email", "display_name", "role", "password_hash", "active"])
        .where(sql<boolean>`lower(email) = ${normalised}`)
        .executeTakeFirst(),
    );
    const valid = await verify(user?.password_hash ?? (await this.#dummy()), password).catch(
      () => false,
    );
    if (!user || !user.active || !valid || !ROLES.has(user.role as UserRole)) {
      await this.#recordFailure(normalised, ip);
      await this.db.transaction(scope, (trx) =>
        audit(trx, this.config.tenantId, "anonymous", "auth.login_failed", "user:unknown", { ip }),
      );
      throw new HttpProblem(401, "The email or password is not right.");
    }

    await this.kv.delete(this.#failureKeys(normalised, ip).account);
    const sessionToken = newToken();
    const csrfToken = newToken();
    const expiresAt = new Date(Date.now() + this.config.auth.sessionTtlHours * 3_600_000);
    const current = await this.db.transaction({ ...scope, userId: user.id }, async (trx) => {
      await trx
        .insertInto("sessions")
        .values({
          id: sha256Hex(sessionToken),
          tenant_id: this.config.tenantId,
          user_id: user.id,
          csrf_token_hash: sha256Hex(csrfToken),
          expires_at: expiresAt,
        })
        .execute();
      await trx
        .updateTable("users")
        .set({ last_login_at: new Date() })
        .where("id", "=", user.id)
        .execute();
      await audit(trx, this.config.tenantId, user.id, "auth.login", `user:${user.id}`, { ip });
      return currentUser(trx, user.id);
    });
    return { user: current, sessionToken, csrfToken, expiresAt };
  }

  /** The signed-in user for a session token, or null when it is unknown, expired or revoked. */
  async authenticate(sessionToken: string): Promise<AuthContext | null> {
    if (!/^[A-Za-z0-9_-]{20,100}$/.test(sessionToken)) return null;
    const sessionId = sha256Hex(sessionToken);
    const row = await this.db.transaction({ tenantId: this.config.tenantId }, (trx) =>
      trx
        .selectFrom("sessions as s")
        .innerJoin("users as u", "u.id", "s.user_id")
        .select([
          "s.id as session_id",
          "s.csrf_token_hash",
          "s.expires_at",
          "u.id as user_id",
          "u.email",
          "u.display_name",
          "u.role",
        ])
        .where("s.id", "=", sessionId)
        .where("s.revoked_at", "is", null)
        .where("s.expires_at", ">", new Date())
        .where("u.active", "=", true)
        .executeTakeFirst(),
    );
    if (!row || !ROLES.has(row.role as UserRole)) return null;
    return {
      tenantId: this.config.tenantId,
      userId: row.user_id,
      email: row.email,
      displayName: row.display_name,
      role: row.role as UserRole,
      sessionId: row.session_id,
      csrfTokenHash: row.csrf_token_hash,
      expiresAt: new Date(row.expires_at),
    };
  }

  async logout(auth: AuthContext, ip: string): Promise<void> {
    await this.db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, async (trx) => {
      await trx
        .updateTable("sessions")
        .set({ revoked_at: new Date() })
        .where("id", "=", auth.sessionId)
        .where("revoked_at", "is", null)
        .execute();
      await audit(trx, auth.tenantId, auth.userId, "auth.logout", `user:${auth.userId}`, { ip });
    });
  }

  async currentUser(auth: Pick<AuthContext, "tenantId" | "userId">): Promise<CurrentUser> {
    return this.db.transaction({ tenantId: auth.tenantId, userId: auth.userId }, (trx) =>
      currentUser(trx, auth.userId),
    );
  }
}

async function currentUser(trx: Tx, userId: string): Promise<CurrentUser> {
  const row = await trx
    .selectFrom("api_users")
    .select(["user_id", "email", "display_name", "role", "client_ids"])
    .where("user_id", "=", userId)
    .executeTakeFirstOrThrow();
  return CurrentUserSchema.parse({
    user_id: row.user_id,
    email: row.email,
    display_name: row.display_name,
    role: row.role,
    client_ids: row.client_ids ?? [],
  });
}

export async function audit(
  trx: Tx,
  tenantId: string,
  actor: string,
  action: string,
  target: string,
  details: Record<string, unknown> = {},
): Promise<void> {
  await trx
    .insertInto("audit_log")
    .values({ tenant_id: tenantId, actor, action, target, details: JSON.stringify(details) })
    .execute();
}
