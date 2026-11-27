// Tenant-scoped database access (architecture sections 7 and 16, SPEC-05 R05-1).
//
// Every transaction runs `SET LOCAL app.tenant_id` and, for a signed-in user, `app.user_id`, so
// row-level security limits it to one tenant and the api_* views to the user's clients. There is
// no way to run a query without a scope: `Database.transaction()` is the only door.
import { Kysely, PostgresDialect, sql, type Transaction } from "kysely";
import pg from "pg";

import type { Config } from "../config.js";
import type { DB } from "./schema.generated.js";

export type Tx = Transaction<DB>;

export interface Scope {
  tenantId: string;
  userId?: string | null;
}

const TENANT = /^[a-z][a-z0-9_-]{0,62}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

// DATE columns stay ISO strings (YYYY-MM-DD): a JS Date would shift them by the server's zone.
pg.types.setTypeParser(pg.types.builtins.DATE, (value) => value);

export class MissingScopeError extends Error {
  override readonly name = "MissingScopeError";
}

export function poolConfig(config: Config["postgres"], applicationName: string): pg.PoolConfig {
  return {
    host: config.host,
    port: config.port,
    database: config.database,
    user: config.user,
    password: config.password,
    max: config.poolSize,
    application_name: applicationName,
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 5_000,
    // A request never holds a statement for long; this bounds a runaway query.
    statement_timeout: 15_000,
  };
}

export class Database {
  readonly #db: Kysely<DB>;
  readonly #pool: pg.Pool;

  constructor(pool: pg.Pool) {
    this.#pool = pool;
    this.#db = new Kysely<DB>({ dialect: new PostgresDialect({ pool }) });
  }

  static connect(config: Config["postgres"], applicationName = "lanyard-api"): Database {
    return new Database(new pg.Pool(poolConfig(config, applicationName)));
  }

  /** Run `work` in one transaction scoped to a tenant (and user); commits unless it throws. */
  async transaction<T>(scope: Scope, work: (trx: Tx) => Promise<T>): Promise<T> {
    if (!TENANT.test(scope.tenantId)) throw new MissingScopeError("invalid tenant scope");
    if (scope.userId != null && !UUID.test(scope.userId)) {
      throw new MissingScopeError("invalid user scope");
    }
    return this.#db.transaction().execute(async (trx) => {
      await sql`SELECT set_config('app.tenant_id', ${scope.tenantId}, true)`.execute(trx);
      if (scope.userId) {
        await sql`SELECT set_config('app.user_id', ${scope.userId}, true)`.execute(trx);
      }
      return work(trx);
    });
  }

  /** Readiness: one round trip, no tenant data. */
  async ping(): Promise<void> {
    await sql`SELECT 1`.execute(this.#db);
  }

  async close(): Promise<void> {
    await this.#db.destroy();
  }

  /** The pool, for the LISTEN connection's settings; never for queries. */
  get pool(): pg.Pool {
    return this.#pool;
  }
}

/** Postgres error codes the API reacts to. */
export const PG = {
  UNIQUE_VIOLATION: "23505",
  FOREIGN_KEY_VIOLATION: "23503",
  CHECK_VIOLATION: "23514",
} as const;

export function pgErrorCode(error: unknown): string | undefined {
  return typeof error === "object" && error !== null && "code" in error
    ? String((error as { code: unknown }).code)
    : undefined;
}
